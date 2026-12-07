"""FastAPI application factory, lifespan orchestration, and CLI entrypoint."""

from __future__ import annotations

import argparse
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from intrusion.ai import SharedYoloDetector
from intrusion.api.deps import AppContainer
from intrusion.api.routes_cameras import router as cameras_router
from intrusion.api.routes_events import router as events_router
from intrusion.api.routes_metrics import router as metrics_router
from intrusion.api.routes_streams import router as streams_router
from intrusion.api.routes_videos import router as videos_router
from intrusion.api.ws import router as ws_router
from intrusion.config import AppSettings
from intrusion.engine.pipeline import PipelineManager
from intrusion.events import EventBus
from intrusion.storage import CameraRepository, CaptureStorage, DatabaseManager, EventRepository
from intrusion.streaming import RtspSimulatorService

logger = logging.getLogger(__name__)
WEB_DIR = Path(__file__).resolve().parent / "web"


def create_app(
    settings: AppSettings | None = None,
    *,
    load_detector: bool = True,
    detector_override: SharedYoloDetector | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    cfg = settings or AppSettings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cfg.ensure_directories()
        db = DatabaseManager(cfg.db_path)
        await db.connect()

        camera_repo = CameraRepository(db)
        event_repo = EventRepository(db)
        captures = CaptureStorage(cfg.captures_dir, jpeg_quality=cfg.capture_jpeg_quality)
        event_bus = EventBus(
            event_repo,
            captures,
            webhook_urls=cfg.webhook_urls,
        )
        await event_bus.start()

        detector = detector_override
        if detector is None and load_detector:
            detector = SharedYoloDetector(
                model_path=cfg.yolo_model,
                device=cfg.yolo_device,
                imgsz=cfg.yolo_imgsz,
            )

        pipeline = PipelineManager(
            detector=detector,  # type: ignore[arg-type]
            event_bus=event_bus,
            mjpeg_quality=cfg.mjpeg_jpeg_quality,
        )
        rtsp_sim = RtspSimulatorService(
            video_dir=[cfg.uploads_dir, cfg.video_dir],
            mediamtx_config=cfg.mediamtx_config,
            rtsp_host=cfg.rtsp_host,
            rtsp_port=cfg.rtsp_port,
        )

        container = AppContainer.create(
            settings=cfg,
            db=db,
            camera_repo=camera_repo,
            event_repo=event_repo,
            captures=captures,
            event_bus=event_bus,
            detector=detector,
            pipeline=pipeline,
            rtsp_sim=rtsp_sim,
        )
        app.state.container = container

        # Restore persisted cameras and launch enabled workers
        if detector is not None and cfg.auto_start_workers:
            for cam in await camera_repo.list_all():
                if cam.enabled:
                    pipeline.sync_camera(cam, auto_start=True)

        try:
            yield
        finally:
            pipeline.stop_all()
            rtsp_sim.stop_all()
            await event_bus.stop()
            await db.close()

    app = FastAPI(
        title="AI Intrusion Detection",
        version="0.1.0",
        description="Real-time RTSP RoI intrusion detection system",
        lifespan=lifespan,
    )

    app.include_router(cameras_router)
    app.include_router(events_router)
    app.include_router(streams_router)
    app.include_router(videos_router)
    app.include_router(metrics_router)
    app.include_router(ws_router)

    static_dir = WEB_DIR / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", include_in_schema=False)
    async def index():
        index_file = WEB_DIR / "index.html"
        if not index_file.exists():
            return JSONResponse({"service": "AI Intrusion Detection", "docs": "/docs"})
        return FileResponse(index_file)

    return app


def run_cli() -> None:
    """CLI entrypoint to run the FastAPI surveillance server."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )
    settings = AppSettings()
    parser = argparse.ArgumentParser(description="Run AI Intrusion Detection Server")
    parser.add_argument("--host", default=settings.host)
    parser.add_argument("--port", type=int, default=settings.port)
    parser.add_argument("--device", default=settings.yolo_device)
    parser.add_argument("--model", default=settings.yolo_model)
    parser.add_argument("--video-dir", type=Path, default=settings.video_dir)
    args = parser.parse_args()

    settings.host = args.host
    settings.port = args.port
    settings.yolo_device = args.device
    settings.yolo_model = args.model
    settings.video_dir = args.video_dir

    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    run_cli()
