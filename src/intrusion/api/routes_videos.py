"""Video upload, local video library listing, and per-stream RTSP control routes."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Annotated

import cv2
from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status

from intrusion.api.deps import ContainerDep
from intrusion.domain import CameraCreate
from intrusion.streaming.rtsp_simulator import SUPPORTED_VIDEO_EXTENSIONS

router = APIRouter(prefix="/api/v1", tags=["videos"])

_SAFE_STEM_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_VALID_STEM_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_UPLOAD_PATH_LOCK = threading.Lock()


def _reserve_upload_path(uploads_dir: Path, stem: str, ext: str) -> Path:
    """Atomically reserve a unique target file path so concurrent uploads cannot collide."""
    with _UPLOAD_PATH_LOCK:
        target_path = uploads_dir / f"{stem}{ext}"
        suffix_idx = 1
        while True:
            try:
                with target_path.open("xb"):
                    return target_path
            except FileExistsError:
                target_path = uploads_dir / f"{stem}_{suffix_idx}{ext}"
                suffix_idx += 1


def _sanitize_stream_stem(filename: str) -> str:
    raw_stem = Path(filename).stem.strip()
    cleaned = _SAFE_STEM_RE.sub("_", raw_stem).strip("_")
    return cleaned[:48] or "uploaded_cam"


def _parse_fps(rate_str: str | None) -> float:
    if not rate_str or rate_str == "0/0":
        return 0.0
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        try:
            d = float(den)
            return round(float(num) / d, 2) if d > 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return round(float(rate_str), 2)
    except ValueError:
        return 0.0


def _validate_video_file(path: Path) -> tuple[int, int, float]:
    """Validate uploaded video using ffprobe+ffmpeg (fallback to OpenCV)."""
    ffprobe_bin = shutil.which("ffprobe")
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffprobe_bin and ffmpeg_bin:
        try:
            probe_out = subprocess.check_output(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height,avg_frame_rate,r_frame_rate",
                    "-of",
                    "json",
                    str(path),
                ],
                stderr=subprocess.PIPE,
                text=True,
                timeout=8.0,
            )
            streams = json.loads(probe_out).get("streams", [])
        except Exception as exc:
            raise ValueError(f"Uploaded file is not a readable video stream: {exc}") from exc

        if not streams:
            raise ValueError("Uploaded file contains no video stream")

        s0 = streams[0]
        w = int(s0.get("width") or 0)
        h = int(s0.get("height") or 0)
        if w <= 0 or h <= 0:
            raise ValueError("Uploaded video stream has invalid dimensions")

        dec = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        if dec.returncode != 0:
            detail = (dec.stderr or "").strip() or "ffmpeg failed to decode first frame"
            raise ValueError(f"Uploaded video contains no decodable frames ({detail})")

        fps = _parse_fps(s0.get("avg_frame_rate")) or _parse_fps(s0.get("r_frame_rate")) or 24.0
        return w, h, fps

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        cap.release()
        raise ValueError("Uploaded file is not a readable video stream")
    ok, frame = False, None
    for _ in range(10):
        ok, frame = cap.read()
        if ok and frame is not None:
            break
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    cap.release()
    if not ok or frame is None:
        raise ValueError("Uploaded video contains no decodable frames")
    h, w = frame.shape[:2]
    return w, h, round(fps, 2)


@router.get("/videos")
async def list_videos(container: ContainerDep) -> dict:
    """List all uploaded and local video files along with their RTSP publishing state."""
    items = container.rtsp_sim.list_videos_with_status(uploads_dir=container.settings.uploads_dir)
    return {
        "uploads_dir": str(container.settings.uploads_dir),
        "local_dir": str(container.settings.video_dir),
        "items": items,
    }


@router.post("/videos/upload", status_code=status.HTTP_201_CREATED)
async def upload_video(
    container: ContainerDep,
    file: Annotated[UploadFile, File()],
    auto_stream: Annotated[bool, Form()] = True,
    auto_register_camera: Annotated[bool, Form()] = True,
    camera_name: Annotated[str | None, Form()] = None,
    target_fps: Annotated[float, Form()] = 15.0,
    confidence_threshold: Annotated[float, Form()] = 0.42,
) -> dict:
    """Upload a local video (.mp4/.mov/.avi/.mkv), validate it, optionally stream RTSP and register camera."""
    orig_name = file.filename or "upload.mp4"
    ext = Path(orig_name).suffix.lower()
    if ext not in SUPPORTED_VIDEO_EXTENSIONS:
        await file.close()
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported video format '{ext}'. Supported: {sorted(SUPPORTED_VIDEO_EXTENSIONS)}",
        )

    uploads_dir = container.settings.uploads_dir.resolve()
    uploads_dir.mkdir(parents=True, exist_ok=True)
    stem = _sanitize_stream_stem(orig_name)
    target_path = _reserve_upload_path(uploads_dir, stem, ext)
    final_stem = target_path.stem

    max_bytes = container.settings.max_upload_size_mb * 1024 * 1024
    written = 0
    try:
        with target_path.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds max_upload_size_mb={container.settings.max_upload_size_mb} MB",
                    )
                await asyncio.to_thread(out.write, chunk)
    except Exception:
        target_path.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    try:
        width, height, fps = await asyncio.to_thread(_validate_video_file, target_path)
    except ValueError as exc:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    rtsp_url = (
        f"rtsp://{container.settings.rtsp_host}:{container.settings.rtsp_port}/{final_stem}"
    )
    stream_info = None
    if auto_stream:
        stream_info = await asyncio.to_thread(container.rtsp_sim.start_stream, final_stem)

    camera_view = None
    if auto_register_camera:
        cam_id = f"cam_{final_stem}"[:64]
        existing_cam = await container.camera_repo.get(cam_id)
        cam_payload = CameraCreate(
            id=cam_id,
            name=(camera_name or final_stem.replace("_", " ").title())[:120],
            rtsp_url=rtsp_url,
            enabled=True,
            confidence_threshold=max(0.05, min(0.95, confidence_threshold)),
            target_fps=max(1.0, min(60.0, target_fps)),
            rois=existing_cam.rois if existing_cam is not None else [],
        )
        cam = await container.camera_repo.upsert(cam_payload)
        container.pipeline.sync_camera(cam, auto_start=container.settings.auto_start_workers)
        camera_view = (await container.build_camera_view(cam)).model_dump(mode="json")

    return {
        "video": {
            "stream_name": final_stem,
            "filename": target_path.name,
            "size_mb": round(written / (1024 * 1024), 2),
            "width": width,
            "height": height,
            "fps": fps,
            "rtsp_url": rtsp_url,
            "running": bool(stream_info and stream_info.get("running")),
        },
        "camera": camera_view,
    }


@router.post("/videos/{stream_name}/start")
async def start_video_stream(stream_name: str, container: ContainerDep) -> dict:
    """Start RTSP loop publishing for a single video."""
    if not _VALID_STEM_RE.match(stream_name):
        raise HTTPException(status_code=422, detail="Invalid stream name")
    try:
        info = await asyncio.to_thread(container.rtsp_sim.start_stream, stream_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return info


@router.post("/videos/{stream_name}/stop")
async def stop_video_stream(stream_name: str, container: ContainerDep) -> dict:
    """Stop RTSP loop publishing for a single video."""
    if not _VALID_STEM_RE.match(stream_name):
        raise HTTPException(status_code=422, detail="Invalid stream name")
    stopped = await asyncio.to_thread(container.rtsp_sim.stop_stream, stream_name)
    return {"stream_name": stream_name, "stopped": stopped}


@router.delete("/videos/{stream_name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_uploaded_video(stream_name: str, container: ContainerDep) -> None:
    """Stop RTSP stream (if running) and delete an uploaded video from data/videos."""
    if not _VALID_STEM_RE.match(stream_name):
        raise HTTPException(status_code=422, detail="Invalid stream name")
    uploads_dir = container.settings.uploads_dir.resolve()
    candidates = [
        p
        for p in uploads_dir.glob(f"{stream_name}.*")
        if p.is_file() and p.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS
    ]
    if not candidates:
        raise HTTPException(
            status_code=404,
            detail=f"Uploaded video '{stream_name}' not found (read-only local_dir files cannot be deleted here)",
        )
    await asyncio.to_thread(container.rtsp_sim.stop_stream, stream_name)
    for p in candidates:
        p.unlink(missing_ok=True)
