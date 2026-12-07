"""Standalone CLI to stream local MP4 surveillance videos over local RTSP via MediaMTX + FFmpeg."""

from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path

from intrusion.config import AppSettings
from intrusion.streaming import RtspSimulatorService


def main() -> None:
    settings = AppSettings()
    parser = argparse.ArgumentParser(description="Loop local MP4 videos as local RTSP streams")
    parser.add_argument("--video-dir", type=Path, default=settings.video_dir)
    parser.add_argument("--config", type=Path, default=settings.mediamtx_config)
    parser.add_argument("--port", type=int, default=settings.rtsp_port)
    parser.add_argument("--only", nargs="*", default=None, help="Specific stream stems to publish")
    args = parser.parse_args()

    service = RtspSimulatorService(
        video_dir=args.video_dir,
        mediamtx_config=args.config,
        rtsp_host=settings.rtsp_host,
        rtsp_port=args.port,
    )
    streams = service.start_all(only_names=args.only)
    print(f"Published {len(streams)} RTSP loop streams:")
    for item in streams:
        print(f"  - {item['source_file']:15s} -> {item['rtsp_url']} (codec={item['codec']})")
    print("Press Ctrl+C to stop.")

    stop = False

    def _handle_sig(_sig, _frame) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        while not stop:
            time.sleep(0.5)
    finally:
        service.stop_all()
        print("\nStopped RTSP simulator.")
        sys.exit(0)


if __name__ == "__main__":
    main()
