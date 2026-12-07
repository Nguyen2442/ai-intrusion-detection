"""Async repository classes for Camera and IntrusionEvent persistence."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from intrusion.domain import (
    CameraConfig,
    CameraCreate,
    CameraUpdate,
    EventListResponse,
    EventQuery,
    EventType,
    IntrusionEvent,
    ObjectCategory,
    RoiConfig,
)
from intrusion.domain.models import utc_now
from intrusion.storage.database import DatabaseManager


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _dump_dt(dt: datetime) -> str:
    return dt.isoformat()


class CameraRepository:
    """Async persistence layer for registered RTSP cameras and their RoIs."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_model(row: Any) -> CameraConfig:
        rois_raw = json.loads(row["rois_json"] or "[]")
        return CameraConfig(
            id=row["id"],
            name=row["name"],
            rtsp_url=row["rtsp_url"],
            enabled=bool(row["enabled"]),
            confidence_threshold=float(row["confidence_threshold"]),
            target_fps=float(row["target_fps"]),
            rois=[RoiConfig.model_validate(item) for item in rois_raw],
            created_at=_parse_dt(row["created_at"]),
            updated_at=_parse_dt(row["updated_at"]),
        )

    async def list_all(self) -> list[CameraConfig]:
        """Return all registered cameras ordered by creation time."""
        async with self.db.conn.execute(
            "SELECT * FROM cameras ORDER BY created_at ASC, id ASC"
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_model(r) for r in rows]

    async def get(self, camera_id: str) -> CameraConfig | None:
        """Fetch a single camera by ID."""
        async with self.db.conn.execute(
            "SELECT * FROM cameras WHERE id = ?", (camera_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_model(row) if row is not None else None

    async def create(self, payload: CameraCreate) -> CameraConfig:
        """Insert a new camera record; raises ValueError if ID already exists."""
        now = utc_now()
        camera = CameraConfig(
            id=payload.id,
            name=payload.name,
            rtsp_url=payload.rtsp_url,
            enabled=payload.enabled,
            confidence_threshold=payload.confidence_threshold,
            target_fps=payload.target_fps,
            rois=payload.rois,
            created_at=now,
            updated_at=now,
        )
        rois_json = json.dumps([r.model_dump(mode="json") for r in camera.rois])
        async with self.db.write_lock:
            existing = await self.get(camera.id)
            if existing is not None:
                raise ValueError(f"Camera '{camera.id}' already exists")
            await self.db.conn.execute(
                """
                INSERT INTO cameras (
                    id, name, rtsp_url, enabled, confidence_threshold, target_fps,
                    rois_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    camera.id,
                    camera.name,
                    camera.rtsp_url,
                    int(camera.enabled),
                    camera.confidence_threshold,
                    camera.target_fps,
                    rois_json,
                    _dump_dt(camera.created_at),
                    _dump_dt(camera.updated_at),
                ),
            )
            await self.db.conn.commit()
        return camera

    async def upsert(self, payload: CameraCreate) -> CameraConfig:
        """Create or replace a camera record."""
        existing = await self.get(payload.id)
        if existing is None:
            return await self.create(payload)
        updated = await self.update(
            payload.id,
            CameraUpdate(
                name=payload.name,
                rtsp_url=payload.rtsp_url,
                enabled=payload.enabled,
                confidence_threshold=payload.confidence_threshold,
                target_fps=payload.target_fps,
                rois=payload.rois,
            ),
        )
        assert updated is not None
        return updated

    async def update(self, camera_id: str, patch: CameraUpdate) -> CameraConfig | None:
        """Apply partial updates to an existing camera."""
        async with self.db.write_lock:
            existing = await self.get(camera_id)
            if existing is None:
                return None

            updated = existing.model_copy(
                update={
                    "name": patch.name if patch.name is not None else existing.name,
                    "rtsp_url": patch.rtsp_url if patch.rtsp_url is not None else existing.rtsp_url,
                    "enabled": patch.enabled if patch.enabled is not None else existing.enabled,
                    "confidence_threshold": (
                        patch.confidence_threshold
                        if patch.confidence_threshold is not None
                        else existing.confidence_threshold
                    ),
                    "target_fps": (
                        patch.target_fps if patch.target_fps is not None else existing.target_fps
                    ),
                    "rois": patch.rois if patch.rois is not None else existing.rois,
                    "updated_at": utc_now(),
                }
            )
            rois_json = json.dumps([r.model_dump(mode="json") for r in updated.rois])
            await self.db.conn.execute(
                """
                UPDATE cameras
                SET name = ?, rtsp_url = ?, enabled = ?, confidence_threshold = ?,
                    target_fps = ?, rois_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    updated.name,
                    updated.rtsp_url,
                    int(updated.enabled),
                    updated.confidence_threshold,
                    updated.target_fps,
                    rois_json,
                    _dump_dt(updated.updated_at),
                    camera_id,
                ),
            )
            await self.db.conn.commit()
            return updated

    async def delete(self, camera_id: str) -> bool:
        """Delete a camera by ID, returning True if a row was removed."""
        async with self.db.write_lock:
            cursor = await self.db.conn.execute("DELETE FROM cameras WHERE id = ?", (camera_id,))
            await self.db.conn.commit()
            return cursor.rowcount > 0


class EventRepository:
    """Async persistence layer for intrusion events and per-camera statistics."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_model(row: Any) -> IntrusionEvent:
        bbox_list = json.loads(row["bbox_json"])
        cap_path = row["capture_path"]
        return IntrusionEvent(
            id=row["id"],
            occurred_at=_parse_dt(row["occurred_at"]),
            camera_id=row["camera_id"],
            camera_name=row["camera_name"],
            event_type=EventType(row["event_type"]),
            object_class=row["object_class"],
            object_category=ObjectCategory(row["object_category"]),
            roi_id=row["roi_id"],
            roi_name=row["roi_name"],
            track_id=int(row["track_id"]),
            confidence=float(row["confidence"]),
            frame_number=int(row["frame_number"]),
            bbox=(
                float(bbox_list[0]),
                float(bbox_list[1]),
                float(bbox_list[2]),
                float(bbox_list[3]),
            ),
            dwell_seconds=float(row["dwell_seconds"]),
            capture_path=cap_path,
            capture_url=f"/api/v1/captures/{cap_path}" if cap_path else None,
        )

    async def insert(self, event: IntrusionEvent) -> None:
        """Persist a single intrusion event."""
        async with self.db.write_lock:
            await self.db.conn.execute(
                """
                INSERT INTO events (
                    id, occurred_at, camera_id, camera_name, event_type,
                    object_class, object_category, roi_id, roi_name,
                    track_id, confidence, frame_number, bbox_json,
                    dwell_seconds, capture_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.id,
                    _dump_dt(event.occurred_at),
                    event.camera_id,
                    event.camera_name,
                    event.event_type.value,
                    event.object_class,
                    event.object_category.value,
                    event.roi_id,
                    event.roi_name,
                    event.track_id,
                    event.confidence,
                    event.frame_number,
                    json.dumps(list(event.bbox)),
                    event.dwell_seconds,
                    event.capture_path,
                ),
            )
            await self.db.conn.commit()

    async def get(self, event_id: str) -> IntrusionEvent | None:
        """Retrieve a single intrusion event by ID."""
        async with self.db.conn.execute(
            "SELECT * FROM events WHERE id = ?", (event_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_model(row) if row is not None else None

    async def query(self, params: EventQuery) -> EventListResponse:
        """Filter and paginate events ordered newest-first."""
        clauses: list[str] = []
        args: list[Any] = []

        if params.camera_id:
            clauses.append("camera_id = ?")
            args.append(params.camera_id)
        if params.event_type:
            clauses.append("event_type = ?")
            args.append(params.event_type.value)
        if params.object_class:
            clauses.append("object_class = ?")
            args.append(params.object_class)
        if params.object_category:
            clauses.append("object_category = ?")
            args.append(params.object_category.value)
        if params.roi_id:
            clauses.append("roi_id = ?")
            args.append(params.roi_id)
        if params.start_time:
            clauses.append("occurred_at >= ?")
            args.append(_dump_dt(params.start_time))
        if params.end_time:
            clauses.append("occurred_at <= ?")
            args.append(_dump_dt(params.end_time))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        async with self.db.conn.execute(
            f"SELECT COUNT(*) AS cnt FROM events {where_sql}", tuple(args)
        ) as count_cursor:
            count_row = await count_cursor.fetchone()
            total = int(count_row["cnt"]) if count_row is not None else 0

        async with self.db.conn.execute(
            f"""
            SELECT * FROM events
            {where_sql}
            ORDER BY occurred_at DESC
            LIMIT ? OFFSET ?
            """,
            (*args, params.limit, params.offset),
        ) as cursor:
            rows = await cursor.fetchall()

        return EventListResponse(
            items=[self._row_to_model(r) for r in rows],
            total=total,
            limit=params.limit,
            offset=params.offset,
        )

    async def count_by_camera(self) -> dict[str, int]:
        """Return total stored event count grouped by camera_id."""
        async with self.db.conn.execute(
            "SELECT camera_id, COUNT(*) AS cnt FROM events GROUP BY camera_id"
        ) as cursor:
            rows = await cursor.fetchall()
        return {row["camera_id"]: int(row["cnt"]) for row in rows}

    async def total_count(self) -> int:
        """Return total number of stored events."""
        async with self.db.conn.execute("SELECT COUNT(*) AS cnt FROM events") as cursor:
            row = await cursor.fetchone()
        return int(row["cnt"]) if row is not None else 0

    async def clear(self, camera_id: str | None = None) -> int:
        """Delete stored events (optionally scoped to one camera)."""
        async with self.db.write_lock:
            if camera_id:
                cursor = await self.db.conn.execute(
                    "DELETE FROM events WHERE camera_id = ?", (camera_id,)
                )
            else:
                cursor = await self.db.conn.execute("DELETE FROM events")
            await self.db.conn.commit()
            return cursor.rowcount
