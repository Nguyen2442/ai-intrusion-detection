"""Application settings and YAML camera configuration helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppSettings(BaseSettings):
    """Central runtime configuration loaded from environment variables or defaults."""

    model_config = SettingsConfigDict(
        env_prefix="INTRUSION_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "0.0.0.0"
    port: int = 8000

    data_dir: Path = Path("data")
    db_path: Path = Path("data/intrusion.db")
    captures_dir: Path = Path("data/captures")
    uploads_dir: Path = Path("data/videos")
    video_dir: Path = Path("Video_BE/b2_zone")
    models_dir: Path = Path("models")
    max_upload_size_mb: int = 500
    mediamtx_config: Path = Path("configs/mediamtx.yml")
    cameras_config: Path = Path("configs/cameras.example.yaml")

    yolo_model: str = "models/yolo11s.pt"
    yolo_device: str = "auto"  # "auto" | "mps" | "cuda" | "cpu"
    yolo_imgsz: int = 640
    default_confidence: float = 0.42

    rtsp_host: str = "127.0.0.1"
    rtsp_port: int = 8554
    allow_file_sources: bool = True  # Useful for automated offline tests & diagnostics

    target_fps_per_camera: float = 15.0
    mjpeg_fps: float = 15.0
    mjpeg_jpeg_quality: int = 80
    capture_jpeg_quality: int = 88

    default_enter_debounce_frames: int = 3
    default_exit_grace_seconds: float = 1.5
    default_reentry_cooldown_seconds: float = 2.0
    default_dwell_seconds: float = 3.0

    webhook_urls: list[str] = []
    auto_start_workers: bool = True

    def ensure_directories(self) -> None:
        """Create required runtime directories if they do not exist."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.captures_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)


def load_yaml_config(path: Path) -> dict[str, Any]:
    """Load a YAML configuration file into a dictionary."""
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML mapping at root of {path}")
    return data


def dump_yaml_config(path: Path, data: dict[str, Any]) -> None:
    """Serialize a dictionary cleanly to a YAML file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True)
