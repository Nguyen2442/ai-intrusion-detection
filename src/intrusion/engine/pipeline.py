"""Per-camera processing worker and multi-camera pipeline lifecycle manager."""

from __future__ import annotations

import logging
import threading
import time

import cv2
import numpy as np

from intrusion.ai import ByteTrackTracker, SharedYoloDetector
from intrusion.domain import (
    CameraConfig,
    CameraRuntimeState,
    CameraStatus,
    RoiConfig,
    mask_rtsp_url,
)
from intrusion.engine.annotator import draw_annotations, stamp_event_snapshot
from intrusion.engine.state_machine import IntrusionStateEngine
from intrusion.events import EventBus
from intrusion.streaming import RtspFrameGrabber

logger = logging.getLogger(__name__)


def _encode_jpeg(frame_bgr: np.ndarray, quality: int, *, max_width: int = 960) -> bytes:
    h, w = frame_bgr.shape[:2]
    img = frame_bgr
    if max_width > 0 and w > max_width:
        new_h = max(32, round(h * (max_width / float(w))))
        img = cv2.resize(frame_bgr, (max_width, new_h), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        return b""
    return buf.tobytes()


class CameraWorker:
    """Runs RTSP grabbing -> YOLO11 -> ByteTrack -> Intrusion FSM -> MJPEG/EventBus for one camera."""

    def __init__(
        self,
        config: CameraConfig,
        detector: SharedYoloDetector,
        event_bus: EventBus,
        *,
        mjpeg_quality: int = 80,
    ) -> None:
        self.config = config
        self.detector = detector
        self.event_bus = event_bus
        self.mjpeg_quality = mjpeg_quality

        self._grabber = RtspFrameGrabber(
            config.id,
            config.rtsp_url,
            max_retrieve_fps=max(config.target_fps * 1.25, 12.0),
        )
        self._tracker = ByteTrackTracker(
            track_high_thresh=max(0.25, config.confidence_threshold),
            track_low_thresh=0.12,
            new_track_thresh=max(0.30, config.confidence_threshold),
        )
        self._fsm = IntrusionStateEngine(config.id, config.name, config.rois)

        self._state_lock = threading.Lock()
        self._frame_cond = threading.Condition()
        self._latest_jpeg: bytes | None = None
        self._latest_jpeg_encoded_seq: int = 0
        self._latest_annotated_seq: int = 0
        self._latest_raw_frame: np.ndarray | None = None
        self._latest_annotated_frame: np.ndarray | None = None
        self._latest_jpeg_seq: int = 0
        self._last_viewer_at: float = time.monotonic()  # Encode immediately during initial warm frames

        self._runtime = CameraRuntimeState(camera_id=config.id, status=CameraStatus.STOPPED)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start frame grabber and AI inference worker thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._grabber.start()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"worker-{self.config.id}",
            daemon=True,
        )
        self._thread.start()
        logger.info("Started camera worker %s (%s)", self.config.id, mask_rtsp_url(self.config.rtsp_url))

    def stop(self) -> None:
        """Stop inference worker and underlying RTSP grabber."""
        self._stop_event.set()
        with self._frame_cond:
            self._frame_cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=4.0)
            self._thread = None
        self._grabber.stop()
        with self._state_lock:
            self._runtime.status = CameraStatus.STOPPED
            self._runtime.inference_fps = 0.0
        logger.info("Stopped camera worker %s", self.config.id)

    def update_config(self, new_config: CameraConfig) -> None:
        """Apply updated camera metadata/RoIs cleanly; restart only if stream URL changed."""
        url_changed = new_config.rtsp_url != self.config.rtsp_url
        self.config = new_config
        self._fsm.update_camera_meta(new_config.name, new_config.rois)
        self._tracker._args.track_high_thresh = max(0.25, new_config.confidence_threshold)
        self._tracker._args.new_track_thresh = max(0.30, new_config.confidence_threshold)
        if url_changed:
            was_running = self._thread is not None and self._thread.is_alive()
            self.stop()
            self._grabber = RtspFrameGrabber(
                new_config.id,
                new_config.rtsp_url,
                max_retrieve_fps=max(new_config.target_fps * 1.25, 12.0),
            )
            self._tracker.reset()
            self._fsm.reset()
            if was_running and new_config.enabled:
                self.start()

    def update_rois(self, rois: list[RoiConfig]) -> None:
        """Hot-reload RoIs without interrupting the RTSP stream."""
        self.config = self.config.model_copy(update={"rois": rois})
        self._fsm.update_camera_meta(self.config.name, rois)

    def runtime_state(self) -> CameraRuntimeState:
        """Return a thread-safe snapshot of runtime telemetry."""
        with self._state_lock:
            return self._runtime.model_copy()

    def get_latest_jpeg(self, last_seq: int = 0, timeout: float = 1.0) -> tuple[bytes | None, int]:
        """Wait for the next annotated JPEG frame newer than last_seq."""
        self._last_viewer_at = time.monotonic()
        with self._frame_cond:
            if (
                self._latest_annotated_frame is not None
                and self._latest_jpeg_encoded_seq < self._latest_annotated_seq
            ):
                self._latest_jpeg = _encode_jpeg(self._latest_annotated_frame, self.mjpeg_quality)
                self._latest_jpeg_encoded_seq = self._latest_annotated_seq
            if self._latest_jpeg is None or self._latest_jpeg_seq <= last_seq:
                self._frame_cond.wait(timeout=timeout)
                if (
                    self._latest_annotated_frame is not None
                    and self._latest_jpeg_encoded_seq < self._latest_annotated_seq
                ):
                    self._latest_jpeg = _encode_jpeg(self._latest_annotated_frame, self.mjpeg_quality)
                    self._latest_jpeg_encoded_seq = self._latest_annotated_seq
            return self._latest_jpeg, self._latest_jpeg_seq

    def get_raw_snapshot_jpeg(self) -> bytes | None:
        """Encode the latest un-annotated raw frame for clean RoI drawing in the UI."""
        with self._state_lock:
            raw = self._latest_raw_frame
        if raw is None:
            return None
        return _encode_jpeg(raw, quality=85, max_width=1280)

    def _run_loop(self) -> None:
        last_grab_seq = 0
        ema_fps = 0.0
        ema_latency = 0.0

        while not self._stop_event.is_set():
            target_fps = max(1.0, self.config.target_fps)
            min_interval = 1.0 / target_fps
            loop_start = time.perf_counter()

            grabbed = self._grabber.get_latest(last_seq=last_grab_seq, timeout=0.35)
            if grabbed is None:
                with self._state_lock:
                    self._runtime.status = self._grabber.status
                    self._runtime.last_error = self._grabber.last_error
                continue

            last_grab_seq = grabbed.frame_number
            t0 = time.perf_counter()

            try:
                # Fetch detections slightly below threshold to aid ByteTrack two-stage matching
                detect_conf = min(self.config.confidence_threshold, 0.25)
                detections = self.detector.detect(grabbed.frame_bgr, conf_threshold=detect_conf)
                tracked_all = self._tracker.update(detections, frame_bgr=grabbed.frame_bgr)
                # Suppress low-confidence transient detections while preserving confirmed tracks
                confirmed_tids = {tid for _, tid in self._fsm._states}
                tracked = [
                    obj
                    for obj in tracked_all
                    if obj.confidence >= self.config.confidence_threshold
                    or obj.track_id in confirmed_tids
                ]
                events = self._fsm.step(
                    tracked,
                    frame_width=grabbed.width,
                    frame_height=grabbed.height,
                    frame_number=grabbed.frame_number,
                    now_mono=grabbed.captured_mono,
                    now_wall=grabbed.captured_wall,
                )

                proc_ms = (time.perf_counter() - t0) * 1000.0
                inst_fps = 1000.0 / max(proc_ms, 0.1)
                ema_latency = proc_ms if ema_latency == 0.0 else (0.8 * ema_latency + 0.2 * proc_ms)
                ema_fps = min(inst_fps, target_fps) if ema_fps == 0.0 else (0.8 * ema_fps + 0.2 * inst_fps)

                runtime_snapshot = CameraRuntimeState(
                    camera_id=self.config.id,
                    status=self._grabber.status,
                    frame_width=grabbed.width,
                    frame_height=grabbed.height,
                    source_fps=round(self._grabber.source_fps, 2),
                    inference_fps=round(ema_fps, 2),
                    latency_ms=round(ema_latency, 2),
                    frames_processed=self._runtime.frames_processed + 1,
                    active_intrusions=self._fsm.active_intrusion_count,
                    active_tracks=len(tracked),
                    last_frame_at=grabbed.captured_wall,
                    last_error=None,
                )

                viewer_active = (time.monotonic() - self._last_viewer_at) < 4.0
                annotated = None
                if viewer_active or events:
                    annotated = draw_annotations(
                        grabbed.frame_bgr,
                        compiled_rois=self._fsm.compiled_rois,
                        active_roi_ids=self._fsm.active_roi_ids(),
                        tracked_objects=tracked,
                        runtime=runtime_snapshot,
                        camera_name=self.config.name,
                    )

                for ev in events:
                    assert annotated is not None
                    ev_snap = stamp_event_snapshot(
                        annotated,
                        event_type=ev.event_type.value,
                        object_class=ev.object_class,
                        track_id=ev.track_id,
                        bbox_xyxy=ev.bbox,
                        dwell_seconds=ev.dwell_seconds,
                    )
                    self.event_bus.publish_from_thread(ev, snapshot_bgr=ev_snap)

                jpeg_bytes = _encode_jpeg(annotated, self.mjpeg_quality) if (viewer_active and annotated is not None) else b""

                with self._frame_cond:
                    next_seq = self._latest_jpeg_seq + 1
                    if annotated is not None:
                        with self._state_lock:
                            self._runtime = runtime_snapshot
                            self._latest_raw_frame = grabbed.frame_bgr
                            self._latest_annotated_frame = annotated
                        self._latest_annotated_seq = next_seq
                    else:
                        with self._state_lock:
                            self._runtime = runtime_snapshot
                            self._latest_raw_frame = grabbed.frame_bgr
                    if jpeg_bytes:
                        self._latest_jpeg = jpeg_bytes
                        self._latest_jpeg_encoded_seq = next_seq
                    self._latest_jpeg_seq = next_seq
                    self._frame_cond.notify_all()

            except Exception as exc:
                logger.exception("[%s] Worker processing error", self.config.id)
                with self._state_lock:
                    self._runtime.status = CameraStatus.ERROR
                    self._runtime.last_error = str(exc)

            elapsed = time.perf_counter() - loop_start
            if elapsed < min_interval:
                self._stop_event.wait(min_interval - elapsed)


class PipelineManager:
    """Coordinates all registered CameraWorker pipelines."""

    def __init__(
        self,
        detector: SharedYoloDetector | None,
        event_bus: EventBus,
        *,
        mjpeg_quality: int = 80,
    ) -> None:
        self.detector = detector
        self.event_bus = event_bus
        self.mjpeg_quality = mjpeg_quality
        self._workers: dict[str, CameraWorker] = {}
        self._lock = threading.Lock()

    def sync_camera(self, config: CameraConfig, *, auto_start: bool = True) -> None:
        """Create, update, start, or stop a camera worker according to its config."""
        if self.detector is None:
            return
        with self._lock:
            existing = self._workers.get(config.id)
            if existing is None:
                worker = CameraWorker(
                    config,
                    self.detector,
                    self.event_bus,
                    mjpeg_quality=self.mjpeg_quality,
                )
                self._workers[config.id] = worker
                if auto_start and config.enabled:
                    worker.start()
            else:
                existing.update_config(config)
                if auto_start and config.enabled:
                    existing.start()
                elif not config.enabled:
                    existing.stop()

    def update_rois(self, camera_id: str, rois: list[RoiConfig]) -> None:
        """Hot-reload RoIs for a live camera worker."""
        with self._lock:
            worker = self._workers.get(camera_id)
        if worker is not None:
            worker.update_rois(rois)

    def remove_camera(self, camera_id: str) -> None:
        """Stop and remove a camera worker."""
        with self._lock:
            worker = self._workers.pop(camera_id, None)
        if worker is not None:
            worker.stop()

    def stop_all(self) -> None:
        """Stop every active camera worker cleanly."""
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for worker in workers:
            worker.stop()

    def get_worker(self, camera_id: str) -> CameraWorker | None:
        """Return worker instance for a camera if registered."""
        with self._lock:
            return self._workers.get(camera_id)

    def get_runtime_state(self, camera_id: str) -> CameraRuntimeState:
        """Return runtime status for a camera (or STOPPED placeholder)."""
        worker = self.get_worker(camera_id)
        if worker is None:
            return CameraRuntimeState(camera_id=camera_id, status=CameraStatus.STOPPED)
        return worker.runtime_state()

    def all_runtime_states(self) -> list[CameraRuntimeState]:
        """Return runtime snapshots for all managed workers."""
        with self._lock:
            workers = list(self._workers.values())
        return [w.runtime_state() for w in workers]
