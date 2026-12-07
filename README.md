# AI Intrusion Detection System

Hệ thống giám sát video AI thời gian thực phát hiện sự kiện xâm nhập khu vực cấm (**RoI — Region of Interest**) cho đối tượng **người** và **xe cộ** qua luồng **RTSP**. Hỗ trợ **YOLO11 + ByteTrack**, máy trạng thái chống trùng lặp (`ENTER` / `DWELL` / `EXIT`), lưu trữ sự kiện + ảnh chụp bằng **SQLite (WAL)**, đẩy cảnh báo thời gian thực qua **WebSocket / SSE / Webhook**, và giao diện web tối giản.

## Tính năng chính

- **Local Video $\rightarrow$ RTSP Loop Streaming**: Phát lặp các file `.mp4` thành luồng RTSP local qua **MediaMTX + FFmpeg** với 1-second IDR GOP (`h264_videotoolbox` / `libx264`), hỗ trợ bật/tắt trực tiếp từ CLI hoặc Web UI.
- **Camera RTSP Registry API**: Đăng ký, kiểm tra kết nối (`probe`), bật/tắt, cập nhật RoI hot-reload, và import/export cấu hình YAML/JSON.
- **RoI Geometry Engine**: Hỗ trợ thiết lập vùng chữ nhật, đa giác (lồi/lõm), file cấu hình, hoặc vẽ trực tiếp trên Web UI; đánh giá theo `hybrid`, `bottom_center`, `center`, hoặc `bbox_overlap` (IoA) kèm **Spatial Hysteresis** chống nhấp nháy tại biên.
- **YOLO11 + Per-Camera ByteTrack**: Dùng chung 1 `SharedYoloDetector` (`yolo11s.pt` trên `mps`/`cuda`/`cpu`) kết hợp tracker ByteTrack độc lập cho từng camera.
- **Intrusion FSM chống trùng lặp**: Temporal Enter Debounce, phân biệt `ENTER` / `DWELL` / `EXIT`, Occlusion Grace Window, Same-Spot Track-Loss Handoff, và Re-entry Cooldown.
- **Realtime & Persistence**: SQLite WAL + ảnh chụp JPEG có khung hình chú thích + WebSocket (`/ws/events`) + SSE (`/api/v1/events/stream`) + Webhook bất đồng bộ.
- **Minimalist Web UI**: Giám sát trực tiếp (Live Grid & Focus), vẽ RoI trên Canvas, tra cứu lịch sử sự kiện + xem ảnh chụp, và bảng đo hiệu năng hệ thống.

## Yêu cầu hệ thống & Cài đặt

- Python 3.12 (`uv`), `mediamtx`, `ffmpeg`
- Trên macOS (Homebrew):
  ```bash
  brew install mediamtx ffmpeg
  uv venv --python 3.12 .venv
  uv pip install --python .venv/bin/python -e ".[dev]"
  ```

## Khởi chạy nhanh (Không cần đặt sẵn video trong source)

1. **Chạy Web Server**:
   ```bash
   .venv/bin/python -m intrusion.main --host 127.0.0.1 --port 8000
   ```
   *(Tùy chọn chỉ định thư mục video bất kỳ trên máy qua `--video-dir /path/to/videos` hoặc biến môi trường `INTRUSION_VIDEO_DIR`)*.
2. Mở trình duyệt tại **`http://127.0.0.1:8000`**.
3. **3 cách thêm nguồn video cực nhanh cho client**:
   - **Kéo thả / Upload nhiều video chạy ngầm trên Web UI (`+ Upload Video`)**: Chọn một hoặc nhiều file `.mp4`, `.mov`, `.avi`, `.mkv` từ máy tính — hàng đợi upload chạy ngầm (`%` tiến trình trên thanh topbar, đóng cửa sổ modal không hủy quá trình upload), tự động lưu vào `data/videos/`, phát lặp RTSP (`rtsp://127.0.0.1:8554/<ten_file>`) và cập nhật từng camera ngay khi hoàn tất.
   - **Kết nối Camera RTSP thật (`+ Add Camera`)**: Nhập trực tiếp địa chỉ `rtsp://...` của camera IP, bấm `Probe` để kiểm tra rồi lưu.
   - **Dùng thư mục video mẫu (`Load Demo Streams`)**: Nếu có sẵn video trong `Video_BE/b2_zone/` (hoặc `--video-dir`), nhấn `Load Demo Streams` để phát toàn bộ và nạp cấu hình camera/RoI.

*(Tùy chọn chạy riêng RTSP simulator từ CLI)*:
```bash
.venv/bin/python scripts/run_rtsp_sim.py
```

## Kiểm thử & Benchmark

```bash
# Kiểm tra lint
.venv/bin/ruff check src tests scripts

# Chạy toàn bộ 24 unit + integration + E2E tests
.venv/bin/pytest -v

# Chạy benchmark FPS, latency, CPU, RAM, MPS trên tập video mẫu
.venv/bin/python scripts/benchmark.py --frames 150
```

## Tài liệu thiết kế & Báo cáo kỹ thuật

- [00. Brainstorming & Kiến trúc tổng thể](docs/00-brainstorming-architecture.md)
- [01. Plan: Phát lặp video local thành RTSP & Low-latency Frame Grabber](docs/01-plan-rtsp-streaming.md)
- [02. Plan: Camera RTSP Registry API & Quản lý cấu hình](docs/02-plan-camera-registry-api.md)
- [03. Plan: RoI Geometry Engine (Polygon, Rectangle, Hysteresis)](docs/03-plan-roi-geometry.md)
- [04. Plan: AI Object Detection (YOLO11) & Per-Camera ByteTrack](docs/04-plan-ai-detection-tracking.md)
- [05. Plan: Intrusion FSM (Enter / Dwell / Exit & Anti-Duplicate)](docs/05-plan-intrusion-state-machine.md)
- [06. Plan: Event Persistence, Captures & Real-Time Streaming (WS/SSE/Webhook)](docs/06-plan-events-storage-realtime.md)
- [07. Plan: Minimalist Surveillance & RoI Editor Web UI](docs/07-plan-web-ui.md)
- [08. Báo cáo Kỹ thuật & Kết quả Đo lường Hiệu năng](docs/08-report-and-benchmarks.md)
