"""Application dependency container and telemetry collectors."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Annotated

import psutil
import torch
from fastapi import Depends, Request, WebSocket

from intrusion.ai import SharedYoloDetector
from intrusion.config import AppSettings
from intrusion.domain import CameraConfig, CameraStatus, CameraView, SystemMetrics
from intrusion.engine.pipeline import PipelineManager
from intrusion.events import EventBus
from intrusion.storage import CameraRepository, CaptureStorage, DatabaseManager, EventRepository
from intrusion.streaming import RtspSimulatorService


@dataclass
class AppContainer:
    """Shared service container bound to FastAPI app.state."""

    settings: AppSettings
    db: DatabaseManager
    camera_repo: CameraRepository
    event_repo: EventRepository
    captures: CaptureStorage
    event_bus: EventBus
    detector: SharedYoloDetector | None
    pipeline: PipelineManager
    rtsp_sim: RtspSimulatorService
    _process: psutil.Process

    @classmethod
    def create(
        cls,
        *,
        settings: AppSettings,
        db: DatabaseManager,
        camera_repo: CameraRepository,
        event_repo: EventRepository,
        captures: CaptureStorage,
        event_bus: EventBus,
        detector: SharedYoloDetector | None,
        pipeline: PipelineManager,
        rtsp_sim: RtspSimulatorService,
    ) -> AppContainer:
        proc = psutil.Process(os.getpid())
        proc.cpu_percent(interval=None)
        psutil.cpu_percent(interval=None)
        return cls(
            settings=settings,
            db=db,
            camera_repo=camera_repo,
            event_repo=event_repo,
            captures=captures,
            event_bus=event_bus,
            detector=detector,
            pipeline=pipeline,
            rtsp_sim=rtsp_sim,
            _process=proc,
        )

    async def build_camera_view(
        self,
        cam: CameraConfig,
        counts_by_cam: dict[str, int] | None = None,
    ) -> CameraView:
        """Merge persisted CameraConfig with live runtime state and event counts."""
        if counts_by_cam is None:
            counts_by_cam = await self.event_repo.count_by_camera()
        runtime = self.pipeline.get_runtime_state(cam.id)
        return CameraView(
            **cam.model_dump(),
            runtime=runtime,
            total_events=counts_by_cam.get(cam.id, 0),
        )

    async def collect_system_metrics(self) -> SystemMetrics:
        """Collect host CPU/RAM, accelerator memory, and per-camera FPS telemetry."""
        states = self.pipeline.all_runtime_states()
        active_states = [s for s in states if s.status == CameraStatus.ONLINE]
        total_fps = sum(s.inference_fps for s in active_states)
        avg_latency = (
            sum(s.latency_ms for s in active_states) / len(active_states)
            if active_states
            else 0.0
        )

        gpu_mb: float | None = None
        device = self.detector.device if self.detector else "none"
        if device == "mps" and hasattr(torch, "mps") and hasattr(torch.mps, "current_allocated_memory"):
            gpu_mb = round(torch.mps.current_allocated_memory() / (1024 * 1024), 2)
        elif device == "cuda" and torch.cuda.is_available():
            gpu_mb = round(torch.cuda.memory_allocated() / (1024 * 1024), 2)

        rss_mb = self._process.memory_info().rss / (1024 * 1024)
        sys_mem = psutil.virtual_memory().percent
        cpu_pct = psutil.cpu_percent(interval=None)
        total_events = await self.event_repo.total_count()

        return SystemMetrics(
            device=device,
            model_name=self.settings.yolo_model if self.detector else "disabled",
            cpu_percent=round(cpu_pct, 1),
            memory_rss_mb=round(rss_mb, 1),
            system_memory_percent=round(sys_mem, 1),
            gpu_memory_mb=gpu_mb,
            active_cameras=len(active_states),
            total_inference_fps=round(total_fps, 2),
            avg_latency_ms=round(avg_latency, 2),
            total_events=total_events,
            cameras=states,
        )


def get_container(request: Request) -> AppContainer:
    """FastAPI dependency returning the AppContainer."""
    return request.app.state.container


def get_ws_container(websocket: WebSocket) -> AppContainer:
    """WebSocket helper returning the AppContainer."""
    return websocket.app.state.container


ContainerDep = Annotated[AppContainer, Depends(get_container)]
