"""Domain models and schemas shared across backend, AI engine, storage, and API."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlparse, urlunparse
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

from intrusion.domain.enums import (
    AnchorStrategy,
    CameraStatus,
    CoordMode,
    EventType,
    ObjectCategory,
    RoiShape,
    ZoneTrackPhase,
)

CAMERA_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
ROI_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

COCO_TARGET_CLASSES: dict[int, str] = {
    0: "person",
    1: "bicycle",
    2: "car",
    3: "motorcycle",
    5: "bus",
    7: "truck",
}

CLASS_TO_CATEGORY: dict[str, ObjectCategory] = {
    "person": ObjectCategory.PERSON,
    "bicycle": ObjectCategory.VEHICLE,
    "car": ObjectCategory.VEHICLE,
    "motorcycle": ObjectCategory.VEHICLE,
    "bus": ObjectCategory.VEHICLE,
    "truck": ObjectCategory.VEHICLE,
}

ALL_TARGET_CLASS_NAMES: tuple[str, ...] = tuple(COCO_TARGET_CLASSES.values())


def utc_now() -> datetime:
    """Return timezone-aware UTC datetime."""
    return datetime.now(UTC)


def mask_rtsp_url(url: str) -> str:
    """Mask embedded credentials in an RTSP URL before logging."""
    try:
        parsed = urlparse(url)
        if parsed.username or parsed.password:
            host = parsed.hostname or ""
            port = f":{parsed.port}" if parsed.port else ""
            netloc = f"***:***@{host}{port}"
            return urlunparse(parsed._replace(netloc=netloc))
    except Exception:
        pass
    return url


def validate_stream_source(url: str, *, allow_file_sources: bool = True) -> str:
    """Validate RTSP/RTSPS URL (or local file path when explicitly permitted)."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("Stream source URL must not be empty")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme in {"rtsp", "rtsps"}:
        if not parsed.hostname:
            raise ValueError(f"RTSP URL missing hostname: {cleaned}")
        return cleaned
    if allow_file_sources and (scheme in {"", "file"}):
        return cleaned
    raise ValueError(
        f"Invalid stream URL '{cleaned}'. Expected rtsp:// or rtsps:// scheme."
    )


class RoiConfig(BaseModel):
    """Configuration of one detection zone (Region of Interest) on a camera."""

    id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    shape: RoiShape = RoiShape.POLYGON
    coord_mode: CoordMode = CoordMode.NORMALIZED
    points: list[tuple[float, float]] = Field(..., min_length=2)
    allowed_classes: list[str] = Field(default_factory=lambda: list(ALL_TARGET_CLASS_NAMES))
    anchor_strategy: AnchorStrategy = AnchorStrategy.HYBRID
    min_overlap_ratio: float = Field(default=0.25, ge=0.01, le=1.0)
    exit_overlap_ratio: float = Field(default=0.08, ge=0.0, le=0.95)
    boundary_margin_px: float = Field(default=12.0, ge=0.0, le=100.0)
    dwell_seconds: float = Field(default=3.0, ge=0.1, le=3600.0)
    enter_debounce_frames: int = Field(default=3, ge=1, le=60)
    exit_grace_seconds: float = Field(default=1.5, ge=0.0, le=60.0)
    reentry_cooldown_seconds: float = Field(default=2.0, ge=0.0, le=300.0)
    color: str = "#22c55e"
    enabled: bool = True

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if not ROI_ID_PATTERN.match(value):
            raise ValueError("roi.id must match ^[a-zA-Z0-9_-]{1,64}$")
        return value

    @field_validator("allowed_classes")
    @classmethod
    def _validate_classes(cls, classes: list[str]) -> list[str]:
        invalid = [c for c in classes if c not in CLASS_TO_CATEGORY]
        if invalid:
            raise ValueError(
                f"Unsupported object classes {invalid}. Allowed: {ALL_TARGET_CLASS_NAMES}"
            )
        # Preserve order while deduplicating
        return list(dict.fromkeys(classes))

    @model_validator(mode="after")
    def _validate_geometry(self) -> RoiConfig:
        if self.shape == RoiShape.RECTANGLE:
            if len(self.points) == 2:
                (x1, y1), (x2, y2) = self.points
                lx, rx = sorted((x1, x2))
                ty, by = sorted((y1, y2))
                if rx <= lx or by <= ty:
                    raise ValueError("Rectangle width and height must be positive")
                self.points = [(lx, ty), (rx, ty), (rx, by), (lx, by)]
            elif len(self.points) != 4:
                raise ValueError("Rectangle RoI requires 2 corner points or 4 vertices")
        elif len(self.points) < 3:
            raise ValueError("Polygon RoI requires at least 3 vertices")

        if self.coord_mode == CoordMode.NORMALIZED:
            clamped: list[tuple[float, float]] = []
            for x, y in self.points:
                if x < -0.05 or x > 1.05 or y < -0.05 or y > 1.05:
                    raise ValueError(
                        f"Normalized RoI point ({x}, {y}) out of [0.0, 1.0] bounds"
                    )
                clamped.append((max(0.0, min(1.0, float(x))), max(0.0, min(1.0, float(y)))))
            self.points = clamped

        if self.exit_overlap_ratio >= self.min_overlap_ratio:
            self.exit_overlap_ratio = max(0.0, round(self.min_overlap_ratio * 0.4, 3))
        return self


class CameraCreate(BaseModel):
    """Payload to register a new RTSP camera."""

    id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    rtsp_url: str = Field(..., min_length=5, max_length=512)
    enabled: bool = True
    confidence_threshold: float = Field(default=0.42, ge=0.05, le=0.95)
    target_fps: float = Field(default=15.0, ge=1.0, le=60.0)
    rois: list[RoiConfig] = Field(default_factory=list)

    @field_validator("rois")
    @classmethod
    def _validate_unique_roi_ids(cls, rois: list[RoiConfig]) -> list[RoiConfig]:
        seen: set[str] = set()
        for roi in rois:
            if roi.id in seen:
                raise ValueError(f"Duplicate roi.id '{roi.id}' within the same camera")
            seen.add(roi.id)
        return rois

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if not CAMERA_ID_PATTERN.match(value):
            raise ValueError("camera.id must match ^[a-zA-Z0-9_-]{1,64}$")
        return value


class CameraUpdate(BaseModel):
    """Partial update payload for an existing camera."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    rtsp_url: str | None = Field(default=None, min_length=5, max_length=512)
    enabled: bool | None = None
    confidence_threshold: float | None = Field(default=None, ge=0.05, le=0.95)
    target_fps: float | None = Field(default=None, ge=1.0, le=60.0)
    rois: list[RoiConfig] | None = None

    @field_validator("rois")
    @classmethod
    def _validate_unique_roi_ids(cls, rois: list[RoiConfig] | None) -> list[RoiConfig] | None:
        if rois is None:
            return None
        seen: set[str] = set()
        for roi in rois:
            if roi.id in seen:
                raise ValueError(f"Duplicate roi.id '{roi.id}' within the same camera")
            seen.add(roi.id)
        return rois


class CameraConfig(BaseModel):
    """Persisted camera configuration."""

    id: str
    name: str
    rtsp_url: str
    enabled: bool = True
    confidence_threshold: float = 0.42
    target_fps: float = 15.0
    rois: list[RoiConfig] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class CameraRuntimeState(BaseModel):
    """Live operational status of a camera pipeline."""

    camera_id: str
    status: CameraStatus = CameraStatus.STOPPED
    frame_width: int = 0
    frame_height: int = 0
    source_fps: float = 0.0
    inference_fps: float = 0.0
    latency_ms: float = 0.0
    frames_processed: int = 0
    active_intrusions: int = 0
    active_tracks: int = 0
    last_frame_at: datetime | None = None
    last_error: str | None = None


class CameraView(CameraConfig):
    """Combined camera configuration + live runtime telemetry."""

    runtime: CameraRuntimeState
    total_events: int = 0


@dataclass(slots=True)
class Detection:
    """Single object detection output from AI detector."""

    bbox_xyxy: tuple[float, float, float, float]
    confidence: float
    class_id: int
    class_name: str
    category: ObjectCategory


@dataclass(slots=True)
class TrackedObject:
    """Tracked object with camera-scoped persistent track_id."""

    track_id: int
    bbox_xyxy: tuple[float, float, float, float]
    confidence: float
    class_id: int
    class_name: str
    category: ObjectCategory
    phase: ZoneTrackPhase = ZoneTrackPhase.OUTSIDE
    active_rois: tuple[str, ...] = ()


class IntrusionEvent(BaseModel):
    """Canonical intrusion event schema satisfying all debai.txt and bonus fields."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    occurred_at: datetime = Field(default_factory=utc_now)
    camera_id: str
    camera_name: str
    event_type: EventType
    object_class: str
    object_category: ObjectCategory
    roi_id: str
    roi_name: str
    track_id: int
    confidence: float
    frame_number: int
    bbox: tuple[float, float, float, float]
    dwell_seconds: float = 0.0
    capture_path: str | None = None
    capture_url: str | None = None


class EventQuery(BaseModel):
    """Query filters for retrieving persisted intrusion events."""

    camera_id: str | None = None
    event_type: EventType | None = None
    object_class: str | None = None
    object_category: ObjectCategory | None = None
    roi_id: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class EventListResponse(BaseModel):
    """Paginated event query result."""

    items: list[IntrusionEvent]
    total: int
    limit: int
    offset: int


class ProbeResult(BaseModel):
    """Result of probing an RTSP stream."""

    reachable: bool
    rtsp_url: str
    width: int = 0
    height: int = 0
    fps: float = 0.0
    latency_ms: float = 0.0
    error: str | None = None


class SystemMetrics(BaseModel):
    """Host and AI pipeline telemetry snapshot."""

    timestamp: datetime = Field(default_factory=utc_now)
    device: str
    model_name: str
    cpu_percent: float
    memory_rss_mb: float
    system_memory_percent: float
    gpu_memory_mb: float | None = None
    active_cameras: int
    total_inference_fps: float
    avg_latency_ms: float
    total_events: int
    cameras: list[CameraRuntimeState] = Field(default_factory=list)


class ConfigExportPayload(BaseModel):
    """Declarative camera + RoI export payload."""

    version: Literal["1.0"] = "1.0"
    exported_at: datetime = Field(default_factory=utc_now)
    cameras: list[CameraCreate]
