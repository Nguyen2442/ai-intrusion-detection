"""WebSocket handler streaming real-time intrusion alerts and 1s telemetry heartbeats."""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from intrusion.api.deps import get_ws_container

router = APIRouter(tags=["websocket"])


@router.websocket("/ws/events")
async def ws_events_endpoint(websocket: WebSocket) -> None:
    """Push real-time intrusion events and periodic telemetry snapshots over WebSocket."""
    container = get_ws_container(websocket)
    await websocket.accept()
    sub = container.event_bus.subscribe()

    async def forward_events() -> None:
        while True:
            payload = await sub.get()
            await websocket.send_json(payload)

    async def push_telemetry() -> None:
        while True:
            metrics = await container.collect_system_metrics()
            await websocket.send_json(
                {
                    "type": "telemetry",
                    "metrics": metrics.model_dump(mode="json"),
                }
            )
            await asyncio.sleep(1.0)

    async def drain_client_messages() -> None:
        while True:
            await websocket.receive_text()

    tasks = [
        asyncio.create_task(forward_events()),
        asyncio.create_task(push_telemetry()),
        asyncio.create_task(drain_client_messages()),
    ]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, WebSocketDisconnect):
                raise exc
    except WebSocketDisconnect:
        pass
    finally:
        for task in tasks:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        container.event_bus.unsubscribe(sub)
