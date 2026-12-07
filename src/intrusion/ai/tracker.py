"""Per-camera ByteTrack wrapper keeping object track IDs isolated by camera."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
from ultralytics.trackers.byte_tracker import BYTETracker

from intrusion.domain import CLASS_TO_CATEGORY, COCO_TARGET_CLASSES, Detection, TrackedObject


class _NumpyDetections:
    """Lightweight detection container matching Ultralytics BYTETracker input contract."""

    def __init__(
        self,
        xywh: np.ndarray,
        xyxy: np.ndarray,
        conf: np.ndarray,
        cls: np.ndarray,
    ) -> None:
        self.xywh = xywh
        self.xyxy = xyxy
        self.conf = conf
        self.cls = cls

    def __len__(self) -> int:
        return int(self.conf.shape[0])

    def __getitem__(self, mask: np.ndarray) -> _NumpyDetections:
        return _NumpyDetections(
            xywh=self.xywh[mask],
            xyxy=self.xyxy[mask],
            conf=self.conf[mask],
            cls=self.cls[mask],
        )


def _to_numpy_detections(detections: list[Detection]) -> _NumpyDetections:
    if not detections:
        return _NumpyDetections(
            xywh=np.empty((0, 4), dtype=np.float32),
            xyxy=np.empty((0, 4), dtype=np.float32),
            conf=np.empty((0,), dtype=np.float32),
            cls=np.empty((0,), dtype=np.float32),
        )

    xyxy = np.array([d.bbox_xyxy for d in detections], dtype=np.float32)
    w = xyxy[:, 2] - xyxy[:, 0]
    h = xyxy[:, 3] - xyxy[:, 1]
    cx = xyxy[:, 0] + 0.5 * w
    cy = xyxy[:, 1] + 0.5 * h
    xywh = np.stack([cx, cy, w, h], axis=1)
    conf = np.array([d.confidence for d in detections], dtype=np.float32)
    cls = np.array([d.class_id for d in detections], dtype=np.float32)
    return _NumpyDetections(xywh=xywh, xyxy=xyxy, conf=conf, cls=cls)


class ByteTrackTracker:
    """Isolated ByteTrack tracker instance for one camera stream."""

    def __init__(
        self,
        *,
        track_high_thresh: float = 0.35,
        track_low_thresh: float = 0.15,
        new_track_thresh: float = 0.40,
        track_buffer: int = 45,
        match_thresh: float = 0.80,
        fuse_score: bool = True,
    ) -> None:
        self._args = SimpleNamespace(
            track_high_thresh=track_high_thresh,
            track_low_thresh=track_low_thresh,
            new_track_thresh=new_track_thresh,
            track_buffer=track_buffer,
            match_thresh=match_thresh,
            fuse_score=fuse_score,
        )
        self._tracker = BYTETracker(self._args)

    def reset(self) -> None:
        """Reset all tracked state and track ID counters."""
        self._tracker = BYTETracker(self._args)

    def update(
        self,
        detections: list[Detection],
        frame_bgr: np.ndarray | None = None,
    ) -> list[TrackedObject]:
        """Associate detections with persistent track IDs and return tracked objects."""
        det_container = _to_numpy_detections(detections)
        rows = self._tracker.update(det_container, img=frame_bgr)
        if rows is None or len(rows) == 0:
            return []

        tracked: list[TrackedObject] = []
        for row in rows:
            # Output columns: [x1, y1, x2, y2, track_id, score, cls, idx]
            x1, y1, x2, y2, tid, score, cls_id = row[:7]
            cls_int = int(cls_id)
            class_name = COCO_TARGET_CLASSES.get(cls_int)
            if class_name is None:
                continue
            tracked.append(
                TrackedObject(
                    track_id=int(tid),
                    bbox_xyxy=(float(x1), float(y1), float(x2), float(y2)),
                    confidence=float(score),
                    class_id=cls_int,
                    class_name=class_name,
                    category=CLASS_TO_CATEGORY[class_name],
                )
            )
        return tracked
