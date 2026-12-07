"""Domain enumerations for intrusion detection."""

from enum import StrEnum


class EventType(StrEnum):
    """Lifecycle event types emitted by the intrusion FSM."""

    ENTER = "ENTER"
    DWELL = "DWELL"
    EXIT = "EXIT"


class ObjectCategory(StrEnum):
    """High-level surveillance target category."""

    PERSON = "person"
    VEHICLE = "vehicle"


class RoiShape(StrEnum):
    """Supported Region of Interest geometry types."""

    POLYGON = "polygon"
    RECTANGLE = "rectangle"


class CoordMode(StrEnum):
    """Coordinate system used by RoI vertices."""

    NORMALIZED = "normalized"  # [0.0, 1.0] relative to frame width/height
    PIXEL = "pixel"            # Absolute pixel coordinates


class AnchorStrategy(StrEnum):
    """Strategy used to test whether a detection falls inside a RoI."""

    HYBRID = "hybrid"
    BOTTOM_CENTER = "bottom_center"
    CENTER = "center"
    BBOX_OVERLAP = "bbox_overlap"


class CameraStatus(StrEnum):
    """Operational state of a camera worker pipeline."""

    STOPPED = "STOPPED"
    CONNECTING = "CONNECTING"
    ONLINE = "ONLINE"
    OFFLINE = "OFFLINE"
    ERROR = "ERROR"


class ZoneTrackPhase(StrEnum):
    """Internal per-(roi, track_id) state machine phase."""

    OUTSIDE = "OUTSIDE"
    PENDING_ENTER = "PENDING_ENTER"
    INSIDE = "INSIDE"
    DWELLING = "DWELLING"
    PENDING_EXIT = "PENDING_EXIT"
