"""Local video-to-RTSP loop simulator powered by MediaMTX and FFmpeg."""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

SUPPORTED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv"}


@dataclass
class StreamProcessInfo:
    """Metadata and process handle for one looped RTSP stream."""

    stream_name: str
    source_path: Path
    rtsp_url: str
    codec: str
    process: subprocess.Popen[bytes] | None = None
    restarts: int = 0


def _is_port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def _has_videotoolbox(ffmpeg_bin: str) -> bool:
    try:
        out = subprocess.check_output(
            [ffmpeg_bin, "-hide_banner", "-encoders"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3.0,
        )
        return "h264_videotoolbox" in out
    except Exception:
        return False


def _probe_video_codec(ffprobe_bin: str, video_path: Path) -> str:
    try:
        out = subprocess.check_output(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5.0,
        )
        return out.strip().lower()
    except Exception:
        return "unknown"


class RtspSimulatorService:
    """Manages MediaMTX RTSP broker and FFmpeg infinite-loop publishers for local videos."""

    def __init__(
        self,
        video_dir: Path | list[Path],
        mediamtx_config: Path,
        *,
        rtsp_host: str = "127.0.0.1",
        rtsp_port: int = 8554,
    ) -> None:
        self.video_dirs: list[Path] = (
            list(video_dir) if isinstance(video_dir, (list, tuple)) else [video_dir]
        )
        self.video_dir: Path = self.video_dirs[0]
        self.mediamtx_config = mediamtx_config
        self.rtsp_host = rtsp_host
        self.rtsp_port = rtsp_port

        self._mediamtx_proc: subprocess.Popen[bytes] | None = None
        self._streams: dict[str, StreamProcessInfo] = {}
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._watchdog_thread: threading.Thread | None = None
        atexit.register(self.stop_all)

    @property
    def is_running(self) -> bool:
        """Return True if at least one simulated stream is currently active."""
        with self._lock:
            return any(
                s.process is not None and s.process.poll() is None for s in self._streams.values()
            )

    def discover_videos(self) -> list[Path]:
        """Find all supported video files across configured directories, deduplicated by stem."""
        found: dict[str, Path] = {}
        for directory in self.video_dirs:
            if not directory.exists():
                continue
            for p in sorted(directory.iterdir()):
                if p.is_file() and p.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS:
                    found.setdefault(p.stem, p)
        return sorted(found.values(), key=lambda p: p.name.lower())

    def _ensure_mediamtx(self) -> None:
        if _is_port_open(self.rtsp_host, self.rtsp_port):
            logger.info("RTSP broker already reachable at %s:%s", self.rtsp_host, self.rtsp_port)
            return

        mediamtx_bin = shutil.which("mediamtx")
        if not mediamtx_bin:
            raise RuntimeError("mediamtx binary not found in PATH (install via brew install mediamtx)")

        cmd = [mediamtx_bin]
        if self.mediamtx_config.exists():
            cmd.append(str(self.mediamtx_config.resolve()))

        mtx_workdir = Path("data/mediamtx").resolve()
        mtx_workdir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["MTX_RTSPADDRESS"] = f":{self.rtsp_port}"
        env["MTX_RTSPTRANSPORTS"] = "tcp"
        env["MTX_MOQ"] = "no"

        mtx_log = mtx_workdir / f"mediamtx_{self.rtsp_port}.log"
        log_fh = mtx_log.open("wb")
        try:
            self._mediamtx_proc = subprocess.Popen(
                cmd,
                cwd=str(mtx_workdir),
                env=env,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
            )
        finally:
            log_fh.close()

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self._mediamtx_proc.poll() is not None:
                err = mtx_log.read_text(encoding="utf-8", errors="ignore")
                raise RuntimeError(f"MediaMTX exited prematurely: {err}")
            if _is_port_open(self.rtsp_host, self.rtsp_port):
                logger.info("Started MediaMTX RTSP broker on port %s", self.rtsp_port)
                return
            time.sleep(0.1)

        raise RuntimeError(f"Timed out waiting for MediaMTX on port {self.rtsp_port}")

    def _spawn_ffmpeg(self, info: StreamProcessInfo) -> subprocess.Popen[bytes]:
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            raise RuntimeError("ffmpeg binary not found in PATH (install via brew install ffmpeg)")

        if _has_videotoolbox(ffmpeg_bin):
            vcodec_args = [
                "-c:v",
                "h264_videotoolbox",
                "-realtime",
                "1",
                "-g",
                "24",
                "-bf",
                "0",
                "-b:v",
                "2500k",
            ]
        else:
            vcodec_args = [
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-g",
                "24",
                "-keyint_min",
                "24",
                "-bf",
                "0",
            ]

        cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-re",
            "-stream_loop",
            "-1",
            "-i",
            str(info.source_path),
            "-an",
            "-vf",
            "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p",
            *vcodec_args,
            "-f",
            "rtsp",
            "-rtsp_transport",
            "tcp",
            info.rtsp_url,
        ]
        return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def _start_video_locked(self, video: Path, ffprobe_bin: str) -> StreamProcessInfo:
        name = video.stem
        existing = self._streams.get(name)
        if existing and existing.process and existing.process.poll() is None:
            return existing
        codec = _probe_video_codec(ffprobe_bin, video)
        rtsp_url = f"rtsp://{self.rtsp_host}:{self.rtsp_port}/{name}"
        info = StreamProcessInfo(
            stream_name=name,
            source_path=video,
            rtsp_url=rtsp_url,
            codec=codec,
        )
        info.process = self._spawn_ffmpeg(info)
        self._streams[name] = info
        logger.info("Publishing %s -> %s (codec=%s)", video.name, rtsp_url, codec)
        return info

    def _ensure_watchdog_locked(self) -> None:
        if self._watchdog_thread is None or not self._watchdog_thread.is_alive():
            self._watchdog_thread = threading.Thread(
                target=self._watchdog_loop,
                name="rtsp-sim-watchdog",
                daemon=True,
            )
            self._watchdog_thread.start()

    def start_stream(self, stream_name: str) -> dict:
        """Start RTSP publishing for a single discovered video by stem or filename."""
        videos = self.discover_videos()
        match = next((v for v in videos if v.stem == stream_name or v.name == stream_name), None)
        if match is None:
            raise FileNotFoundError(f"Video '{stream_name}' not found in configured video dirs")

        ffprobe_bin = shutil.which("ffprobe") or "ffprobe"
        with self._lock:
            self._stop_event.clear()
            self._ensure_mediamtx()
            info = self._start_video_locked(match, ffprobe_bin)
            self._ensure_watchdog_locked()

        time.sleep(0.5)
        return {
            "stream_name": info.stream_name,
            "source_file": info.source_path.name,
            "rtsp_url": info.rtsp_url,
            "codec": info.codec,
            "running": info.process is not None and info.process.poll() is None,
            "restarts": info.restarts,
        }

    def stop_stream(self, stream_name: str) -> bool:
        """Stop RTSP publishing for a single stream without halting other streams."""
        with self._lock:
            info = self._streams.pop(stream_name, None)
        if info is None:
            return False
        if info.process is not None and info.process.poll() is None:
            info.process.terminate()
            with contextlib.suppress(Exception):
                info.process.wait(timeout=2.0)
            if info.process.poll() is None:
                info.process.kill()
        return True

    def start_all(self, only_names: list[str] | None = None) -> list[dict]:
        """Start MediaMTX (if needed) and FFmpeg infinite-loop RTSP streams for discovered videos."""
        videos = self.discover_videos()
        if only_names:
            wanted = set(only_names)
            videos = [v for v in videos if v.stem in wanted or v.name in wanted]

        if not videos:
            raise FileNotFoundError(f"No supported videos found in {self.video_dirs}")

        ffprobe_bin = shutil.which("ffprobe") or "ffprobe"

        with self._lock:
            self._stop_event.clear()
            self._ensure_mediamtx()
            for video in videos:
                self._start_video_locked(video, ffprobe_bin)
            self._ensure_watchdog_locked()

        time.sleep(0.6)
        return self.status()

    def _watchdog_loop(self) -> None:
        while not self._stop_event.wait(timeout=1.5):
            with self._lock:
                if self._stop_event.is_set():
                    break
                for info in self._streams.values():
                    if info.process is not None and info.process.poll() is not None:
                        info.restarts += 1
                        logger.warning(
                            "FFmpeg stream %s exited (code=%s); restarting (#%d)",
                            info.stream_name,
                            info.process.returncode,
                            info.restarts,
                        )
                        info.process = self._spawn_ffmpeg(info)

    def stop_all(self) -> None:
        """Terminate all FFmpeg stream publishers and owned MediaMTX process cleanly."""
        self._stop_event.set()
        with self._lock:
            for info in self._streams.values():
                if info.process is not None and info.process.poll() is None:
                    info.process.terminate()
            for info in self._streams.values():
                if info.process is not None:
                    with contextlib.suppress(Exception):
                        info.process.wait(timeout=2.0)
                    if info.process.poll() is None:
                        info.process.kill()
            self._streams.clear()

            if self._mediamtx_proc is not None and self._mediamtx_proc.poll() is None:
                self._mediamtx_proc.terminate()
                with contextlib.suppress(Exception):
                    self._mediamtx_proc.wait(timeout=2.0)
                if self._mediamtx_proc.poll() is None:
                    self._mediamtx_proc.kill()
                self._mediamtx_proc = None

    def status(self) -> list[dict]:
        """Return live status of active managed RTSP loop streams."""
        with self._lock:
            items = []
            for info in self._streams.values():
                alive = info.process is not None and info.process.poll() is None
                items.append(
                    {
                        "stream_name": info.stream_name,
                        "source_file": info.source_path.name,
                        "rtsp_url": info.rtsp_url,
                        "codec": info.codec,
                        "running": alive,
                        "restarts": info.restarts,
                    }
                )
            return items

    def list_videos_with_status(self, uploads_dir: Path | None = None) -> list[dict]:
        """List all discovered videos (uploaded + local directories) with streaming state."""
        uploads_resolved = uploads_dir.resolve() if uploads_dir else None
        videos = self.discover_videos()
        with self._lock:
            active_map = dict(self._streams)

        items: list[dict] = []
        for path in videos:
            stem = path.stem
            info = active_map.get(stem)
            running = bool(info and info.process is not None and info.process.poll() is None)
            is_uploaded = bool(
                uploads_resolved is not None and path.resolve().parent == uploads_resolved
            )
            items.append(
                {
                    "stream_name": stem,
                    "filename": path.name,
                    "source": "uploaded" if is_uploaded else "local_dir",
                    "deletable": is_uploaded,
                    "size_mb": round(path.stat().st_size / (1024 * 1024), 2),
                    "rtsp_url": f"rtsp://{self.rtsp_host}:{self.rtsp_port}/{stem}",
                    "running": running,
                    "codec": info.codec if info else "unknown",
                    "restarts": info.restarts if info else 0,
                }
            )
        return items
