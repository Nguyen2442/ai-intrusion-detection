"""Integration tests for RTSP simulator, low-latency grabber, YOLO11 detector, and ByteTrack."""

import time
from pathlib import Path

import cv2
import pytest

from intrusion.ai import ByteTrackTracker, SharedYoloDetector
from intrusion.domain import Detection, ObjectCategory
from intrusion.streaming import RtspFrameGrabber, RtspSimulatorService, probe_stream

VIDEO_DIR = Path("Video_BE/b2_zone")
MEDIAMTX_CFG = Path("configs/mediamtx.yml")


def test_bytetrack_isolation_and_empty_frame_handling() -> None:
    t1 = ByteTrackTracker(track_high_thresh=0.35, new_track_thresh=0.35)
    t2 = ByteTrackTracker(track_high_thresh=0.35, new_track_thresh=0.35)

    det_a = Detection(
        bbox_xyxy=(100.0, 100.0, 180.0, 260.0),
        confidence=0.88,
        class_id=0,
        class_name="person",
        category=ObjectCategory.PERSON,
    )
    det_b = Detection(
        bbox_xyxy=(300.0, 120.0, 460.0, 300.0),
        confidence=0.91,
        class_id=2,
        class_name="car",
        category=ObjectCategory.VEHICLE,
    )

    out1 = t1.update([det_a])
    out2 = t2.update([det_b])
    assert len(out1) == 1 and out1[0].track_id == 1 and out1[0].class_name == "person"
    assert len(out2) == 1 and out2[0].track_id == 1 and out2[0].class_name == "car"

    # Empty detection step must advance tracker cleanly without raising
    assert t1.update([]) == []
    # Re-appearing slightly shifted keeps track_id=1
    det_a_next = Detection(
        bbox_xyxy=(104.0, 102.0, 184.0, 262.0),
        confidence=0.87,
        class_id=0,
        class_name="person",
        category=ObjectCategory.PERSON,
    )
    out1_next = t1.update([det_a_next])
    assert len(out1_next) == 1 and out1_next[0].track_id == 1


@pytest.mark.skipif(not (VIDEO_DIR / "factory3.mp4").exists(), reason="Sample dataset not present")
def test_shared_yolo_detector_on_sample_videos() -> None:
    detector = SharedYoloDetector(model_path="models/yolo11s.pt", device="auto")

    cap = cv2.VideoCapture(str(VIDEO_DIR / "factory3.mp4"))
    cap.set(cv2.CAP_PROP_POS_FRAMES, 180)
    ok, frame = cap.read()
    cap.release()
    assert ok and frame is not None

    dets = detector.detect(frame, conf_threshold=0.35)
    # factory3 middle frame contains 2 workers (standing + fallen)
    persons = [d for d in dets if d.class_name == "person"]
    assert len(persons) >= 2


@pytest.mark.skipif(not (VIDEO_DIR / "factory1.mp4").exists(), reason="Sample dataset not present")
def test_rtsp_simulator_and_frame_grabber_live_loop() -> None:
    sim = RtspSimulatorService(
        video_dir=VIDEO_DIR,
        mediamtx_config=MEDIAMTX_CFG,
        rtsp_port=18554,  # Dedicated test port to avoid clashing with user services
    )
    grabber = None
    try:
        streams = sim.start_all(only_names=["factory1"])
        assert len(streams) == 1
        rtsp_url = streams[0]["rtsp_url"]

        # Wait briefly for stream SDP readiness then probe
        probe = None
        for _ in range(8):
            probe = probe_stream(rtsp_url, timeout_sec=2.0)
            if probe.reachable:
                break
            time.sleep(0.3)

        assert probe is not None and probe.reachable is True
        assert probe.width == 1920 and probe.height == 1080

        grabber = RtspFrameGrabber("test_factory1", rtsp_url, max_retrieve_fps=12.0)
        grabber.start()
        f1 = grabber.get_latest(last_seq=0, timeout=6.0)
        assert f1 is not None and f1.width == 1920 and f1.height == 1080
        f2 = grabber.get_latest(last_seq=f1.frame_number, timeout=3.0)
        assert f2 is not None and f2.frame_number > f1.frame_number
    finally:
        if grabber is not None:
            grabber.stop()
        sim.stop_all()


def test_stamp_event_snapshot_highlights_exit() -> None:
    import numpy as np

    from intrusion.engine.annotator import stamp_event_snapshot

    blank = np.zeros((360, 640, 3), dtype=np.uint8)
    stamped = stamp_event_snapshot(
        blank,
        event_type="EXIT",
        object_class="person",
        track_id=7,
        bbox_xyxy=(100.0, 120.0, 180.0, 280.0),
        dwell_seconds=4.2,
    )
    assert stamped.shape == blank.shape
    assert int(stamped.sum()) > 0
