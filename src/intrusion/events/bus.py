"""Async EventBus bridging detection workers to SQLite, captures, WS/SSE, and webhooks."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass

import httpx
import numpy as np

from intrusion.domain import IntrusionEvent
from intrusion.storage.captures import CaptureStorage
from intrusion.storage.repositories import EventRepository

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class PendingEventItem:
    """Queued intrusion event bundled with an optional annotated snapshot."""

    event: IntrusionEvent
    snapshot_bgr: np.ndarray | None = None


class EventBus:
    """Central asynchronous event dispatcher with bounded backpressure."""

    def __init__(
        self,
        event_repo: EventRepository,
        capture_storage: CaptureStorage,
        *,
        webhook_urls: list[str] | None = None,
        queue_maxsize: int = 2048,
    ) -> None:
        self.event_repo = event_repo
        self.capture_storage = capture_storage
        self.webhook_urls = list(webhook_urls or [])
        self._queue: asyncio.Queue[PendingEventItem] = asyncio.Queue(maxsize=queue_maxsize)
        self._subscribers: set[asyncio.Queue[dict]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._http_client: httpx.AsyncClient | None = None

    async def start(self) -> None:
        """Start the background event processing loop."""
        self._loop = asyncio.get_running_loop()
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=5.0)
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._consume_loop(), name="event-bus-consumer")

    async def stop(self) -> None:
        """Drain remaining events briefly and close background resources."""
        if self._worker_task is not None:
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None
        if self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    def subscribe(self, maxsize: int = 256) -> asyncio.Queue[dict]:
        """Register a real-time subscriber queue for WebSocket or SSE."""
        q: asyncio.Queue[dict] = asyncio.Queue(maxsize=maxsize)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict]) -> None:
        """Remove a real-time subscriber queue."""
        self._subscribers.discard(q)

    def publish_from_thread(
        self,
        event: IntrusionEvent,
        snapshot_bgr: np.ndarray | None = None,
    ) -> None:
        """Submit an event safely from a synchronous worker thread."""
        if self._loop is None or self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._enqueue_nowait, PendingEventItem(event, snapshot_bgr))

    async def publish(
        self,
        event: IntrusionEvent,
        snapshot_bgr: np.ndarray | None = None,
    ) -> None:
        """Submit an event directly from async code."""
        self._enqueue_nowait(PendingEventItem(event, snapshot_bgr))

    def _enqueue_nowait(self, item: PendingEventItem) -> None:
        if self._queue.full():
            try:
                self._queue.get_nowait()
                logger.warning("EventBus queue full; dropped oldest unconsumed event")
            except asyncio.QueueEmpty:
                pass
        self._queue.put_nowait(item)

    async def _consume_loop(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                await self._process_item(item)
            except Exception:
                logger.exception("Failed processing intrusion event %s", item.event.id)
            finally:
                self._queue.task_done()

    async def _process_item(self, item: PendingEventItem) -> None:
        event = item.event
        if item.snapshot_bgr is not None:
            rel_path = await asyncio.to_thread(
                self.capture_storage.save_jpeg,
                camera_id=event.camera_id,
                event_id=event.id,
                occurred_at=event.occurred_at,
                frame_bgr=item.snapshot_bgr,
            )
            event.capture_path = rel_path
            event.capture_url = f"/api/v1/captures/{rel_path}"

        await self.event_repo.insert(event)
        payload = {"type": "intrusion_event", "event": event.model_dump(mode="json")}

        for sub in list(self._subscribers):
            if sub.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    sub.get_nowait()
            sub.put_nowait(payload)

        if self.webhook_urls and self._http_client is not None:
            asyncio.create_task(self._dispatch_webhooks(event))

    async def _dispatch_webhooks(self, event: IntrusionEvent) -> None:
        assert self._http_client is not None
        data = event.model_dump(mode="json")
        for url in self.webhook_urls:
            try:
                resp = await self._http_client.post(url, json=data)
                if resp.status_code >= 400:
                    logger.warning("Webhook %s returned HTTP %s", url, resp.status_code)
            except Exception as exc:
                logger.warning("Webhook %s delivery failed: %s", url, exc)
