"""Real-time WebSocket, SSE, and async Webhook delivery tests."""

import asyncio
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from intrusion.api.routes_events import stream_events_sse
from intrusion.config import AppSettings
from intrusion.domain import EventType, IntrusionEvent, ObjectCategory
from intrusion.main import create_app


def _sample_event(eid: str = "evt_rt_1") -> IntrusionEvent:
    return IntrusionEvent(
        id=eid,
        camera_id="cam_cctv3",
        camera_name="CCTV 3",
        event_type=EventType.DWELL,
        object_class="person",
        object_category=ObjectCategory.PERSON,
        roi_id="zone_entrance",
        roi_name="Entrance",
        track_id=4,
        confidence=0.87,
        frame_number=101,
        bbox=(50.0, 60.0, 140.0, 220.0),
        dwell_seconds=3.5,
    )


def test_websocket_receives_telemetry_and_live_events(tmp_path: Path) -> None:
    settings = AppSettings(
        data_dir=tmp_path,
        db_path=tmp_path / "ws.db",
        captures_dir=tmp_path / "captures",
        auto_start_workers=False,
    )
    app = create_app(settings, load_detector=False)
    with TestClient(app) as client:
        container = app.state.container
        with client.websocket_connect("/ws/events") as ws:
            # First message is immediate 1s telemetry heartbeat
            first = ws.receive_json()
            assert first["type"] == "telemetry"
            assert "metrics" in first

            # Publish a live event and receive it over WS
            client.portal.call(container.event_bus.publish, _sample_event("evt_ws_1"))
            received = None
            for _ in range(5):
                msg = ws.receive_json()
                if msg.get("type") == "intrusion_event":
                    received = msg
                    break
            assert received is not None
            assert received["event"]["id"] == "evt_ws_1"
            assert received["event"]["event_type"] == "DWELL"


async def test_sse_stream_and_webhook_dispatch(tmp_path: Path) -> None:
    webhook_received: list[dict] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        webhook_received.append(json.loads(request.content.decode()))
        return httpx.Response(200, json={"ok": True})

    settings = AppSettings(
        data_dir=tmp_path,
        db_path=tmp_path / "sse.db",
        captures_dir=tmp_path / "captures",
        auto_start_workers=False,
        webhook_urls=["https://hooks.local/intrusion"],
    )
    app = create_app(settings, load_detector=False)

    async with app.router.lifespan_context(app):
        container = app.state.container
        # Swap EventBus http client with mock transport to verify webhook call without network
        await container.event_bus._http_client.aclose()
        container.event_bus._http_client = httpx.AsyncClient(
            transport=httpx.MockTransport(mock_handler)
        )

        sse_resp = await stream_events_sse(camera_id="cam_cctv3", container=container)
        assert sse_resp.media_type == "text/event-stream"
        gen = sse_resp.body_iterator
        try:
            handshake = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
            assert "event: connected" in handshake

            await container.event_bus.publish(_sample_event("evt_sse_1"))
            chunk = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
            assert "event: intrusion" in chunk
            data_line = [line for line in chunk.splitlines() if line.startswith("data: ")][0]
            parsed = json.loads(data_line.removeprefix("data: "))
            assert parsed["id"] == "evt_sse_1"
        finally:
            await gen.aclose()

        await asyncio.sleep(0.1)
        assert len(webhook_received) == 1
        assert webhook_received[0]["id"] == "evt_sse_1"
