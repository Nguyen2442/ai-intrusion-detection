"""Unit tests for IntrusionStateEngine FSM, debounce, dwell, exit, and anti-duplicate logic."""

from intrusion.domain import (
    AnchorStrategy,
    CoordMode,
    EventType,
    ObjectCategory,
    RoiConfig,
    RoiShape,
    TrackedObject,
    ZoneTrackPhase,
)
from intrusion.engine.state_machine import IntrusionStateEngine


def _make_roi(**overrides) -> RoiConfig:
    defaults = dict(
        id="zone_1",
        name="Restricted Area",
        shape=RoiShape.RECTANGLE,
        coord_mode=CoordMode.PIXEL,
        points=[(200, 200), (500, 500)],
        anchor_strategy=AnchorStrategy.BOTTOM_CENTER,
        enter_debounce_frames=3,
        dwell_seconds=3.0,
        exit_grace_seconds=1.5,
        reentry_cooldown_seconds=2.0,
        boundary_margin_px=10.0,
    )
    defaults.update(overrides)
    return RoiConfig(**defaults)


def _obj(tid: int, bbox: tuple[float, float, float, float], cls_name: str = "person") -> TrackedObject:
    cat = ObjectCategory.PERSON if cls_name == "person" else ObjectCategory.VEHICLE
    return TrackedObject(
        track_id=tid,
        bbox_xyxy=bbox,
        confidence=0.88,
        class_id=0 if cls_name == "person" else 2,
        class_name=cls_name,
        category=cat,
    )


INSIDE_BBOX = (300.0, 250.0, 360.0, 400.0)   # bottom center (330, 400) inside [200..500]
OUTSIDE_BBOX = (50.0, 50.0, 110.0, 150.0)    # bottom center (80, 150) outside


def test_enter_dwell_exit_lifecycle_without_duplicates() -> None:
    engine = IntrusionStateEngine("cam_1", "Factory Gate", [_make_roi()])

    # Frames 1-2: inside but below enter_debounce_frames=3 -> no event yet
    assert engine.step([_obj(1, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=1, now_mono=1.0) == []
    assert engine.step([_obj(1, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=2, now_mono=1.2) == []

    # Frame 3: reaches debounce=3 -> emits ENTER once
    ev3 = engine.step([_obj(1, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=3, now_mono=1.4)
    assert len(ev3) == 1
    assert ev3[0].event_type == EventType.ENTER
    assert ev3[0].track_id == 1
    assert ev3[0].dwell_seconds == 0.0

    # Stay inside 2.5s (1.4 -> 3.9s) -> still < 3.0s dwell -> no duplicate ENTER
    assert engine.step([_obj(1, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=10, now_mono=3.9) == []

    # Stay inside >= 3.0s (at t=4.5s -> dwell=3.1s) -> emits DWELL once
    ev_dwell = engine.step([_obj(1, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=15, now_mono=4.5)
    assert len(ev_dwell) == 1
    assert ev_dwell[0].event_type == EventType.DWELL
    assert ev_dwell[0].dwell_seconds >= 3.0

    # Stay another 10s -> ZERO duplicate DWELL or ENTER events
    for idx, t in enumerate([6.0, 8.0, 10.0, 14.0], start=20):
        assert engine.step([_obj(1, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=idx, now_mono=t) == []

    # Move outside at t=15.0 -> enters PENDING_EXIT grace window, no EXIT yet
    assert engine.step([_obj(1, OUTSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=30, now_mono=15.0) == []

    # Still within exit_grace_seconds=1.5s at t=16.0 -> no EXIT yet
    assert engine.step([_obj(1, OUTSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=31, now_mono=16.0) == []

    # Past grace window at t=16.6 (last seen inside was 14.0, >1.5s ago) -> emits EXIT once
    ev_exit = engine.step([_obj(1, OUTSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=32, now_mono=16.6)
    assert len(ev_exit) == 1
    assert ev_exit[0].event_type == EventType.EXIT
    assert ev_exit[0].dwell_seconds >= 12.5


def test_single_frame_false_positive_filtered_by_debounce() -> None:
    engine = IntrusionStateEngine("cam_1", "Gate", [_make_roi(enter_debounce_frames=3)])
    assert engine.step([_obj(7, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=1, now_mono=0.1) == []
    assert engine.step([_obj(7, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=2, now_mono=0.2) == []
    # Vanishes on frame 3
    assert engine.step([], frame_width=800, frame_height=600, frame_number=3, now_mono=0.3) == []
    assert engine.active_intrusion_count == 0


def test_brief_occlusion_inside_zone_does_not_emit_false_exit_or_reenter() -> None:
    engine = IntrusionStateEngine("cam_1", "Store", [_make_roi(exit_grace_seconds=1.5)])
    for i, t in enumerate([1.0, 1.1, 1.2], start=1):
        evs = engine.step([_obj(5, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=i, now_mono=t)
    assert len(evs) == 1 and evs[0].event_type == EventType.ENTER

    # Object occluded / missed by detector for 0.8s (< 1.5s grace)
    assert engine.step([], frame_width=800, frame_height=600, frame_number=4, now_mono=1.6) == []
    assert engine.step([], frame_width=800, frame_height=600, frame_number=5, now_mono=2.0) == []

    # Reappears with same track_id at t=2.1 -> seamlessly continues stay without ENTER/EXIT spam
    obj5 = _obj(5, INSIDE_BBOX)
    evs_back = engine.step([obj5], frame_width=800, frame_height=600, frame_number=6, now_mono=2.1)
    assert evs_back == []
    assert obj5.phase == ZoneTrackPhase.INSIDE


def test_track_id_swap_same_spot_inherits_state_without_duplicate_enter() -> None:
    engine = IntrusionStateEngine("cam_1", "Store", [_make_roi(exit_grace_seconds=1.5)])
    for i, t in enumerate([1.0, 1.1, 1.2], start=1):
        engine.step([_obj(10, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=i, now_mono=t)

    # Track 10 disappears for 0.5s, then tracker emits track 18 at almost identical bbox
    assert engine.step([], frame_width=800, frame_height=600, frame_number=4, now_mono=1.5) == []
    obj18 = _obj(18, (302.0, 252.0, 361.0, 401.0))
    evs = engine.step([obj18], frame_width=800, frame_height=600, frame_number=5, now_mono=1.7)
    assert evs == []
    assert obj18.phase == ZoneTrackPhase.INSIDE

    # Later at t=4.3s (1.2 + 3.1s), track 18 inherits entered_at=1.2 and emits DWELL cleanly
    evs_dwell = engine.step([obj18], frame_width=800, frame_height=600, frame_number=10, now_mono=4.3)
    assert len(evs_dwell) == 1
    assert evs_dwell[0].event_type == EventType.DWELL
    assert evs_dwell[0].track_id == 18


def test_reentry_cooldown_prevents_immediate_bounce_spam() -> None:
    engine = IntrusionStateEngine(
        "cam_1",
        "Gate",
        [_make_roi(enter_debounce_frames=1, exit_grace_seconds=0.5, reentry_cooldown_seconds=2.0)],
    )
    ev1 = engine.step([_obj(3, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=1, now_mono=1.0)
    assert [e.event_type for e in ev1] == [EventType.ENTER]

    # Step outside and stay out past 0.5s grace -> EXIT at t=1.6
    assert engine.step([_obj(3, OUTSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=2, now_mono=1.1) == []
    ev_exit = engine.step([_obj(3, OUTSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=3, now_mono=1.6)
    assert [e.event_type for e in ev_exit] == [EventType.EXIT]

    # Immediately step back in at t=2.0 (within 2.0s cooldown of exit at 1.6) -> held in PENDING_ENTER
    assert engine.step([_obj(3, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=4, now_mono=2.0) == []

    # After cooldown expires (t=3.7 >= 1.6 + 2.0), genuine stay triggers ENTER
    ev_reenter = engine.step([_obj(3, INSIDE_BBOX)], frame_width=800, frame_height=600, frame_number=5, now_mono=3.7)
    assert [e.event_type for e in ev_reenter] == [EventType.ENTER]


def test_allowed_classes_filtering() -> None:
    engine = IntrusionStateEngine("cam_road", "Road", [_make_roi(allowed_classes=["car", "truck"], enter_debounce_frames=1)])
    # Person walks through car-only zone -> ignored
    assert engine.step([_obj(1, INSIDE_BBOX, "person")], frame_width=800, frame_height=600, frame_number=1, now_mono=1.0) == []
    # Car drives into zone -> triggers ENTER
    evs = engine.step([_obj(2, INSIDE_BBOX, "car")], frame_width=800, frame_height=600, frame_number=2, now_mono=1.1)
    assert len(evs) == 1
    assert evs[0].object_class == "car"
    assert evs[0].object_category == ObjectCategory.VEHICLE
