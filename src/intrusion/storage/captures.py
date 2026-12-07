"""JPEG capture snapshot persistence and safe path resolution."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

SAFE_SEGMENT = re.compile(r"^[a-zA-Z0-9_-]+$")


class CaptureStorage:
    """Stores annotated event capture frames on disk and resolves safe read paths."""

    def __init__(self, base_dir: Path, *, jpeg_quality: int = 88) -> None:
        self.base_dir = base_dir.resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.jpeg_quality = jpeg_quality

    def save_jpeg(
        self,
        *,
        camera_id: str,
        event_id: str,
        occurred_at: datetime,
        frame_bgr: np.ndarray,
    ) -> str:
        """Encode and write an event snapshot JPEG; return relative POSIX path."""
        if not SAFE_SEGMENT.match(camera_id) or not SAFE_SEGMENT.match(event_id):
            raise ValueError("Invalid camera_id or event_id for capture storage")

        date_folder = occurred_at.strftime("%Y-%m-%d")
        rel_path = Path(camera_id) / date_folder / f"{event_id}.jpg"
        abs_path = (self.base_dir / rel_path).resolve()
        abs_path.parent.mkdir(parents=True, exist_ok=True)

        ok, encoded = cv2.imencode(
            ".jpg",
            frame_bgr,
            [int(cv2.IMWRITE_JPEG_QUALITY), self.jpeg_quality],
        )
        if not ok:
            raise RuntimeError("Failed to encode capture snapshot to JPEG")
        abs_path.write_bytes(encoded.tobytes())
        return rel_path.as_posix()

    def resolve_path(self, relative_path: str) -> Path | None:
        """Resolve a relative capture path safely within base_dir."""
        candidate = (self.base_dir / relative_path).resolve()
        try:
            candidate.relative_to(self.base_dir)
        except ValueError:
            return None
        if not candidate.is_file():
            return None
        return candidate
