"""Reproducible benchmark harness for YOLO11 + ByteTrack + RoI FSM on local surveillance videos."""

from __future__ import annotations

import argparse
import os
import statistics
import time
from pathlib import Path

import cv2
import psutil
import torch

from intrusion.ai import ByteTrackTracker, SharedYoloDetector
from intrusion.config import AppSettings, load_yaml_config
from intrusion.domain import CameraCreate
from intrusion.engine.state_machine import IntrusionStateEngine


def _read_sample_frames(video_path: Path, max_frames: int) -> list:
    cap = cv2.VideoCapture(str(video_path))
    frames = []
    while len(frames) < max_frames:
        ok, frame = cap.read()
        if not ok:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = cap.read()
            if not ok:
                break
        frames.append(frame)
    cap.release()
    return frames


def run_benchmark(
    *,
    model_path: str,
    device: str,
    frames_per_video: int = 80,
) -> dict:
    """Measure per-stage latency, FPS, CPU %, RSS MB, and accelerator memory."""
    settings = AppSettings()
    raw_cfg = load_yaml_config(settings.cameras_config)
    cameras = [CameraCreate.model_validate(c) for c in raw_cfg.get("cameras", [])]

    proc = psutil.Process(os.getpid())
    proc.cpu_percent(interval=None)
    psutil.cpu_percent(interval=None)

    rss_before = proc.memory_info().rss / (1024 * 1024)
    detector = SharedYoloDetector(model_path=model_path, device=device, imgsz=settings.yolo_imgsz)
    rss_after_load = proc.memory_info().rss / (1024 * 1024)

    video_map = {
        "cam_road2": settings.video_dir / "Road_2.mp4",
        "cam_cctv3": settings.video_dir / "cctv3.mp4",
        "cam_factory1": settings.video_dir / "factory1.mp4",
        "cam_factory2": settings.video_dir / "factory2.mp4",
        "cam_factory3": settings.video_dir / "factory3.mp4",
    }

    per_camera_results = []
    all_latencies_ms: list[float] = []
    all_yolo_ms: list[float] = []
    all_track_fsm_ms: list[float] = []

    for cam in cameras:
        vpath = video_map.get(cam.id)
        if vpath is None or not vpath.exists():
            continue
        frames = _read_sample_frames(vpath, frames_per_video)
        tracker = ByteTrackTracker(
            track_high_thresh=max(0.25, cam.confidence_threshold),
            new_track_thresh=max(0.30, cam.confidence_threshold),
        )
        fsm = IntrusionStateEngine(cam.id, cam.name, cam.rois)

        cam_lat_ms: list[float] = []
        emitted_counts = {"ENTER": 0, "DWELL": 0, "EXIT": 0}
        t_cam_start = time.perf_counter()

        for idx, frame in enumerate(frames, start=1):
            h, w = frame.shape[:2]
            sim_mono = idx / max(1.0, cam.target_fps)

            t0 = time.perf_counter()
            dets = detector.detect(frame, conf_threshold=min(cam.confidence_threshold, 0.25))
            t1 = time.perf_counter()
            tracked = tracker.update(dets, frame_bgr=frame)
            events = fsm.step(
                tracked,
                frame_width=w,
                frame_height=h,
                frame_number=idx,
                now_mono=sim_mono,
            )
            t2 = time.perf_counter()

            yolo_ms = (t1 - t0) * 1000.0
            tf_ms = (t2 - t1) * 1000.0
            tot_ms = (t2 - t0) * 1000.0
            cam_lat_ms.append(tot_ms)
            all_latencies_ms.append(tot_ms)
            all_yolo_ms.append(yolo_ms)
            all_track_fsm_ms.append(tf_ms)

            for ev in events:
                emitted_counts[ev.event_type.value] += 1

        total_sec = time.perf_counter() - t_cam_start
        fps = len(frames) / max(total_sec, 1e-6)
        per_camera_results.append(
            {
                "camera_id": cam.id,
                "resolution": f"{frames[0].shape[1]}x{frames[0].shape[0]}",
                "frames": len(frames),
                "fps": round(fps, 2),
                "avg_ms": round(statistics.mean(cam_lat_ms), 2),
                "p95_ms": round(statistics.quantiles(cam_lat_ms, n=20)[18], 2),
                "events": emitted_counts,
            }
        )

    rss_peak = proc.memory_info().rss / (1024 * 1024)
    cpu_pct = proc.cpu_percent(interval=None)
    gpu_mb = None
    if detector.device == "mps" and hasattr(torch, "mps") and hasattr(torch.mps, "current_allocated_memory"):
        gpu_mb = round(torch.mps.current_allocated_memory() / (1024 * 1024), 2)
    elif detector.device == "cuda" and torch.cuda.is_available():
        gpu_mb = round(torch.cuda.memory_allocated() / (1024 * 1024), 2)

    mean_total_ms = statistics.mean(all_latencies_ms) if all_latencies_ms else 0.0
    summary = {
        "model": model_path,
        "device": detector.device,
        "overall_fps": round(1000.0 / mean_total_ms, 2) if mean_total_ms > 0 else 0.0,
        "avg_total_ms": round(mean_total_ms, 2),
        "avg_yolo_ms": round(statistics.mean(all_yolo_ms), 2) if all_yolo_ms else 0.0,
        "avg_track_fsm_ms": round(statistics.mean(all_track_fsm_ms), 2) if all_track_fsm_ms else 0.0,
        "p95_total_ms": round(statistics.quantiles(all_latencies_ms, n=20)[18], 2)
        if len(all_latencies_ms) >= 20
        else round(mean_total_ms, 2),
        "process_cpu_percent": round(cpu_pct, 1),
        "rss_before_mb": round(rss_before, 1),
        "rss_after_model_mb": round(rss_after_load, 1),
        "rss_peak_mb": round(rss_peak, 1),
        "gpu_allocated_mb": gpu_mb,
        "per_camera": per_camera_results,
    }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark AI Intrusion Detection pipeline")
    parser.add_argument("--frames", type=int, default=150)
    args = parser.parse_args()

    for model_path, device in [
        ("models/yolo11s.pt", "mps"),
        ("models/yolo11n.pt", "mps"),
        ("models/yolo11s.pt", "cpu"),
        ("models/yolo11n.pt", "cpu"),
    ]:
        if device == "mps" and not torch.backends.mps.is_available():
            continue
        res = run_benchmark(model_path=model_path, device=device, frames_per_video=args.frames)
        print(
            f"\n=== {res['model']} | device={res['device']} ===\n"
            f"Overall FPS: {res['overall_fps']} | Avg Latency: {res['avg_total_ms']} ms "
            f"(YOLO={res['avg_yolo_ms']}ms, Track+FSM={res['avg_track_fsm_ms']}ms, p95={res['p95_total_ms']}ms)\n"
            f"CPU: {res['process_cpu_percent']}% | RSS: {res['rss_before_mb']} -> "
            f"{res['rss_after_model_mb']} -> {res['rss_peak_mb']} MB | GPU Mem: {res['gpu_allocated_mb']} MB"
        )
        for cam in res["per_camera"]:
            print(
                f"  - {cam['camera_id']:14s} ({cam['resolution']}) "
                f"{cam['fps']:5.1f} FPS | {cam['avg_ms']:5.2f} ms (p95={cam['p95_ms']:5.2f} ms) | events={cam['events']}"
            )


if __name__ == "__main__":
    main()
