"""Health and runtime system benchmark metrics endpoints."""

from __future__ import annotations

from fastapi import APIRouter

from intrusion.api.deps import ContainerDep
from intrusion.domain import SystemMetrics

router = APIRouter(prefix="/api/v1", tags=["metrics"])


@router.get("/health")
async def health_check(container: ContainerDep) -> dict:
    """Return service health and AI detector readiness."""
    return {
        "status": "ok",
        "device": container.detector.device if container.detector else "disabled",
        "model": container.settings.yolo_model if container.detector else "disabled",
        "active_workers": len(container.pipeline.all_runtime_states()),
    }


@router.get("/metrics", response_model=SystemMetrics)
async def system_metrics(container: ContainerDep) -> SystemMetrics:
    """Return live host CPU/RAM, accelerator memory, and per-camera FPS/latency metrics."""
    return await container.collect_system_metrics()
