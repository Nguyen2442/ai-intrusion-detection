"""AI detection and tracking package."""

from intrusion.ai.detector import SharedYoloDetector, resolve_device
from intrusion.ai.tracker import ByteTrackTracker

__all__ = ["ByteTrackTracker", "SharedYoloDetector", "resolve_device"]
