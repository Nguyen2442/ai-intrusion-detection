"""OpenCV frame annotator rendering RoIs, tracked bounding boxes, state badges, and alert HUD."""

from __future__ import annotations

import cv2
import numpy as np

from intrusion.domain import CameraRuntimeState, TrackedObject, ZoneTrackPhase
from intrusion.geometry import CompiledRoi

# BGR colors for OpenCV drawing
_PHASE_COLORS: dict[ZoneTrackPhase, tuple[int, int, int]] = {
    ZoneTrackPhase.OUTSIDE: (248, 189, 56),         # Sky blue (#38bdf8)
    ZoneTrackPhase.PENDING_ENTER: (11, 158, 245),   # Amber (#f59e0b)
    ZoneTrackPhase.INSIDE: (22, 115, 249),          # Orange (#f97316)
    ZoneTrackPhase.PENDING_EXIT: (22, 115, 249),    # Orange
    ZoneTrackPhase.DWELLING: (68, 68, 239),         # Red (#ef4444)
}

_ROI_IDLE_COLOR = (94, 197, 34)    # Green (#22c55e)
_ROI_ALERT_COLOR = (68, 68, 239)   # Red (#ef4444)


def draw_annotations(
    frame_bgr: np.ndarray,
    *,
    compiled_rois: list[CompiledRoi],
    active_roi_ids: set[str],
    tracked_objects: list[TrackedObject],
    runtime: CameraRuntimeState,
    camera_name: str,
) -> np.ndarray:
    """Render semi-transparent RoIs, object detections/tracks, and telemetry HUD onto a copy."""
    canvas = frame_bgr.copy()
    h, w = canvas.shape[:2]

    # 1. Translucent RoI overlay (blend only per-RoI bounding crop for 10x lower memory copy)
    for roi in compiled_rois:
        pts = np.array(roi.vertices_px, dtype=np.int32)
        is_alert = roi.config.id in active_roi_ids
        color = _ROI_ALERT_COLOR if is_alert else _ROI_IDLE_COLOR

        rx1 = max(0, int(pts[:, 0].min()))
        ry1 = max(0, int(pts[:, 1].min()))
        rx2 = min(w, int(pts[:, 0].max()) + 1)
        ry2 = min(h, int(pts[:, 1].max()) + 1)
        if rx2 > rx1 and ry2 > ry1:
            crop = canvas[ry1:ry2, rx1:rx2]
            crop_overlay = crop.copy()
            shifted = (pts - np.array([[rx1, ry1]], dtype=np.int32)).reshape((-1, 1, 2))
            cv2.fillPoly(crop_overlay, [shifted], color)
            cv2.addWeighted(crop_overlay, 0.18, crop, 0.82, 0.0, crop)

        poly_pts = pts.reshape((-1, 1, 2))
        thickness = 3 if is_alert else 2
        cv2.polylines(
            canvas,
            [poly_pts],
            isClosed=True,
            color=color,
            thickness=thickness,
            lineType=cv2.LINE_AA,
        )

        # Label top-most RoI vertex cleanly below the top HUD bar
        lx, ly = min(roi.vertices_px, key=lambda p: (p[1], p[0]))
        ly_clamped = max(56, min(h - 10, ly - 8))
        lx_clamped = max(8, min(w - 180, lx))
        tag = f"{roi.config.name} [{'ALERT' if is_alert else 'ARMED'}]"
        cv2.putText(
            canvas,
            tag,
            (lx_clamped, ly_clamped),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            color,
            2,
            cv2.LINE_AA,
        )

    # 2. Tracked bounding boxes and phase badges
    for obj in tracked_objects:
        x1, y1, x2, y2 = [round(v) for v in obj.bbox_xyxy]
        x1 = max(0, min(w - 1, x1))
        y1 = max(0, min(h - 1, y1))
        x2 = max(0, min(w - 1, x2))
        y2 = max(0, min(h - 1, y2))

        color = _PHASE_COLORS.get(obj.phase, (248, 189, 56))
        cv2.rectangle(canvas, (x1, y1), (x2, y2), color, 2)

        # Foot anchor dot
        fx, fy = (x1 + x2) // 2, y2
        cv2.circle(canvas, (fx, fy), 4, color, -1)

        phase_suffix = f" [{obj.phase.value}]" if obj.phase != ZoneTrackPhase.OUTSIDE else ""
        label = f"#{obj.track_id} {obj.class_name} {obj.confidence:.2f}{phase_suffix}"
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        # Keep label clear of the 34px HUD bar at top
        ty_top = y1 - th - 8
        if ty_top < 36:
            ty_top = min(h - th - 8, y1 + 2)
        cv2.rectangle(canvas, (x1, ty_top), (min(w - 1, x1 + tw + 8), ty_top + th + 8), color, -1)
        cv2.putText(
            canvas,
            label,
            (x1 + 4, ty_top + th + 3),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (15, 23, 42),
            1,
            cv2.LINE_AA,
        )

    # 3. Minimalist Top HUD bar
    has_alarm = runtime.active_intrusions > 0
    bar_color = (30, 30, 150) if has_alarm else (20, 24, 33)
    cv2.rectangle(canvas, (0, 0), (w, 34), bar_color, -1)
    hud_left = f"{camera_name} | {runtime.inference_fps:.1f} FPS | {runtime.latency_ms:.1f} ms"
    cv2.putText(
        canvas,
        hud_left,
        (12, 23),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.58,
        (241, 245, 249),
        1,
        cv2.LINE_AA,
    )
    if has_alarm:
        alarm_txt = f"INTRUSION ({runtime.active_intrusions})"
        cv2.putText(
            canvas,
            alarm_txt,
            (max(12, w - 190), 23),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.62,
            (120, 220, 255),
            2,
            cv2.LINE_AA,
        )

    return canvas


def stamp_event_snapshot(
    annotated_bgr: np.ndarray,
    *,
    event_type: str,
    object_class: str,
    track_id: int,
    bbox_xyxy: tuple[float, float, float, float],
    dwell_seconds: float,
) -> np.ndarray:
    """Ensure saved event evidence clearly highlights the triggering object even on EXIT."""
    snap = annotated_bgr.copy()
    h, w = snap.shape[:2]
    x1, y1, x2, y2 = [round(v) for v in bbox_xyxy]
    x1 = max(0, min(w - 1, x1))
    y1 = max(0, min(h - 1, y1))
    x2 = max(0, min(w - 1, x2))
    y2 = max(0, min(h - 1, y2))

    if event_type == "EXIT" and x2 > x1 and y2 > y1:
        # Highlight last known region when track already exited frame
        cv2.rectangle(snap, (x1, y1), (x2, y2), (203, 213, 225), 2)
        tag = f"EXITED #{track_id} {object_class} ({dwell_seconds:.1f}s)"
        ty = max(54, y1 - 8)
        cv2.putText(
            snap,
            tag,
            (x1, ty),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (226, 232, 240),
            2,
            cv2.LINE_AA,
        )

    banner = f"EVENT: {event_type} | #{track_id} {object_class}"
    cv2.putText(
        snap,
        banner,
        (12, max(54, h - 14)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.58,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )
    return snap
