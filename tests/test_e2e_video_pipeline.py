"""End-to-end pipeline test running real YOLO11 + ByteTrack + FSM + SQLite + Captures on sample video."""

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from intrusion.config import AppSettings
from intrusion.main import create_app

VIDEO_DIR = Path("Video_BE/b2_zone")


@pytest.mark.skipif(not (VIDEO_DIR / "factory1.mp4").exists(), reason="Sample dataset not present")
def test_e2e_factory1_triggers_real_intrusion_events_and_captures(tmp_path: Path) -> None:
    settings = AppSettings(
        data_dir=tmp_path,
        db_path=tmp_path / "e2e.db",
        captures_dir=tmp_path / "captures",
        video_dir=VIDEO_DIR,
        yolo_model="models/yolo11s.pt",
        yolo_device="auto",
        allow_file_sources=True,
        auto_start_workers=True,
    )
    app = create_app(settings, load_detector=True)

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/cameras",
            json={
                "id": "e2e_factory1",
                "name": "Factory 1 E2E",
                "rtsp_url": str((VIDEO_DIR / "factory1.mp4").resolve()),
                "enabled": True,
                "confidence_threshold": 0.35,
                "target_fps": 24.0,
                "rois": [
                    {
                        "id": "zone_hazard",
                        "name": "Hazard Zone",
                        "shape": "rectangle",
                        "coord_mode": "normalized",
                        "points": [[0.18, 0.24], [0.37, 0.48]],
                        "allowed_classes": ["person"],
                        "anchor_strategy": "bottom_center",
                        "enter_debounce_frames": 2,
                        "dwell_seconds": 1.5,
                        "exit_grace_seconds": 0.8,
                    }
                ],
            },
        )
        assert res.status_code == 201

        # Wait up to 9s for worker to process video frames and trigger real ENTER + DWELL events
        events = []
        deadline = time.monotonic() + 9.0
        while time.monotonic() < deadline:
            ev_resp = client.get("/api/v1/events?camera_id=e2e_factory1")
            assert ev_resp.status_code == 200
            events = ev_resp.json()["items"]
            event_types = {e["event_type"] for e in events}
            if "ENTER" in event_types and "DWELL" in event_types:
                break
            time.sleep(0.35)

        event_types = {e["event_type"] for e in events}
        assert "ENTER" in event_types, f"Expected ENTER event, got {events}"
        assert "DWELL" in event_types, f"Expected DWELL event, got {events}"

        for ev in events:
            assert ev["camera_id"] == "e2e_factory1"
            assert ev["object_class"] == "person"
            assert ev["roi_id"] == "zone_hazard"
            assert ev["confidence"] >= 0.35
            assert ev["frame_number"] >= 1
            assert ev["capture_url"] is not None
            img_resp = client.get(ev["capture_url"])
            assert img_resp.status_code == 200
            assert len(img_resp.content) > 5000

        # Snapshot endpoint returns both annotated and clean raw frame
        snap = client.get("/api/v1/streams/e2e_factory1/snapshot")
        assert snap.status_code == 200
        assert snap.headers["content-type"] == "image/jpeg"

        raw_snap = client.get("/api/v1/streams/e2e_factory1/snapshot?raw=true")
        assert raw_snap.status_code == 200
        assert raw_snap.headers["content-type"] == "image/jpeg"

        metrics = client.get("/api/v1/metrics").json()
        assert metrics["active_cameras"] == 1
        assert metrics["total_inference_fps"] > 0
