"""Tests for client video upload, validation, single-stream RTSP publish, and empty-repo onboarding."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import httpx
import numpy as np
from fastapi.testclient import TestClient

from intrusion.api.routes_videos import _reserve_upload_path
from intrusion.config import AppSettings
from intrusion.main import create_app


def _make_sample_mp4(path: Path, *, frames: int = 30, w: int = 320, h: int = 240) -> None:
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, 15.0, (w, h))
    try:
        for i in range(frames):
            img = np.zeros((h, w, 3), dtype=np.uint8)
            cv2.rectangle(img, (20 + i * 3, 40), (80 + i * 3, 180), (0, 220, 120), -1)
            writer.write(img)
    finally:
        writer.release()


def test_empty_video_dirs_presets_returns_helpful_404(tmp_path: Path) -> None:
    settings = AppSettings(
        data_dir=tmp_path,
        db_path=tmp_path / "empty.db",
        captures_dir=tmp_path / "captures",
        uploads_dir=tmp_path / "videos",
        video_dir=tmp_path / "nonexistent_demo_dir",
        auto_start_workers=False,
    )
    app = create_app(settings, load_detector=False)
    with TestClient(app) as client:
        vids = client.get("/api/v1/videos")
        assert vids.status_code == 200
        assert vids.json()["items"] == []

        demo = client.post("/api/v1/cameras/presets/demo")
        assert demo.status_code == 404
        assert "Upload a video" in demo.json()["detail"]
        assert client.get("/api/v1/cameras").json() == []


def test_video_upload_validation_rtsp_publish_and_cleanup(tmp_path: Path) -> None:
    src_mp4 = tmp_path / "gate_clip.mp4"
    _make_sample_mp4(src_mp4)

    settings = AppSettings(
        data_dir=tmp_path / "app_data",
        db_path=tmp_path / "app_data/test.db",
        captures_dir=tmp_path / "app_data/captures",
        uploads_dir=tmp_path / "app_data/videos",
        video_dir=tmp_path / "no_prebundled_videos",
        rtsp_port=18555,
        auto_start_workers=False,
    )
    app = create_app(settings, load_detector=False)
    with TestClient(app) as client:
        # 1. Reject unsupported extension
        bad_ext = client.post(
            "/api/v1/videos/upload",
            files={"file": ("notes.txt", b"not a video", "text/plain")},
        )
        assert bad_ext.status_code == 422

        # 2. Reject corrupt fake mp4 and ensure file is cleaned up
        bad_mp4 = client.post(
            "/api/v1/videos/upload",
            files={"file": ("corrupt.mp4", b"not-valid-mp4-bytes", "video/mp4")},
        )
        assert bad_mp4.status_code == 422
        assert list(settings.uploads_dir.glob("*")) == []

        # 3. Upload valid mp4 -> auto start RTSP stream & auto register camera
        with src_mp4.open("rb") as fh:
            up = client.post(
                "/api/v1/videos/upload",
                files={"file": ("Gate Camera (1).mp4", fh, "video/mp4")},
                data={
                    "auto_stream": "true",
                    "auto_register_camera": "true",
                    "camera_name": "Uploaded Gate",
                    "target_fps": "15",
                },
            )
        assert up.status_code == 201, up.text
        body = up.json()
        assert body["video"]["stream_name"] == "Gate_Camera_1"
        assert body["video"]["width"] == 320
        assert body["video"]["height"] == 240
        assert body["video"]["running"] is True
        assert body["video"]["rtsp_url"] == "rtsp://127.0.0.1:18555/Gate_Camera_1"
        assert body["camera"]["id"] == "cam_Gate_Camera_1"
        assert body["camera"]["name"] == "Uploaded Gate"

        # 4. List videos shows uploaded item streaming
        listed = client.get("/api/v1/videos").json()["items"]
        assert len(listed) == 1
        assert listed[0]["source"] == "uploaded"
        assert listed[0]["running"] is True

        # 5. Stop stream and delete uploaded video cleanly
        stop = client.post("/api/v1/videos/Gate_Camera_1/stop")
        assert stop.status_code == 200 and stop.json()["stopped"] is True

        delete = client.delete("/api/v1/videos/Gate_Camera_1")
        assert delete.status_code == 204
        assert client.get("/api/v1/videos").json()["items"] == []

        # 6. Upload two additional videos back-to-back -> both appear as distinct cameras
        src_b = tmp_path / "aisle_b.mp4"
        src_c = tmp_path / "yard_c.mp4"
        _make_sample_mp4(src_b, frames=15)
        _make_sample_mp4(src_c, frames=15)
        for clip in (src_b, src_c):
            with clip.open("rb") as fh:
                r = client.post(
                    "/api/v1/videos/upload",
                    files={"file": (clip.name, fh, "video/mp4")},
                    data={"auto_stream": "true", "auto_register_camera": "true"},
                )
                assert r.status_code == 201, r.text

        cams = client.get("/api/v1/cameras").json()
        cam_ids = {c["id"] for c in cams}
        assert {"cam_Gate_Camera_1", "cam_aisle_b", "cam_yard_c"}.issubset(cam_ids)

        # Clean up extra uploaded videos
        for name in ("aisle_b", "yard_c"):
            assert client.delete(f"/api/v1/videos/{name}").status_code == 204

        # 7. Verify upload modal tooltips, step=0.01, and background upload tray/hooks
        html = client.get("/").text
        assert "upload-conf" in html and "data-tip=" in html
        assert 'id="upload-conf" step="0.01"' in html
        assert "Minimum YOLO score" in html
        assert "btn-upload-jobs" in html
        assert "upload-tray" in html
        assert "closing this window never cancels active transfers" in html


def test_reserve_upload_path_thread_safe(tmp_path: Path) -> None:
    def reserve_one(_: int) -> str:
        return _reserve_upload_path(tmp_path, "clip", ".mp4").name

    with ThreadPoolExecutor(max_workers=8) as pool:
        names = list(pool.map(reserve_one, range(12)))

    assert len(set(names)) == 12
    assert "clip.mp4" in names


async def test_concurrent_same_name_uploads_create_distinct_cameras(tmp_path: Path) -> None:
    clip = tmp_path / "dup.mp4"
    _make_sample_mp4(clip, frames=15)
    raw = clip.read_bytes()

    settings = AppSettings(
        data_dir=tmp_path / "app_data",
        db_path=tmp_path / "app_data/concurrent.db",
        captures_dir=tmp_path / "app_data/captures",
        uploads_dir=tmp_path / "app_data/videos",
        video_dir=tmp_path / "no_prebundled",
        rtsp_port=18556,
        auto_start_workers=False,
    )
    app = create_app(settings, load_detector=False)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            results = await asyncio.gather(
                *(
                    ac.post(
                        "/api/v1/videos/upload",
                        files={"file": ("dup.mp4", raw, "video/mp4")},
                        data={"auto_stream": "true", "auto_register_camera": "true"},
                    )
                    for _ in range(3)
                )
            )
            assert all(r.status_code == 201 for r in results), [r.text for r in results]
            stream_names = {r.json()["video"]["stream_name"] for r in results}
            cam_ids = {r.json()["camera"]["id"] for r in results}
            assert stream_names == {"dup", "dup_1", "dup_2"}
            assert cam_ids == {"cam_dup", "cam_dup_1", "cam_dup_2"}

            for name in stream_names:
                await ac.delete(f"/api/v1/videos/{name}")
