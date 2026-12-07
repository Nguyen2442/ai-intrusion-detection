# 00. Brainstorming & Kiến trúc Tổng thể — Hệ thống AI Phát hiện Sự kiện Xâm nhập

## 1. Phân tích bài toán (`debai.txt`) & Bộ dữ liệu video mẫu (`Video_BE/b2_zone`)

### 1.1. Yêu cầu từ `debai.txt`
Hệ thống phải giải quyết đầy đủ:
1. **Giám sát video trên giao diện web** trực quan, tối giản, dễ dùng.
2. **Phát lặp lại video local thành luồng RTSP** trên môi trường local (`MediaMTX + FFmpeg`).
3. **API đăng ký & quản lý camera RTSP** (CRUD, kiểm tra kết nối, bật/tắt luồng, import/export config).
4. **Nhận đầu vào RTSP** từ các camera đã đăng ký với cơ chế chống nghẽn buffer (zero-backlog) và tự động kết nối lại.
5. **Thiết lập RoI linh hoạt** bằng cả 4 hình thức: tọa độ hình chữ nhật, tọa độ đa giác, file cấu hình (`YAML/JSON`), và giao diện Web UI vẽ trực tiếp lên khung hình.
6. **Phát hiện người và xe cộ** bằng mô hình pre-trained công khai (`person`, `bicycle`, `car`, `motorcycle`, `bus`, `truck`).
7. **Đánh giá xâm nhập RoI** với logic rõ ràng, xử lý tốt đối tượng nằm trên ranh giới.
8. **Chống trùng lặp sự kiện** & **Phân biệt trạng thái (Bonus)**: `ENTER` (Đi vào), `DWELL` (Lưu lại/Lảng vảng), `EXIT` (Đi ra); xử lý tái xâm nhập và mất track tạm thời.
9. **Lưu trữ sự kiện theo từng camera** kèm tối thiểu: `occurred_at`, `camera_id`, `event_type`, `object_class`, `roi_id`, `confidence`, `frame_number`, và ảnh chụp (`capture_path`).
10. **Truyền tải thời gian thực (Bonus)**: WebSocket, SSE, và Webhook.
11. **Đo lường hiệu năng**: Inference FPS, độ trễ xử lý, CPU %, RAM MB, GPU/MPS, VRAM/Unified Memory.

### 1.2. Khảo sát thực nghiệm 5 video giám sát mẫu (`Video_BE/b2_zone/`)

Trước khi viết code, toàn bộ 5 video mẫu đã được phân tích thực tế về thông số kỹ thuật và bối cảnh:

| Video | Độ phân giải | FPS gốc | Số frame | Thời lượng | Codec | Đặc điểm bối cảnh & Đối tượng | Bài toán RoI kiểm thử |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- | :--- |
| `Road_2.mp4` | `1280x720` | `29.71` | `2413` | `81.21s` | H.264 | Đường giao thông nhiều làn: `car`, `truck`, `bus`, `motorcycle`, `person` (người lái) | Vùng cấm dừng/làn kiểm soát (`Polygon`), kiểm tra đa lớp phương tiện + tốc độ cao |
| `cctv3.mp4` | `1270x720` | `13.09` | `1283` | `97.99s` | H.264 | Cửa hàng bán lẻ góc rộng: nhiều `person` đi lại, đứng chọn hàng, che khuất nhau | Vùng cửa ra vào / quầy thu ngân (`Polygon`/`Rectangle`), kiểm tra `ENTER` + `DWELL` + `EXIT` & che khuất |
| `factory1.mp4` | `1920x1080` | `24.00` | `193` | `8.04s` | H.264 | Nhà xưởng/kho hàng: 2 công nhân di chuyển gần khu vực kệ hàng có khói/tủ điện | Vùng an toàn tủ điện / kệ hàng (`Rectangle`), kiểm tra 2 người đi vào & đi ra liên tiếp |
| `factory2.mp4` | `1920x1080` | `24.00` | `193` | `8.04s` | H.264 | Hành lang nhà xưởng giữa kệ hàng và dây chuyền máy: 1 công nhân đi ngang qua | Vùng hành lang máy nguy hiểm (`Polygon`), kiểm tra `ENTER` -> `DWELL` -> `EXIT` |
| `factory3.mp4` | `1920x1080` | `24.00` | `361` | `15.04s` | H.264 | Xưởng cơ khí có vạch vàng an toàn: 1 công nhân đứng cạnh máy, 1 công nhân nằm trên sàn | Vùng vạch vàng trung tâm (`Polygon`), kiểm tra phát hiện người nằm ngang + chống spam khi nằm yên (`DWELL` đúng 1 lần) |

> [!IMPORTANT]
> **Phát hiện quan trọng từ benchmark sơ bộ trên Apple M4 (`MPS`)**:
> - `yolo11n.pt` đạt **55.4 FPS** trên MPS (nhanh gần gấp đôi CPU 34.6 FPS), nhưng **bỏ sót hoàn toàn người nằm ngang** trong `factory3.mp4` và tạo false-positive biển báo thành `person` ở `Road_2.mp4`.
> - **`yolo11s.pt` trên MPS cũng đạt ~55.4 FPS (18.06 ms/frame)** — tương đương tốc độ của `yolo11n` do GPU Apple M4 bị bound ở kernel overhead chứ không phải FLOPs — nhưng **phát hiện chính xác cả 2 công nhân** (bao gồm người nằm ở `factory3.mp4`, conf `0.77`), nhận đúng `motorcycle` (`0.67`) + rider (`0.62`) ở `Road_2.mp4`, và giảm false positive rõ rệt!
> - Vì vậy kiến trúc mặc định chọn **`yolo11s.pt` trên `auto` (`mps` -> `cuda` -> `cpu`)**, đồng thời cho phép cấu hình `yolo11n.pt` qua config khi chạy trên môi trường chỉ có CPU yếu.

---

## 2. Nguyên tắc thiết kế kiến trúc ("Scale cho dự án lớn, không quá phức tạp")

Để code dễ bảo trì, dễ mở rộng cho hệ thống nhiều camera nhưng tránh over-engineering:
1. **Shared Inference Engine + Per-Camera Tracker State**:
   - Không load N bản sao YOLO vào VRAM cho N camera (tốn O(N) VRAM).
   - Dùng **1 `SharedDetector`** (thread-safe GPU/MPS lock, có thể mở rộng thành batched inference worker) kết hợp **1 `CameraTracker` (ByteTrack) riêng cho mỗi `camera_id`** để `track_id` hoàn toàn độc lập theo từng camera.
2. **Tách biệt Frame Grabber khỏi Inference Loop (Latest-Frame Drop Policy)**:
   - Mỗi camera có một `RtspFrameGrabber` thread đọc frame liên tục bằng `cv2.VideoCapture(..., CAP_FFMPEG)` và chỉ giữ **khung hình mới nhất** (`latest_frame`), tránh tích tụ hàng đợi RTSP gây trễ 5–10 giây khi AI xử lý chậm hơn FPS video gốc.
3. **Chuẩn hóa tọa độ RoI (`[0.0, 1.0]`)**:
   - Tọa độ RoI lưu chuẩn hóa theo `[0, 1]` giúp cấu hình RoI không bị vỡ khi thay đổi độ phân giải stream (VD: sub-stream 720p vs main-stream 1080p hay `1270x720` của `cctv3.mp4`), đồng thời API vẫn hỗ trợ nhập tọa độ pixel (`coord_mode="pixel"`) bằng cách tự quy đổi theo kích thước khung hình camera.
4. **Domain-Driven Layered Modularity**:
   - `domain/` (Pydantic schemas thuần) -> `geometry/` (Shapely thuần, test 100% không cần AI/RTSP) -> `engine/` (FSM trạng thái thuần + Pipeline orchestration) -> `ai/` (YOLO11 + ByteTrack) -> `streaming/` (MediaMTX + FFmpeg + RTSP reader) -> `storage/` (Async SQLite WAL behind Repository pattern) -> `events/` (Async EventBus cho DB + WebSocket + SSE + Webhook) -> `api/` + `web/`.
   - Khi scale lớn: chỉ cần thay `EventBus` sang Redis Streams/Kafka hoặc thay `CameraRepository`/`EventRepository` sang PostgreSQL/TimescaleDB mà không sửa core `geometry/`, `engine/`, hay `api/`.

---

## 3. Sơ đồ luồng dữ liệu End-to-End

```mermaid
flowchart LR
    V["Local MP4 (Video_BE/b2_zone)"] -->|FFmpeg loop -c:v copy| MTX["MediaMTX RTSP Server (:8554)"]
    EXT["External RTSP Camera"] --> GRAB
    MTX -->|rtsp://127.0.0.1:8554/stream| GRAB["RtspFrameGrabber (Latest Frame, Auto Reconnect)"]
    GRAB --> PIPE["CameraWorker Pipeline"]
    PIPE --> DET["Shared YOLO11 Detector (MPS/CUDA/CPU)"]
    DET --> TRK["Per-Camera ByteTrack"]
    TRK --> GEOM["RoI Geometry Engine (Shapely + Hysteresis)"]
    GEOM --> FSM["Intrusion FSM (Enter / Dwell / Exit / Cooldown)"]
    FSM -->|Annotated Frame| MJPEG["MJPEG Live Stream (/streams/{id}/mjpeg)"]
    FSM -->|IntrusionEvent| BUS["Async EventBus"]
    BUS --> DB["SQLite WAL (events + cameras)"]
    BUS --> CAP["Capture Snapshot Saver (.jpg)"]
    BUS --> WS["WebSocket (/ws/events) & SSE"]
    BUS --> WH["Async Webhook Dispatcher"]
    DB --> UI["Minimalist Web UI (Live, RoI Editor, Events, Metrics)"]
    WS --> UI
    MJPEG --> UI
```

---

## 4. Kế hoạch chia nhỏ từng tính năng (Feature Plans)

Hệ thống được chia thành 7 gói tính năng độc lập, mỗi gói có tài liệu thiết kế riêng, test tự động, và commit riêng lên `main`:
1. [Plan 01: RTSP Streaming & Low-Latency Frame Grabber](01-plan-rtsp-streaming.md)
2. [Plan 02: Camera RTSP Registry API & Config Management](02-plan-camera-registry-api.md)
3. [Plan 03: RoI Geometry Engine (Polygon/Rectangle & Boundary Handling)](03-plan-roi-geometry.md)
4. [Plan 04: AI Object Detection (YOLO11) & Per-Camera ByteTrack](04-plan-ai-detection-tracking.md)
5. [Plan 05: Intrusion FSM & Anti-Duplicate Logic](05-plan-intrusion-state-machine.md)
6. [Plan 06: Storage, Captures & Real-Time Event Bus (WS/SSE/Webhook)](06-plan-events-storage-realtime.md)
7. [Plan 07: Minimalist Operator Web UI & End-to-End Verification](07-plan-web-ui.md)
