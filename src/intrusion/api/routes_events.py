"""Event query, statistics summary, SSE live stream, and capture retrieval endpoints."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse

from intrusion.api.deps import ContainerDep
from intrusion.domain import (
    EventListResponse,
    EventQuery,
    EventType,
    IntrusionEvent,
    ObjectCategory,
)

router = APIRouter(prefix="/api/v1", tags=["events"])


@router.get("/events", response_model=EventListResponse)
async def list_events(
    container: ContainerDep,
    camera_id: str | None = None,
    event_type: EventType | None = None,
    object_class: str | None = None,
    object_category: ObjectCategory | None = None,
    roi_id: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> EventListResponse:
    """Query persisted intrusion events with rich filters and pagination."""
    q = EventQuery(
        camera_id=camera_id,
        event_type=event_type,
        object_class=object_class,
        object_category=object_category,
        roi_id=roi_id,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset,
    )
    return await container.event_repo.query(q)


@router.get("/events/stats/summary")
async def get_event_stats(container: ContainerDep) -> dict:
    """Return event breakdown counts by camera, event type, and object class."""
    by_camera = await container.event_repo.count_by_camera()
    total = await container.event_repo.total_count()

    async with container.db.conn.execute(
        "SELECT event_type, COUNT(*) AS cnt FROM events GROUP BY event_type"
    ) as cur:
        by_type = {row["event_type"]: int(row["cnt"]) for row in await cur.fetchall()}

    async with container.db.conn.execute(
        "SELECT object_class, COUNT(*) AS cnt FROM events GROUP BY object_class"
    ) as cur:
        by_class = {row["object_class"]: int(row["cnt"]) for row in await cur.fetchall()}

    return {
        "total": total,
        "by_camera": by_camera,
        "by_type": by_type,
        "by_class": by_class,
    }


@router.get("/events/stream")
async def stream_events_sse(
    container: ContainerDep,
    camera_id: str | None = None,
) -> StreamingResponse:
    """Server-Sent Events (SSE) stream pushing intrusion events in real time."""
    sub = container.event_bus.subscribe()

    async def event_generator():
        try:
            yield "event: connected\ndata: {\"status\": \"ok\"}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(sub.get(), timeout=15.0)
                    ev = msg.get("event", {})
                    if camera_id and ev.get("camera_id") != camera_id:
                        continue
                    yield f"event: intrusion\ndata: {json.dumps(ev)}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            container.event_bus.unsubscribe(sub)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/events/{event_id}", response_model=IntrusionEvent)
async def get_event(
    event_id: str,
    container: ContainerDep,
) -> IntrusionEvent:
    """Fetch a single intrusion event by ID."""
    ev = await container.event_repo.get(event_id)
    if ev is None:
        raise HTTPException(status_code=404, detail=f"Event '{event_id}' not found")
    return ev


@router.delete("/events")
async def clear_events(
    container: ContainerDep,
    camera_id: str | None = None,
) -> dict:
    """Clear stored events (all or filtered by camera_id)."""
    deleted = await container.event_repo.clear(camera_id=camera_id)
    return {"deleted": deleted}


@router.get("/captures/{capture_path:path}")
async def get_capture_image(
    capture_path: str,
    container: ContainerDep,
) -> FileResponse:
    """Serve a stored JPEG capture snapshot safely."""
    resolved = container.captures.resolve_path(capture_path)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Capture image not found")
    return FileResponse(resolved, media_type="image/jpeg")
