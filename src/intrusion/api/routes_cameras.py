"""Camera RTSP registration, RoI updates, stream probing, and config import/export endpoints."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

import yaml
from fastapi import APIRouter, Body, HTTPException, status
from pydantic import BaseModel, field_validator

from intrusion.api.deps import ContainerDep
from intrusion.config import load_yaml_config
from intrusion.domain import (
    CameraCreate,
    CameraUpdate,
    CameraView,
    ConfigExportPayload,
    ProbeResult,
    RoiConfig,
    validate_stream_source,
)
from intrusion.streaming import probe_stream

router = APIRouter(prefix="/api/v1", tags=["cameras"])


class ProbeRequest(BaseModel):
    """Payload for probing an RTSP URL prior to registration."""

    rtsp_url: str
    timeout_sec: float = 4.0


class RoiListPayload(BaseModel):
    """Wrapper payload for replacing all RoIs on a camera."""

    rois: list[RoiConfig]

    @field_validator("rois")
    @classmethod
    def _validate_unique_roi_ids(cls, rois: list[RoiConfig]) -> list[RoiConfig]:
        seen: set[str] = set()
        for roi in rois:
            if roi.id in seen:
                raise ValueError(f"Duplicate roi.id '{roi.id}' within the same camera")
            seen.add(roi.id)
        return rois


@router.get("/cameras", response_model=list[CameraView])
async def list_cameras(container: ContainerDep) -> list[CameraView]:
    """List all registered cameras along with live status and event counts."""
    cameras = await container.camera_repo.list_all()
    counts = await container.event_repo.count_by_camera()
    return [await container.build_camera_view(cam, counts) for cam in cameras]


@router.post("/cameras", response_model=CameraView, status_code=status.HTTP_201_CREATED)
async def create_camera(
    payload: CameraCreate,
    container: ContainerDep,
) -> CameraView:
    """Register a new RTSP camera and start its worker if enabled."""
    try:
        validated_url = validate_stream_source(
            payload.rtsp_url,
            allow_file_sources=container.settings.allow_file_sources,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    clean_payload = payload.model_copy(update={"rtsp_url": validated_url})
    try:
        created = await container.camera_repo.create(clean_payload)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    container.pipeline.sync_camera(created, auto_start=container.settings.auto_start_workers)
    return await container.build_camera_view(created)


@router.post("/cameras/probe-url", response_model=ProbeResult)
async def probe_arbitrary_url(
    payload: ProbeRequest,
    container: ContainerDep,
) -> ProbeResult:
    """Probe a candidate RTSP stream URL before registering it."""
    try:
        validated_url = validate_stream_source(
            payload.rtsp_url,
            allow_file_sources=container.settings.allow_file_sources,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await asyncio.to_thread(probe_stream, validated_url, payload.timeout_sec)


@router.post("/cameras/presets/demo", response_model=list[CameraView])
async def load_demo_preset(
    container: ContainerDep,
    start_simulator: bool = True,
) -> list[CameraView]:
    """Start local RTSP streams (if videos exist) and upsert matching preset cameras + RoIs."""
    cfg_path = container.settings.cameras_config
    if not cfg_path.exists():
        raise HTTPException(status_code=404, detail=f"Preset config {cfg_path} not found")

    discovered = container.rtsp_sim.discover_videos()
    if not discovered:
        raise HTTPException(
            status_code=404,
            detail=(
                "No video files found in local directories. "
                "Upload a video via the UI ('Upload Video') or POST /api/v1/videos/upload, "
                "or pass --video-dir /path/to/videos."
            ),
        )

    if start_simulator:
        await asyncio.to_thread(container.rtsp_sim.start_all)

    available_stems = {p.stem for p in discovered}
    raw = load_yaml_config(cfg_path)
    items = [CameraCreate.model_validate(c) for c in raw.get("cameras", [])]
    matched_items = [
        item for item in items if item.rtsp_url.rsplit("/", 1)[-1] in available_stems
    ]
    if not matched_items:
        # Fallback: auto-register discovered uploaded/local videos cleanly
        matched_items = [
            CameraCreate(
                id=f"cam_{p.stem}"[:64],
                name=p.stem.replace("_", " ").title(),
                rtsp_url=f"rtsp://{container.settings.rtsp_host}:{container.settings.rtsp_port}/{p.stem}",
                enabled=True,
                target_fps=8.0,
            )
            for p in discovered
        ]

    views: list[CameraView] = []
    for item in matched_items:
        cam = await container.camera_repo.upsert(item)
        container.pipeline.sync_camera(cam, auto_start=container.settings.auto_start_workers)
        views.append(await container.build_camera_view(cam))
    return views


@router.get("/cameras/{camera_id}", response_model=CameraView)
async def get_camera(
    camera_id: str,
    container: ContainerDep,
) -> CameraView:
    """Retrieve a single camera configuration and live telemetry."""
    cam = await container.camera_repo.get(camera_id)
    if cam is None:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")
    return await container.build_camera_view(cam)


@router.patch("/cameras/{camera_id}", response_model=CameraView)
async def update_camera(
    camera_id: str,
    patch: CameraUpdate,
    container: ContainerDep,
) -> CameraView:
    """Partially update camera metadata, RTSP URL, enabled flag, or RoIs."""
    if patch.rtsp_url is not None:
        try:
            validated_url = validate_stream_source(
                patch.rtsp_url,
                allow_file_sources=container.settings.allow_file_sources,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        patch = patch.model_copy(update={"rtsp_url": validated_url})

    updated = await container.camera_repo.update(camera_id, patch)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")

    container.pipeline.sync_camera(updated, auto_start=container.settings.auto_start_workers)
    return await container.build_camera_view(updated)


@router.put("/cameras/{camera_id}/rois", response_model=CameraView)
async def replace_camera_rois(
    camera_id: str,
    payload: RoiListPayload,
    container: ContainerDep,
) -> CameraView:
    """Replace RoIs for a camera and hot-reload the live worker without stream restart."""
    updated = await container.camera_repo.update(
        camera_id, CameraUpdate(rois=payload.rois)
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")
    container.pipeline.update_rois(camera_id, updated.rois)
    return await container.build_camera_view(updated)


@router.delete("/cameras/{camera_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_camera(
    camera_id: str,
    container: ContainerDep,
) -> None:
    """Stop worker and unregister a camera."""
    container.pipeline.remove_camera(camera_id)
    deleted = await container.camera_repo.delete(camera_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")


@router.post("/cameras/{camera_id}/probe", response_model=ProbeResult)
async def probe_registered_camera(
    camera_id: str,
    container: ContainerDep,
) -> ProbeResult:
    """Probe the RTSP stream connectivity and native resolution of a registered camera."""
    cam = await container.camera_repo.get(camera_id)
    if cam is None:
        raise HTTPException(status_code=404, detail=f"Camera '{camera_id}' not found")
    return await asyncio.to_thread(probe_stream, cam.rtsp_url, 4.0)


@router.get("/config/export", response_model=ConfigExportPayload)
async def export_config(container: ContainerDep) -> ConfigExportPayload:
    """Export all registered cameras and RoIs as declarative JSON."""
    cameras = await container.camera_repo.list_all()
    payload = [
        CameraCreate(
            id=c.id,
            name=c.name,
            rtsp_url=c.rtsp_url,
            enabled=c.enabled,
            confidence_threshold=c.confidence_threshold,
            target_fps=c.target_fps,
            rois=c.rois,
        )
        for c in cameras
    ]
    return ConfigExportPayload(cameras=payload)


@router.post("/config/import", response_model=list[CameraView])
async def import_config(
    container: ContainerDep,
    body: Annotated[dict[str, Any] | str, Body()],
) -> list[CameraView]:
    """Import cameras and RoIs from a JSON dictionary or raw YAML string."""
    if isinstance(body, str):
        parsed = yaml.safe_load(body)
        if not isinstance(parsed, dict):
            raise HTTPException(status_code=422, detail="YAML payload must be an object mapping")
    else:
        parsed = body

    cameras_raw = parsed.get("cameras")
    if not isinstance(cameras_raw, list):
        raise HTTPException(status_code=422, detail="Payload must contain a 'cameras' list")

    views: list[CameraView] = []
    for item_raw in cameras_raw:
        item = CameraCreate.model_validate(item_raw)
        validated_url = validate_stream_source(
            item.rtsp_url,
            allow_file_sources=container.settings.allow_file_sources,
        )
        cam = await container.camera_repo.upsert(item.model_copy(update={"rtsp_url": validated_url}))
        container.pipeline.sync_camera(cam, auto_start=container.settings.auto_start_workers)
        views.append(await container.build_camera_view(cam))
    return views
