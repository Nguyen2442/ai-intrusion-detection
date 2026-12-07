"""Per-(roi_id, track_id) intrusion FSM with debounce, dwell, exit grace, and anti-duplicate guards."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from intrusion.domain import (
    EventType,
    IntrusionEvent,
    ObjectCategory,
    RoiConfig,
    TrackedObject,
    ZoneTrackPhase,
)
from intrusion.domain.models import utc_now
from intrusion.geometry import CompiledRoi


def _bbox_iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Compute Intersection over Union (IoU) between two xyxy bounding boxes."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


@dataclass(slots=True)
class TrackZoneState:
    """State tracked for a single (roi_id, track_id) pair."""

    roi_id: str
    track_id: int
    phase: ZoneTrackPhase = ZoneTrackPhase.OUTSIDE
    consecutive_in: int = 0
    entered_at: float | None = None
    dwell_emitted: bool = False
    last_seen_inside_at: float = 0.0
    last_seen_any_at: float = 0.0
    exit_started_at: float | None = None
    last_bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    last_confidence: float = 0.0
    last_class_name: str = "person"
    last_category: ObjectCategory = ObjectCategory.PERSON
    last_frame_number: int = 0


_PHASE_PRIORITY: dict[ZoneTrackPhase, int] = {
    ZoneTrackPhase.OUTSIDE: 0,
    ZoneTrackPhase.PENDING_ENTER: 1,
    ZoneTrackPhase.PENDING_EXIT: 2,
    ZoneTrackPhase.INSIDE: 3,
    ZoneTrackPhase.DWELLING: 4,
}


class IntrusionStateEngine:
    """Stateful intrusion evaluator producing deduplicated ENTER / DWELL / EXIT events."""

    def __init__(
        self,
        camera_id: str,
        camera_name: str,
        rois: list[RoiConfig] | None = None,
        *,
        stitch_iou_threshold: float = 0.55,
    ) -> None:
        self.camera_id = camera_id
        self.camera_name = camera_name
        self._rois: list[RoiConfig] = [r for r in (rois or []) if r.enabled]
        self._compiled_size: tuple[int, int] | None = None
        self._compiled_rois: list[CompiledRoi] = []
        self._states: dict[tuple[str, int], TrackZoneState] = {}
        self._last_exit_at: dict[tuple[str, int], float] = {}
        self._stitch_iou_threshold = stitch_iou_threshold

    def update_camera_meta(self, camera_name: str, rois: list[RoiConfig]) -> None:
        """Hot-reload camera name and RoI list while preserving valid active states."""
        self.camera_name = camera_name
        self._rois = [r for r in rois if r.enabled]
        self._compiled_size = None
        self._compiled_rois = []
        valid_roi_ids = {r.id for r in self._rois}
        self._states = {k: v for k, v in self._states.items() if k[0] in valid_roi_ids}
        self._last_exit_at = {k: v for k, v in self._last_exit_at.items() if k[0] in valid_roi_ids}

    def ensure_compiled(self, frame_width: int, frame_height: int) -> list[CompiledRoi]:
        """Compile RoIs lazily whenever frame dimensions change or RoIs reload."""
        size = (frame_width, frame_height)
        if self._compiled_size != size:
            compiled: list[CompiledRoi] = []
            for roi in self._rois:
                compiled.append(CompiledRoi(roi, frame_width, frame_height))
            self._compiled_rois = compiled
            self._compiled_size = size
        return self._compiled_rois

    @property
    def compiled_rois(self) -> list[CompiledRoi]:
        """Currently compiled RoI instances."""
        return self._compiled_rois

    @property
    def active_intrusion_count(self) -> int:
        """Number of track-zone pairs currently confirmed inside or dwelling."""
        return sum(
            1
            for st in self._states.values()
            if st.phase in (ZoneTrackPhase.INSIDE, ZoneTrackPhase.DWELLING, ZoneTrackPhase.PENDING_EXIT)
        )

    def active_roi_ids(self) -> set[str]:
        """Return set of RoI IDs that currently have an active intruder."""
        return {
            st.roi_id
            for st in self._states.values()
            if st.phase in (ZoneTrackPhase.INSIDE, ZoneTrackPhase.DWELLING, ZoneTrackPhase.PENDING_EXIT)
        }

    def reset(self) -> None:
        """Clear all tracked zone states."""
        self._states.clear()
        self._last_exit_at.clear()

    def _try_stitch_missing_track(
        self,
        roi_id: str,
        new_obj: TrackedObject,
        present_track_ids: set[int],
        now_mono: float,
        exit_grace_seconds: float,
    ) -> TrackZoneState | None:
        """Adopt active zone state if tracker reassigned ID to a stationary/re-acquired object."""
        best_key: tuple[str, int] | None = None
        best_iou = self._stitch_iou_threshold

        for (st_roi_id, old_tid), st in self._states.items():
            if st_roi_id != roi_id or old_tid in present_track_ids:
                continue
            if st.phase not in (
                ZoneTrackPhase.INSIDE,
                ZoneTrackPhase.DWELLING,
                ZoneTrackPhase.PENDING_EXIT,
            ):
                continue
            if st.last_class_name != new_obj.class_name:
                continue
            if (now_mono - st.last_seen_inside_at) > max(exit_grace_seconds, 1.0):
                continue
            iou = _bbox_iou(st.last_bbox, new_obj.bbox_xyxy)
            if iou >= best_iou:
                best_iou = iou
                best_key = (st_roi_id, old_tid)

        if best_key is None:
            return None

        old_state = self._states.pop(best_key)
        adopted = TrackZoneState(
            roi_id=roi_id,
            track_id=new_obj.track_id,
            phase=ZoneTrackPhase.DWELLING if old_state.dwell_emitted else ZoneTrackPhase.INSIDE,
            consecutive_in=old_state.consecutive_in,
            entered_at=old_state.entered_at,
            dwell_emitted=old_state.dwell_emitted,
            last_seen_inside_at=now_mono,
            last_seen_any_at=now_mono,
            last_bbox=new_obj.bbox_xyxy,
            last_confidence=new_obj.confidence,
            last_class_name=new_obj.class_name,
            last_category=new_obj.category,
            last_frame_number=old_state.last_frame_number,
        )
        self._states[(roi_id, new_obj.track_id)] = adopted
        return adopted

    def _build_event(
        self,
        *,
        event_type: EventType,
        roi: RoiConfig,
        state: TrackZoneState,
        frame_number: int,
        dwell_seconds: float,
        now_wall: datetime,
    ) -> IntrusionEvent:
        return IntrusionEvent(
            occurred_at=now_wall,
            camera_id=self.camera_id,
            camera_name=self.camera_name,
            event_type=event_type,
            object_class=state.last_class_name,
            object_category=state.last_category,
            roi_id=roi.id,
            roi_name=roi.name,
            track_id=state.track_id,
            confidence=round(state.last_confidence, 4),
            frame_number=frame_number,
            bbox=state.last_bbox,
            dwell_seconds=round(max(0.0, dwell_seconds), 3),
        )

    def step(
        self,
        tracked_objects: list[TrackedObject],
        *,
        frame_width: int,
        frame_height: int,
        frame_number: int,
        now_mono: float,
        now_wall: datetime | None = None,
    ) -> list[IntrusionEvent]:
        """Advance state machine by one frame and return newly triggered intrusion events."""
        wall_ts = now_wall or utc_now()
        compiled_rois = self.ensure_compiled(frame_width, frame_height)
        events: list[IntrusionEvent] = []

        present_track_ids = {obj.track_id for obj in tracked_objects}
        obj_by_tid = {obj.track_id: obj for obj in tracked_objects}
        per_track_phase: dict[int, ZoneTrackPhase] = {tid: ZoneTrackPhase.OUTSIDE for tid in present_track_ids}
        per_track_rois: dict[int, list[str]] = {tid: [] for tid in present_track_ids}

        roi_by_id = {c.config.id: c for c in compiled_rois}

        # 1. Evaluate every present tracked object against each compiled RoI
        for compiled in compiled_rois:
            roi = compiled.config
            for obj in tracked_objects:
                if not compiled.accepts_class(obj.class_name):
                    continue

                key = (roi.id, obj.track_id)
                state = self._states.get(key)
                already_inside = state is not None and state.phase in (
                    ZoneTrackPhase.INSIDE,
                    ZoneTrackPhase.DWELLING,
                    ZoneTrackPhase.PENDING_EXIT,
                )

                evaluation = compiled.evaluate(obj.bbox_xyxy, already_inside=already_inside)

                if state is None and evaluation.is_inside:
                    # Attempt track-loss spatial handoff before creating fresh entry state
                    state = self._try_stitch_missing_track(
                        roi.id,
                        obj,
                        present_track_ids,
                        now_mono,
                        roi.exit_grace_seconds,
                    )

                if state is None:
                    if not evaluation.is_inside:
                        continue
                    state = TrackZoneState(
                        roi_id=roi.id,
                        track_id=obj.track_id,
                        phase=ZoneTrackPhase.OUTSIDE,
                        last_seen_any_at=now_mono,
                    )
                    self._states[key] = state

                state.last_seen_any_at = now_mono
                state.last_bbox = obj.bbox_xyxy
                state.last_confidence = obj.confidence
                state.last_class_name = obj.class_name
                state.last_category = obj.category
                state.last_frame_number = frame_number

                if evaluation.is_inside:
                    state.last_seen_inside_at = now_mono
                    if state.phase in (ZoneTrackPhase.OUTSIDE, ZoneTrackPhase.PENDING_ENTER):
                        state.phase = ZoneTrackPhase.PENDING_ENTER
                        state.consecutive_in += 1

                        last_exit = self._last_exit_at.get(key)
                        cooldown_ok = (
                            last_exit is None
                            or (now_mono - last_exit) >= roi.reentry_cooldown_seconds
                        )
                        if state.consecutive_in >= roi.enter_debounce_frames and cooldown_ok:
                            state.phase = ZoneTrackPhase.INSIDE
                            state.entered_at = now_mono
                            state.dwell_emitted = False
                            events.append(
                                self._build_event(
                                    event_type=EventType.ENTER,
                                    roi=roi,
                                    state=state,
                                    frame_number=frame_number,
                                    dwell_seconds=0.0,
                                    now_wall=wall_ts,
                                )
                            )
                    elif state.phase in (
                        ZoneTrackPhase.INSIDE,
                        ZoneTrackPhase.DWELLING,
                        ZoneTrackPhase.PENDING_EXIT,
                    ):
                        # Recover cleanly from PENDING_EXIT if object stepped back inside grace window
                        state.phase = (
                            ZoneTrackPhase.DWELLING if state.dwell_emitted else ZoneTrackPhase.INSIDE
                        )
                        state.exit_started_at = None
                        if state.entered_at is not None and not state.dwell_emitted:
                            dwell = now_mono - state.entered_at
                            if dwell >= roi.dwell_seconds:
                                state.dwell_emitted = True
                                state.phase = ZoneTrackPhase.DWELLING
                                events.append(
                                    self._build_event(
                                        event_type=EventType.DWELL,
                                        roi=roi,
                                        state=state,
                                        frame_number=frame_number,
                                        dwell_seconds=dwell,
                                        now_wall=wall_ts,
                                    )
                                )
                else:
                    # Object is present in frame, but evaluated OUTSIDE this RoI
                    if state.phase == ZoneTrackPhase.PENDING_ENTER:
                        # Jitter before confirmation -> reset cleanly without emitting ENTER
                        self._states.pop(key, None)
                        continue
                    if state.phase in (ZoneTrackPhase.INSIDE, ZoneTrackPhase.DWELLING):
                        state.phase = ZoneTrackPhase.PENDING_EXIT
                        state.exit_started_at = now_mono

        # 2. Process missing tracks or tracks in PENDING_EXIT beyond grace window
        to_delete: list[tuple[str, int]] = []
        for key, state in list(self._states.items()):
            roi_id, tid = key
            compiled = roi_by_id.get(roi_id)
            if compiled is None:
                to_delete.append(key)
                continue
            roi = compiled.config

            if tid not in present_track_ids:
                if state.phase == ZoneTrackPhase.PENDING_ENTER:
                    if (now_mono - state.last_seen_inside_at) >= min(0.5, roi.exit_grace_seconds):
                        to_delete.append(key)
                    continue
                if state.phase in (ZoneTrackPhase.INSIDE, ZoneTrackPhase.DWELLING):
                    state.phase = ZoneTrackPhase.PENDING_EXIT
                    state.exit_started_at = now_mono

            if state.phase == ZoneTrackPhase.PENDING_EXIT:
                exit_ref = state.exit_started_at if state.exit_started_at is not None else state.last_seen_inside_at
                if (now_mono - exit_ref) >= roi.exit_grace_seconds:
                    total_dwell = (
                        (state.last_seen_inside_at - state.entered_at)
                        if state.entered_at is not None
                        else 0.0
                    )
                    events.append(
                        self._build_event(
                            event_type=EventType.EXIT,
                            roi=roi,
                            state=state,
                            frame_number=frame_number,
                            dwell_seconds=total_dwell,
                            now_wall=wall_ts,
                        )
                    )
                    self._last_exit_at[key] = now_mono
                    to_delete.append(key)

        for key in to_delete:
            self._states.pop(key, None)

        # Garbage collect expired cooldown timestamps
        expired_cooldowns = [
            k
            for k, ts in self._last_exit_at.items()
            if (now_mono - ts) > 300.0
        ]
        for key in expired_cooldowns:
            self._last_exit_at.pop(key, None)

        # 3. Annotate TrackedObject UI status
        for (roi_id, tid), state in self._states.items():
            if tid not in obj_by_tid:
                continue
            if _PHASE_PRIORITY[state.phase] > _PHASE_PRIORITY[per_track_phase[tid]]:
                per_track_phase[tid] = state.phase
            if state.phase in (
                ZoneTrackPhase.INSIDE,
                ZoneTrackPhase.DWELLING,
                ZoneTrackPhase.PENDING_EXIT,
            ):
                per_track_rois[tid].append(roi_id)

        for obj in tracked_objects:
            obj.phase = per_track_phase.get(obj.track_id, ZoneTrackPhase.OUTSIDE)
            obj.active_rois = tuple(per_track_rois.get(obj.track_id, ()))

        return events
