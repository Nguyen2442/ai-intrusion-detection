"""MJPEG annotated live streaming, single snapshot, and local RTSP simulator control routes."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import StreamingResponse

from intrusion.api.deps import ContainerDep

router = APIRouter(prefix="/api/v1", tags=["streams"])


@router.get("/streams/{camera_id}/mjpeg")
async def mjpeg_stream(
    camera_id: str,
    container: ContainerDep,
) -> StreamingResponse:
    """Stream annotated JPEG frames over multipart/x-mixed-replace MJPEG."""
    worker = container.pipeline.get_worker(camera_id)
    if worker is None:
        raise HTTPException(status_code=404, detail=f"No active worker for camera '{camera_id}'")

    async def frame_generator():
        last_seq = 0
        min_period = 1.0 / max(1.0, container.settings.mjpeg_fps)
        while True:
            jpeg_bytes, new_seq = await asyncio.to_thread(
                worker.get_latest_jpeg, last_seq=last_seq, timeout=0.35
            )
            if jpeg_bytes and new_seq != last_seq:
                last_seq = new_seq
                header = (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(jpeg_bytes)}\r\n\r\n".encode("ascii")
                )
                yield header + jpeg_bytes + b"\r\n"
                await asyncio.sleep(min_period)
            else:
                await asyncio.sleep(0.05)

    return StreamingResponse(
        frame_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/streams/{camera_id}/snapshot")
async def snapshot_frame(
    camera_id: str,
    container: ContainerDep,
    raw: bool = False,
) -> Response:
    """Return latest single JPEG frame (raw=true omits overlays for clean RoI drawing)."""
    worker = container.pipeline.get_worker(camera_id)
    if worker is None:
        raise HTTPException(status_code=404, detail=f"No active worker for camera '{camera_id}'")

    if raw:
        data = await asyncio.to_thread(worker.get_raw_snapshot_jpeg)
    else:
        data, _ = await asyncio.to_thread(worker.get_latest_jpeg, last_seq=0, timeout=1.0)

    if not data:
        raise HTTPException(status_code=503, detail=f"Camera '{camera_id}' has no frame available yet")

    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/simulator/status")
async def simulator_status(container: ContainerDep) -> dict:
    """Return status of local Video-to-RTSP simulator streams."""
    return {
        "running": container.rtsp_sim.is_running,
        "available_videos": [p.name for p in container.rtsp_sim.discover_videos()],
        "streams": container.rtsp_sim.status(),
    }


@router.post("/simulator/start")
async def simulator_start(container: ContainerDep) -> dict:
    """Start local MediaMTX + FFmpeg loop streams for discovered sample videos."""
    try:
        streams = await asyncio.to_thread(container.rtsp_sim.start_all)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"running": True, "streams": streams}


@router.post("/simulator/stop")
async def simulator_stop(container: ContainerDep) -> dict:
    """Stop local RTSP simulator streams."""
    await asyncio.to_thread(container.rtsp_sim.stop_all)
    return {"running": False, "streams": []}
