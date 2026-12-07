# AI Intrusion Detection System (B2 Zone Surveillance)

Hệ thống giám sát video AI thời gian thực phát hiện sự kiện xâm nhập khu vực cấm (**RoI — Region of Interest**) cho đối tượng **người** và **xe cộ** qua luồng **RTSP**, tích hợp **YOLO11 + ByteTrack**, máy trạng thái chống trùng lặp (`ENTER` / `DWELL` / `EXIT`), lưu trữ sự kiện + ảnh chụp bằng **SQLite (WAL)**, đẩy cảnh báo thời gian thực qua **WebSocket / SSE / Webhook**, và giao diện web tối giản.

> [!NOTE]
> Repository này đang trong quá trình phát triển và hoàn thiện theo từng module. Xem chi tiết kiến trúc, kế hoạch từng tính năng, và báo cáo kỹ thuật tại thư mục [`docs/`](docs/).

## Tài liệu thiết kế & Kế hoạch tính năng

- [00. Brainstorming & Kiến trúc tổng thể](docs/00-brainstorming-architecture.md)
- [01. Plan: Phát lặp video local thành RTSP & Low-latency Frame Grabber](docs/01-plan-rtsp-streaming.md)
- [02. Plan: Camera RTSP Registry API & Quản lý cấu hình](docs/02-plan-camera-registry-api.md)
- [03. Plan: RoI Geometry Engine (Polygon, Rectangle, Hysteresis)](docs/03-plan-roi-geometry.md)
- [04. Plan: AI Object Detection (YOLO11) & Per-Camera ByteTrack](docs/04-plan-ai-detection-tracking.md)
- [05. Plan: Intrusion FSM (Enter / Dwell / Exit & Anti-Duplicate)](docs/05-plan-intrusion-state-machine.md)
- [06. Plan: Event Persistence, Captures & Real-Time Streaming (WS/SSE/Webhook)](docs/06-plan-events-storage-realtime.md)
- [07. Plan: Minimalist Surveillance & RoI Editor Web UI](docs/07-plan-web-ui.md)

## Công nghệ cốt lõi

- **Runtime**: Python 3.12 (`uv`)
- **Streaming**: MediaMTX + FFmpeg (`-stream_loop -1 -c:v copy`) + OpenCV low-latency RTSP reader
- **AI / Tracking**: Ultralytics YOLO11 (`yolo11s.pt`, Apple MPS / CUDA / CPU) + ByteTrack (`lap`)
- **Geometry**: Shapely 2.x (Polygon/Rectangle RoI, IoA overlap, boundary buffer)
- **Backend & Real-Time**: FastAPI + Uvicorn + Pydantic v2 + WebSocket + SSE + async Webhook
- **Storage**: SQLite (`aiosqlite` + WAL mode) + async JPEG capture snapshots
- **Testing & Quality**: Pytest, Pytest-Asyncio, HTTPX, Ruff
