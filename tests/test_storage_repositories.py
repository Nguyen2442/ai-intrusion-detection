"""Async tests for SQLite WAL repositories, capture snapshots, and EventBus."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from intrusion.domain import (
    CameraCreate,
    CameraUpdate,
    EventQuery,
    EventType,
    IntrusionEvent,
    ObjectCategory,
    RoiConfig,
    RoiShape,
)
from intrusion.events import EventBus
from intrusion.storage import CameraRepository, CaptureStorage, DatabaseManager, EventRepository


@pytest.fixture
async def db_setup(tmp_path: Path):
    db = DatabaseManager(tmp_path / "test.db")
    await db.connect()
    yield db, CaptureStorage(tmp_path / "captures")
    await db.close()


async def test_sqlite_wal_and_camera_crud(db_setup) -> None:
    db, _ = db_setup
    async with db.conn.execute("PRAGMA journal_mode;") as cursor:
        row = await cursor.fetchone()
        assert row[0].lower() == "wal"

    repo = CameraRepository(db)
    roi = RoiConfig(
        id="zone_a",
        name="Gate A",
        shape=RoiShape.RECTANGLE,
        points=[(0.1, 0.2), (0.6, 0.8)],
    )
    created = await repo.create(
        CameraCreate(
            id="cam_factory1",
            name="Factory 1",
            rtsp_url="rtsp://127.0.0.1:8554/factory1",
            rois=[roi],
        )
    )
    assert created.id == "cam_factory1"
    assert len(created.rois) == 1

    with pytest.raises(ValueError):
        await repo.create(
            CameraCreate(
                id="cam_factory1",
                name="Duplicate",
                rtsp_url="rtsp://127.0.0.1:8554/factory1",
            )
        )

    updated = await repo.update("cam_factory1", CameraUpdate(name="Factory 1 Main", enabled=False))
    assert updated is not None
    assert updated.name == "Factory 1 Main"
    assert updated.enabled is False

    all_cams = await repo.list_all()
    assert len(all_cams) == 1
    assert await repo.delete("cam_factory1") is True
    assert await repo.get("cam_factory1") is None


async def test_event_repository_filtering_and_pagination(db_setup) -> None:
    db, _ = db_setup
    repo = EventRepository(db)
    base_time = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)

    sample_events = [
        IntrusionEvent(
            id="ev1",
            occurred_at=base_time,
            camera_id="cam_1",
            camera_name="Factory 1",
            event_type=EventType.ENTER,
            object_class="person",
            object_category=ObjectCategory.PERSON,
            roi_id="z1",
            roi_name="Zone 1",
            track_id=1,
            confidence=0.91,
            frame_number=10,
            bbox=(10.0, 20.0, 50.0, 90.0),
        ),
        IntrusionEvent(
            id="ev2",
            occurred_at=base_time + timedelta(seconds=5),
            camera_id="cam_1",
            camera_name="Factory 1",
            event_type=EventType.DWELL,
            object_class="person",
            object_category=ObjectCategory.PERSON,
            roi_id="z1",
            roi_name="Zone 1",
            track_id=1,
            confidence=0.89,
            frame_number=130,
            bbox=(12.0, 22.0, 52.0, 92.0),
            dwell_seconds=5.0,
        ),
        IntrusionEvent(
            id="ev3",
            occurred_at=base_time + timedelta(seconds=8),
            camera_id="cam_2",
            camera_name="Road 2",
            event_type=EventType.ENTER,
            object_class="truck",
            object_category=ObjectCategory.VEHICLE,
            roi_id="z_lane",
            roi_name="Restricted Lane",
            track_id=4,
            confidence=0.85,
            frame_number=240,
            bbox=(100.0, 200.0, 300.0, 420.0),
        ),
    ]
    for ev in sample_events:
        await repo.insert(ev)

    assert await repo.total_count() == 3
    counts = await repo.count_by_camera()
    assert counts == {"cam_1": 2, "cam_2": 1}

    res_cam1 = await repo.query(EventQuery(camera_id="cam_1", event_type=EventType.DWELL))
    assert res_cam1.total == 1
    assert res_cam1.items[0].id == "ev2"

    res_veh = await repo.query(EventQuery(object_category=ObjectCategory.VEHICLE))
    assert res_veh.total == 1
    assert res_veh.items[0].object_class == "truck"

    res_page = await repo.query(EventQuery(limit=2, offset=1))
    assert res_page.total == 3
    assert len(res_page.items) == 2
    assert res_page.items[0].id == "ev2"  # ordered newest-first: ev3, ev2, ev1


async def test_capture_storage_and_event_bus_end_to_end(db_setup) -> None:
    db, captures = db_setup
    repo = EventRepository(db)
    bus = EventBus(repo, captures)
    await bus.start()
    sub = bus.subscribe()

    try:
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        frame[20:80, 30:120] = (0, 255, 0)
        ev = IntrusionEvent(
            id="evt_bus_01",
            camera_id="cam_cctv3",
            camera_name="CCTV 3",
            event_type=EventType.ENTER,
            object_class="person",
            object_category=ObjectCategory.PERSON,
            roi_id="entrance",
            roi_name="Entrance",
            track_id=9,
            confidence=0.92,
            frame_number=42,
            bbox=(30.0, 20.0, 120.0, 80.0),
        )
        await bus.publish(ev, snapshot_bgr=frame)

        msg = await asyncio.wait_for(sub.get(), timeout=2.0)
        assert msg["type"] == "intrusion_event"
        assert msg["event"]["id"] == "evt_bus_01"
        assert msg["event"]["capture_path"] is not None
        assert msg["event"]["capture_url"] == f"/api/v1/captures/{msg['event']['capture_path']}"

        saved = await repo.get("evt_bus_01")
        assert saved is not None
        assert saved.capture_path == msg["event"]["capture_path"]
        assert captures.resolve_path(saved.capture_path) is not None
        # Path traversal must be rejected safely
        assert captures.resolve_path("../../etc/passwd") is None
    finally:
        bus.unsubscribe(sub)
        await bus.stop()
