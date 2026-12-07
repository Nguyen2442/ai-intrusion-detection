"""Low-latency RTSP frame grabber with latest-frame buffer and automatic reconnection."""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlparse

import cv2
import numpy as np

from intrusion.domain import CameraStatus, ProbeResult, mask_rtsp_url
from intrusion.domain.models import utc_now

logger = logging.getLogger(__name__)

_CAP_OPEN_LOCK = threading.Lock()
_RTSP_FFMPEG_OPTS = (
    "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|"
    "probesize;131072|analyzeduration;500000|max_delay;500000"
)


def _open_capture(source: str) -> cv2.VideoCapture:
    """Open VideoCapture with low-latency FFmpeg options scoped strictly to RTSP URLs."""
    is_rtsp = _is_rtsp_source(source)
    with _CAP_OPEN_LOCK:
        prev = os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS")
        try:
            if is_rtsp:
                os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = _RTSP_FFMPEG_OPTS
            else:
                os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
            return cv2.VideoCapture(source, cv2.CAP_FFMPEG)
        finally:
            if prev is None:
                os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
            else:
                os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = prev


@dataclass(slots=True)
class GrabbedFrame:
    """Latest frame snapshot captured from an RTSP or file stream."""

    frame_bgr: np.ndarray
    frame_number: int
    captured_mono: float
    captured_wall: datetime
    width: int
    height: int


def _is_rtsp_source(source: str) -> bool:
    return urlparse(source).scheme.lower() in {"rtsp", "rtsps"}


def probe_stream(source: str, timeout_sec: float = 5.0) -> ProbeResult:
    """Probe a stream URL or video file and report resolution, FPS, and connect latency."""
    t0 = time.perf_counter()
    cap = _open_capture(source)
    if not cap.isOpened():
        cap.release()
        return ProbeResult(
            reachable=False,
            rtsp_url=mask_rtsp_url(source),
            error="Failed to open stream source",
        )

    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    deadline = time.monotonic() + timeout_sec
    ok = False
    frame = None
    while time.monotonic() < deadline:
        ok, frame = cap.read()
        if ok and frame is not None:
            break
        time.sleep(0.05)

    latency_ms = (time.perf_counter() - t0) * 1000.0
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    cap.release()

    if not ok or frame is None:
        return ProbeResult(
            reachable=False,
            rtsp_url=mask_rtsp_url(source),
            latency_ms=round(latency_ms, 2),
            error="Opened stream but received no video frames before timeout",
        )

    h, w = frame.shape[:2]
    return ProbeResult(
        reachable=True,
        rtsp_url=mask_rtsp_url(source),
        width=w,
        height=h,
        fps=round(fps, 2),
        latency_ms=round(latency_ms, 2),
    )


class RtspFrameGrabber:
    """Continuously drains an RTSP/video stream and retains only the freshest frame."""

    def __init__(self, camera_id: str, source: str, *, max_retrieve_fps: float = 0.0) -> None:
        self.camera_id = camera_id
        self.source = source
        self._is_rtsp = _is_rtsp_source(source)
        self._min_retrieve_interval = (1.0 / max_retrieve_fps) if (self._is_rtsp and max_retrieve_fps > 0) else 0.0

        self._lock = threading.Lock()
        self._frame_ready = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._latest: GrabbedFrame | None = None
        self._frame_seq: int = 0
        self.status: CameraStatus = CameraStatus.STOPPED
        self.source_fps: float = 0.0
        self.width: int = 0
        self.height: int = 0
        self.last_error: str | None = None

    def start(self) -> None:
        """Start the background capture thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.status = CameraStatus.CONNECTING
        self.last_error = None
        self._thread = threading.Thread(
            target=self._capture_loop,
            name=f"grabber-{self.camera_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the background capture thread cleanly."""
        self._stop_event.set()
        self._frame_ready.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        self.status = CameraStatus.STOPPED

    def get_latest(self, *, last_seq: int = 0, timeout: float = 0.5) -> GrabbedFrame | None:
        """Wait briefly for a frame newer than last_seq and return it."""
        deadline = time.monotonic() + timeout
        while not self._stop_event.is_set():
            with self._lock:
                if self._latest is not None and self._latest.frame_number > last_seq:
                    return self._latest
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self._frame_ready.wait(timeout=min(remaining, 0.1))
            self._frame_ready.clear()
        return None

    def _capture_loop(self) -> None:
        backoff = 0.5
        while not self._stop_event.is_set():
            self.status = CameraStatus.CONNECTING
            cap = _open_capture(self.source)
            if not cap.isOpened():
                cap.release()
                self.status = CameraStatus.OFFLINE
                self.last_error = f"Unable to open {mask_rtsp_url(self.source)}"
                logger.warning("[%s] %s; retrying in %.1fs", self.camera_id, self.last_error, backoff)
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2.0, 5.0)
                continue

            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            self.source_fps = fps if 1.0 <= fps <= 120.0 else 25.0
            backoff = 0.5
            consecutive_failures = 0
            frame_interval = 1.0 / self.source_fps if not self._is_rtsp else 0.0
            next_file_tick = time.monotonic()
            last_retrieve_mono = 0.0

            while not self._stop_event.is_set():
                if self._is_rtsp and self._min_retrieve_interval > 0.0:
                    grabbed_ok = cap.grab()
                    if grabbed_ok:
                        now_mono = time.monotonic()
                        if self._latest is not None and (now_mono - last_retrieve_mono) < self._min_retrieve_interval:
                            consecutive_failures = 0
                            continue
                        ok, frame = cap.retrieve()
                        if ok and frame is not None:
                            last_retrieve_mono = now_mono
                    else:
                        ok, frame = False, None
                else:
                    ok, frame = cap.read()

                if not ok or frame is None:
                    if not self._is_rtsp:
                        # Loop local file cleanly in offline/file mode
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        ok, frame = cap.read()
                    if not ok or frame is None:
                        consecutive_failures += 1
                        if consecutive_failures >= 10:
                            self.status = CameraStatus.OFFLINE
                            self.last_error = "Stream frame read failed"
                            break
                        time.sleep(0.05)
                        continue

                consecutive_failures = 0
                self.status = CameraStatus.ONLINE
                self.last_error = None
                h, w = frame.shape[:2]
                self.width = w
                self.height = h

                with self._lock:
                    self._frame_seq += 1
                    self._latest = GrabbedFrame(
                        frame_bgr=frame,
                        frame_number=self._frame_seq,
                        captured_mono=time.monotonic(),
                        captured_wall=utc_now(),
                        width=w,
                        height=h,
                    )
                    self._frame_ready.set()

                if not self._is_rtsp and frame_interval > 0:
                    next_file_tick += frame_interval
                    delay = next_file_tick - time.monotonic()
                    if delay > 0:
                        self._stop_event.wait(delay)
                    else:
                        next_file_tick = time.monotonic()

            cap.release()
            if not self._stop_event.is_set():
                self._stop_event.wait(0.5)
