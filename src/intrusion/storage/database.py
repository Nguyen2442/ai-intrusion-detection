"""Async SQLite database manager configured with WAL mode and indexed schema."""

from __future__ import annotations

import asyncio
from pathlib import Path

import aiosqlite

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cameras (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    rtsp_url TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    confidence_threshold REAL NOT NULL DEFAULT 0.35,
    target_fps REAL NOT NULL DEFAULT 15.0,
    rois_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    occurred_at TEXT NOT NULL,
    camera_id TEXT NOT NULL,
    camera_name TEXT NOT NULL,
    event_type TEXT NOT NULL,
    object_class TEXT NOT NULL,
    object_category TEXT NOT NULL,
    roi_id TEXT NOT NULL,
    roi_name TEXT NOT NULL,
    track_id INTEGER NOT NULL,
    confidence REAL NOT NULL,
    frame_number INTEGER NOT NULL,
    bbox_json TEXT NOT NULL,
    dwell_seconds REAL NOT NULL DEFAULT 0.0,
    capture_path TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_cam_time ON events (camera_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_time ON events (occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_type ON events (event_type);
CREATE INDEX IF NOT EXISTS idx_events_class ON events (object_class);
CREATE INDEX IF NOT EXISTS idx_events_roi ON events (roi_id);
"""


class DatabaseManager:
    """Manages an async SQLite connection with WAL mode and schema migration."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def connect(self) -> None:
        """Open SQLite connection, enable WAL mode, and initialize tables."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.db_path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA synchronous=NORMAL;")
        await conn.execute("PRAGMA foreign_keys=ON;")
        await conn.execute("PRAGMA busy_timeout=5000;")
        await conn.executescript(SCHEMA_SQL)
        await conn.commit()
        self._conn = conn

    async def close(self) -> None:
        """Close the underlying SQLite connection."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        """Return active SQLite connection or raise if uninitialized."""
        if self._conn is None:
            raise RuntimeError("DatabaseManager is not connected")
        return self._conn

    @property
    def write_lock(self) -> asyncio.Lock:
        """Serialize write transactions across concurrent async tasks."""
        return self._write_lock
