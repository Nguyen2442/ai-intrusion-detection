"""Local MP4-to-RTSP loop simulator powered by MediaMTX and FFmpeg."""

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
    """Manages MediaMTX RTSP broker and FFmpeg infinite-loop publishers for local MP4 files."""

    def __init__(
        self,
        video_dir: Path,
        mediamtx_config: Path,
        *,
        rtsp_host: str = "127.0.0.1",
        rtsp_port: int = 8554,
    ) -> None:
        self.video_dir = video_dir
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
        """Find all MP4 videos inside the configured video directory."""
        if not self.video_dir.exists():
            return []
        return sorted(p for p in self.video_dir.iterdir() if p.is_file() and p.suffix.lower() == ".mp4")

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

        self._mediamtx_proc = subprocess.Popen(
            cmd,
            cwd=str(mtx_workdir),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self._mediamtx_proc.poll() is not None:
                err = (
                    self._mediamtx_proc.stderr.read().decode("utf-8", errors="ignore")
                    if self._mediamtx_proc.stderr
                    else ""
                )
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

        # Force 1-second IDR GOP (-g 24, -bf 0) so RTSP clients join mid-loop in <2s
        # instead of waiting 5-10s for sparse source keyframes. Use Apple Media Engine when available.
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
            *vcodec_args,
            "-f",
            "rtsp",
            "-rtsp_transport",
            "tcp",
            info.rtsp_url,
        ]
        return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def start_all(self, only_names: list[str] | None = None) -> list[dict]:
        """Start MediaMTX (if needed) and FFmpeg infinite-loop RTSP streams for discovered videos."""
        videos = self.discover_videos()
        if only_names:
            wanted = set(only_names)
            videos = [v for v in videos if v.stem in wanted or v.name in wanted]

        if not videos:
            raise FileNotFoundError(f"No MP4 videos found in {self.video_dir}")

        ffprobe_bin = shutil.which("ffprobe") or "ffprobe"

        with self._lock:
            self._stop_event.clear()
            self._ensure_mediamtx()

            for video in videos:
                name = video.stem
                existing = self._streams.get(name)
                if existing and existing.process and existing.process.poll() is None:
                    continue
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

            if self._watchdog_thread is None or not self._watchdog_thread.is_alive():
                self._watchdog_thread = threading.Thread(
                    target=self._watchdog_loop,
                    name="rtsp-sim-watchdog",
                    daemon=True,
                )
                self._watchdog_thread.start()

        # Brief settle window so RTSP streams register in MediaMTX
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
        """Return live status of all managed local RTSP loop streams."""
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
