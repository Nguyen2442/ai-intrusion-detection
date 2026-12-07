"""API integration tests for camera registry, RoI updates, config import/export, and event queries."""

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from intrusion.config import AppSettings
from intrusion.domain import EventType, IntrusionEvent, ObjectCategory
from intrusion.main import create_app


@pytest.fixture
def client(tmp_path: Path):
    settings = AppSettings(
        data_dir=tmp_path,
        db_path=tmp_path / "api_test.db",
        captures_dir=tmp_path / "captures",
        models_dir=tmp_path / "models",
        allow_file_sources=False,
        auto_start_workers=False,
    )
    app = create_app(settings, load_detector=False)
    with TestClient(app) as c:
        yield c


def test_health_and_metrics_endpoints(client: TestClient) -> None:
    ui = client.get("/")
    assert ui.status_code == 200
    assert "AI Intrusion Detection" in ui.text

    js = client.get("/static/app.js")
    assert js.status_code == 200

    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    m = client.get("/api/v1/metrics")
    assert m.status_code == 200
    body = m.json()
    assert body["active_cameras"] == 0
    assert body["cpu_percent"] >= 0.0
    assert body["memory_rss_mb"] > 0.0


def test_camera_crud_roi_update_and_validation(client: TestClient) -> None:
    # Reject invalid non-RTSP URL when allow_file_sources=False
    bad = client.post(
        "/api/v1/cameras",
        json={
            "id": "cam_bad",
            "name": "Bad Cam",
            "rtsp_url": "http://example.com/video.mp4",
        },
    )
    assert bad.status_code == 422

    # Register valid RTSP camera
    payload = {
        "id": "cam_gate_1",
        "name": "Main Gate",
        "rtsp_url": "rtsp://127.0.0.1:8554/factory1",
        "rois": [
            {
                "id": "zone_1",
                "name": "Gate Zone",
                "shape": "rectangle",
                "coord_mode": "normalized",
                "points": [[0.1, 0.2], [0.5, 0.8]],
                "allowed_classes": ["person"],
            }
        ],
    }
    res = client.post("/api/v1/cameras", json=payload)
    assert res.status_code == 201
    cam = res.json()
    assert cam["id"] == "cam_gate_1"
    assert len(cam["rois"]) == 1
    assert len(cam["rois"][0]["points"]) == 4  # 2-point rect normalized to 4 vertices

    # Duplicate camera returns 409
    dup = client.post("/api/v1/cameras", json=payload)
    assert dup.status_code == 409

    # Duplicate roi.id within the same camera returns 422
    dup_roi = client.put(
        "/api/v1/cameras/cam_gate_1/rois",
        json={
            "rois": [
                {
                    "id": "same_id",
                    "name": "Zone A",
                    "shape": "rectangle",
                    "points": [[0.1, 0.1], [0.3, 0.3]],
                },
                {
                    "id": "same_id",
                    "name": "Zone B",
                    "shape": "rectangle",
                    "points": [[0.5, 0.5], [0.8, 0.8]],
                },
            ]
        },
    )
    assert dup_roi.status_code == 422

    # Replace RoIs via dedicated endpoint
    put_roi = client.put(
        "/api/v1/cameras/cam_gate_1/rois",
        json={
            "rois": [
                {
                    "id": "poly_1",
                    "name": "Polygon Zone",
                    "shape": "polygon",
                    "coord_mode": "normalized",
                    "points": [[0.2, 0.2], [0.7, 0.2], [0.8, 0.8], [0.1, 0.8]],
                    "allowed_classes": ["person", "car"],
                    "dwell_seconds": 5.0,
                }
            ]
        },
    )
    assert put_roi.status_code == 200
    assert put_roi.json()["rois"][0]["id"] == "poly_1"

    # Patch camera metadata
    patch = client.patch("/api/v1/cameras/cam_gate_1", json={"name": "Gate Updated", "enabled": False})
    assert patch.status_code == 200
    assert patch.json()["name"] == "Gate Updated"
    assert patch.json()["enabled"] is False

    # Export and re-import JSON config
    exported = client.get("/api/v1/config/export")
    assert exported.status_code == 200
    assert len(exported.json()["cameras"]) == 1

    # Import YAML with pixel-coordinate RoI
    yaml_cfg = """
cameras:
  - id: cam_yaml_1
    name: YAML Pixel Camera
    rtsp_url: rtsp://127.0.0.1:8554/cctv3
    confidence_threshold: 0.42
    rois:
      - id: px_zone
        name: Pixel Rectangle
        shape: rectangle
        coord_mode: pixel
        points: [[100, 120], [500, 480]]
        allowed_classes: [person]
"""
    imp = client.post(
        "/api/v1/config/import",
        content=yaml_cfg,
        headers={"Content-Type": "text/plain"},
    )
    assert imp.status_code == 200
    imported_cams = imp.json()
    assert imported_cams[0]["id"] == "cam_yaml_1"
    assert imported_cams[0]["rois"][0]["coord_mode"] == "pixel"
    assert len(imported_cams[0]["rois"][0]["points"]) == 4

    # Delete cameras
    assert client.delete("/api/v1/cameras/cam_yaml_1").status_code == 204
    deleted = client.delete("/api/v1/cameras/cam_gate_1")
    assert deleted.status_code == 204
    assert client.get("/api/v1/cameras/cam_gate_1").status_code == 404


def test_events_query_stats_and_capture_serving(client: TestClient) -> None:
    container = client.app.state.container  # type: ignore[attr-defined]
    frame = np.zeros((100, 120, 3), dtype=np.uint8)
    frame[:, :] = (40, 120, 200)

    ev = IntrusionEvent(
        id="evt_api_1",
        camera_id="cam_road2",
        camera_name="Road 2",
        event_type=EventType.ENTER,
        object_class="car",
        object_category=ObjectCategory.VEHICLE,
        roi_id="zone_lane",
        roi_name="Left Lane",
        track_id=12,
        confidence=0.91,
        frame_number=55,
        bbox=(10.0, 20.0, 80.0, 90.0),
    )

    # Publish via portal from TestClient loop
    client.portal.call(container.event_bus.publish, ev, frame)  # type: ignore[attr-defined]
    client.portal.call(container.event_bus._queue.join)  # type: ignore[attr-defined]

    q = client.get("/api/v1/events?camera_id=cam_road2&event_type=ENTER&object_class=car")
    assert q.status_code == 200
    data = q.json()
    assert data["total"] == 1
    item = data["items"][0]
    assert item["id"] == "evt_api_1"
    assert item["capture_url"] is not None

    img = client.get(item["capture_url"])
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/jpeg"
    assert len(img.content) > 100

    # Traversal attempt fails with 404
    assert client.get("/api/v1/captures/../../etc/passwd").status_code == 404

    stats = client.get("/api/v1/events/stats/summary")
    assert stats.status_code == 200
    assert stats.json()["total"] == 1
    assert stats.json()["by_class"]["car"] == 1
