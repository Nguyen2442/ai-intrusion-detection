# 08. Báo cáo Kỹ thuật & Kết quả Đo lường Hiệu năng

Tài liệu này tổng hợp đầy đủ 8 nội dung báo cáo theo yêu cầu kỹ thuật của hệ thống **AI Intrusion Detection**, kèm số liệu thực nghiệm đo được trên máy Apple Silicon M4 (16 GB Unified Memory, macOS 26.4, Python 3.12).

---

## 1. Phương pháp phát video local thành luồng RTSP

- **Kiến trúc**: Sử dụng **MediaMTX v1.22.1** làm RTSP server trung gian (cổng `8554`, hỗ trợ TCP/UDP, tắt các giao thức dư thừa trong [`configs/mediamtx.yml`](../configs/mediamtx.yml)) kết hợp **FFmpeg 9.1** để phát lặp vô hạn (`-stream_loop -1 -re`) cho các file `.mp4` trong `Video_BE/b2_zone/` ([`src/intrusion/streaming/rtsp_simulator.py`](../src/intrusion/streaming/rtsp_simulator.py)).
- **Phát hiện thực nghiệm về GOP & Tối ưu độ trễ khởi động**:
  - Các video nguồn đều mã hóa H.264 nhưng có khoảng cách keyframe (IDR) rất thưa (`factory1.mp4` và `factory2.mp4` chỉ có **1 keyframe ở `0.000s`** cho toàn clip 8.04s; `factory3.mp4` là **10.42s**; `cctv3.mp4` là **6.11s**; `Road_2.mp4` là **5.38s**).
  - Nếu dùng `-c:v copy` thuần túy, client kết nối giữa vòng lặp phải đợi 6–10.4 giây mới giải mã được frame đầu (`dt = 8044 ms`).
  - **Giải pháp**: Ép chu kỳ keyframe **1 giây (`-g 24 -bf 0`)** bằng bộ mã hóa phần cứng **`h264_videotoolbox`** trên Apple Silicon (hoặc fallback `libx264 -preset ultrafast -tune zerolatency`), giảm thời gian kết nối xuống **~1.9–2.2s** (nhanh hơn ~4 lần) và loại bỏ hoàn toàn lỗi thiếu frame tham chiếu (`co located POCs unavailable`).
- **Thu nhận RTSP (`RtspFrameGrabber`)**:
  - Đặt `OPENCV_FFMPEG_CAPTURE_OPTIONS="rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|probesize;131072|analyzeduration;500000|max_delay;500000"` giới hạn riêng cho kết nối RTSP (dưới lock khi mở `VideoCapture` để không ảnh hưởng tới seek trên file `.mp4` local).
  - Thread đọc nền liên tục xả buffer và chỉ giữ **khung hình mới nhất**, tự động kết nối lại theo exponential backoff (`0.5s -> 5.0s`).

---

## 2. Cấu trúc API đăng ký camera & Quản lý địa chỉ RTSP

- Triển khai qua FastAPI tại [`src/intrusion/api/routes_cameras.py`](../src/intrusion/api/routes_cameras.py):
  - `POST /api/v1/cameras`: Đăng ký camera mới (`id`, `name`, `rtsp_url`, `enabled`, `confidence_threshold`, `target_fps`, `rois`), kiểm tra hợp lệ scheme `rtsp://` / `rtsps://`, lưu vào SQLite và tự động khởi chạy `CameraWorker`.
  - `GET /api/v1/cameras`, `GET /api/v1/cameras/{id}`: Trả về cấu hình kèm trạng thái realtime (`ONLINE`/`CONNECTING`/`OFFLINE`/`STOPPED`, FPS, latency, `active_intrusions`, `total_events`).
  - `PATCH /api/v1/cameras/{id}`, `PUT /api/v1/cameras/{id}/rois`: Cập nhật cấu hình hoặc thay thế RoI với cơ chế **hot-reload** (nạp lại RoI ngay lập tức không làm gián đoạn luồng RTSP nếu URL không đổi).
  - `DELETE /api/v1/cameras/{id}`: Dừng worker sạch sẽ và xóa bản ghi.
  - `POST /api/v1/cameras/{id}/probe`, `POST /api/v1/cameras/probe-url`: Kiểm tra kết nối RTSP thực tế và trả về độ phân giải, FPS gốc, độ trễ kết nối.
  - `POST /api/v1/config/import`, `GET /api/v1/config/export`, `POST /api/v1/cameras/presets/demo`: Quản lý cấu hình khai báo bằng JSON/YAML.
- **Bảo mật**: Che mật khẩu nhúng trong RTSP URL (`mask_rtsp_url`) trước khi ghi log; xác thực `camera_id` theo regex `[a-zA-Z0-9_-]{1,64}` chống path traversal.

---

## 3. Phương pháp thiết lập khu vực phát hiện (RoI)

Hệ thống hỗ trợ đầy đủ 4 phương thức cấu hình tại [`src/intrusion/domain/models.py`](../src/intrusion/domain/models.py) và [`src/intrusion/geometry/roi.py`](../src/intrusion/geometry/roi.py):
1. **Tọa độ hình chữ nhật (`shape: "rectangle"`)**: Chấp nhận 2 điểm góc chéo `[[x1, y1], [x2, y2]]` hoặc 4 đỉnh, tự chuẩn hóa thành Polygon 4 đỉnh.
2. **Tọa độ đa giác (`shape: "polygon"`)**: Đa giác $N \ge 3$ đỉnh (hỗ trợ cả đa giác lõm, tự sửa đa giác tự cắt qua `.buffer(0)`).
3. **File cấu hình (`YAML/JSON`)**: Khai báo tập trung trong [`configs/cameras.example.yaml`](../configs/cameras.example.yaml) hoặc import/export qua API.
4. **Giao diện Web UI (`RoiCanvasEditor`)**: Vẽ trực tiếp Polygon hoặc Rectangle trên ảnh chụp không overlay của camera, đồng bộ hai chiều với JSON tọa độ chuẩn hóa `[0.0, 1.0]`.

Lưu trữ tọa độ chuẩn hóa `[0.0, 1.0]` giúp RoI độc lập hoàn toàn với độ phân giải khác nhau của các camera (`1280x720`, `1270x720`, `1920x1080`).

---

## 4. Mô hình phát hiện đối tượng & Lý do lựa chọn

- **Mô hình sử dụng**: **Ultralytics YOLO11 (`yolo11s.pt` mặc định, tùy chọn `yolo11n.pt`)** kết hợp **ByteTrack (`BYTETracker`)** độc lập theo từng camera ([`src/intrusion/ai/detector.py`](../src/intrusion/ai/detector.py), [`src/intrusion/ai/tracker.py`](../src/intrusion/ai/tracker.py)).
- **Nhóm lớp mục tiêu**: Lọc từ COCO gồm `person` (`0` $\rightarrow$ category `person`) và nhóm phương tiện (`1: bicycle`, `2: car`, `3: motorcycle`, `5: bus`, `7: truck` $\rightarrow$ category `vehicle`).
- **Lý do chọn `yolo11s.pt` làm mặc định (bằng chứng thực nghiệm trên 5 video)**:
  - Trong `factory3.mp4` (công nhân nằm ngã trên sàn), `yolo11n.pt` bỏ sót hoặc đứt track (`ENTER: 2, DWELL: 0, EXIT: 1`), trong khi **`yolo11s.pt` phát hiện ổn định công nhân nằm với độ tin cậy `0.78`** và giữ xuyên suốt (`ENTER: 1, DWELL: 1, EXIT: 0`).
  - Trong `Road_2.mp4`, `yolo11s.pt` giảm rõ rệt hiện tượng đoán nhầm biển báo thành `person` và phân biệt tốt `motorcycle` (`0.67`) + người lái (`0.62`).
  - Trên Apple M4 MPS với bộ tiền xử lý `max_input_width=960` và ngưỡng `confidence_threshold=0.42`, `yolo11s.pt` đạt **41.71 FPS trung bình** (~24 ms/frame), đủ phục vụ nhiều luồng thời gian thực đồng thời.
- **Kiến trúc mở rộng**: Dùng **1 `SharedYoloDetector`** chia sẻ chung trọng số trên GPU/MPS (tiết kiệm VRAM/RAM O(1)) kết hợp **N `ByteTrackTracker` riêng biệt** theo từng `camera_id` để ID theo dõi không xung đột giữa các camera.

---

## 5. Logic đánh giá xâm nhập & Xử lý ranh giới

- Thực thi bằng **Shapely `PreparedGeometry`** (`CompiledRoi` trong [`src/intrusion/geometry/roi.py`](../src/intrusion/geometry/roi.py)) đạt tốc độ ~0.7–0.8 ms/frame cho cả Tracking + FSM:
  - `bottom_center`: Điểm chân $\left(\frac{x_1+x_2}{2}, y_2\right)$ nằm trong RoI — tối ưu cho camera góc nghiêng xuống mặt sàn (`cctv3`, `factory1`, `factory2`).
  - `center`: Tâm bbox $\left(\frac{x_1+x_2}{2}, \frac{y_1+y_2}{2}\right)$.
  - `bbox_overlap`: Tỷ lệ đè lấp $\text{IoA} = \frac{\text{area}(\text{bbox} \cap \text{RoI})}{\text{area}(\text{bbox})} \ge \text{min\_overlap\_ratio}$ (mặc định `0.25`) — cần thiết cho xe tải lớn hoặc người nằm ngang.
  - `hybrid` (mặc định): Kích hoạt khi `bottom_center` hoặc `center` nằm trong RoI (`.covers()` bao gồm cả điểm trên biên) **hoặc** `IoA >= min_overlap_ratio`.
- **Xử lý đối tượng nằm trên đường ranh giới (Spatial Hysteresis)**:
  - Điều kiện **vào vùng**: Phải vượt ngưỡng chặt (`covers` đa giác gốc hoặc `IoA >= 0.25`).
  - Điều kiện **giữ trạng thái trong vùng**: Sử dụng vùng đệm mở rộng `polygon.buffer(boundary_margin_px)` (`12px`) kết hợp ngưỡng thoát thấp hơn `exit_overlap_ratio` (`0.08`). Nhờ vậy, rung lắc bounding box $\pm 5\text{–}10\text{ px}$ ngay tại mép vùng không gây nhấp nháy `ENTER`/`EXIT`.

---

## 6. Phương pháp chống sự kiện trùng lặp

[`IntrusionStateEngine`](../src/intrusion/engine/state_machine.py) duy trì máy trạng thái hữu hạn (FSM) cho từng cặp `(roi_id, track_id)` với 4 lớp chống nhiễu/trùng lặp:
1. **Temporal Enter Debounce (`enter_debounce_frames = 3`)**: Đối tượng phải xuất hiện liên tiếp trong vùng đủ N frame mới phát `ENTER` đúng 1 lần, loại bỏ nhiễu false-positive 1–2 frame.
2. **Dwell Deduplication (`dwell_seconds`)**: Chỉ phát `DWELL` đúng **1 lần duy nhất** mỗi lượt xâm nhập khi thời gian lưu lại $\ge \text{dwell\_seconds}$; khi đứng yên lâu không phát thêm sự kiện thừa.
3. **Occlusion Grace Window (`exit_grace_seconds = 1.5s`) & Same-Spot Track Handoff**: Nếu đối tượng tạm bị che khuất hoặc detector hụt box ngắn hơn `exit_grace_seconds`, trạng thái được giữ nguyên. Nếu ByteTrack gán `track_id` mới cho đối tượng mất dấu trước đó tại đúng vị trí cũ ($\text{IoU} \ge 0.55$, cùng class), engine kế thừa trạng thái (`entered_at`, `dwell_emitted`) thay vì bắn `EXIT`/`ENTER` giả.
4. **Re-entry Cooldown (`reentry_cooldown_seconds = 2.0s`)**: Sau khi `EXIT` thực sự, nếu cùng `track_id` bước ra/vào sát mép lại trong < 2s sẽ không spam `ENTER` tức thì mà chờ hết cooldown mới xác nhận lượt xâm nhập mới.

---

## 7. Cấu trúc dữ liệu sự kiện (`IntrusionEvent`)

Lưu trữ trong **SQLite (WAL mode)** với index theo `(camera_id, occurred_at DESC)`, `event_type`, `object_class`, `roi_id` ([`src/intrusion/storage/repositories.py`](../src/intrusion/storage/repositories.py)), kèm ảnh chụp JPEG chất lượng 88% lưu bất đồng bộ theo `data/captures/<camera_id>/<YYYY-MM-DD>/<event_id>.jpg`:

```json
{
  "id": "b8c4f1d2a7...",
  "occurred_at": "2026-12-07T09:17:12.481000+00:00",
  "camera_id": "cam_factory1",
  "camera_name": "Factory 1 - Warehouse Rack & Panel",
  "event_type": "ENTER",
  "object_class": "person",
  "object_category": "person",
  "roi_id": "zone_hazard_aisle",
  "roi_name": "Hazard Rack Zone",
  "track_id": 12,
  "confidence": 0.8042,
  "frame_number": 146,
  "bbox": [614.2, 275.8, 661.0, 412.5],
  "dwell_seconds": 0.0,
  "capture_path": "cam_factory1/2026-12-07/b8c4f1d2a7....jpg",
  "capture_url": "/api/v1/captures/cam_factory1/2026-12-07/b8c4f1d2a7....jpg"
}
```

Truyền tải thời gian thực đồng thời qua **WebSocket** (`/ws/events`), **SSE** (`/api/v1/events/stream`), và **Async Webhook** (`INTRUSION_WEBHOOK_URLS`).

---

## 8. Kết quả đo lường hiệu năng thực tế

### 8.1. Benchmark Pipeline đơn luồng trên 5 video mẫu (`scripts/benchmark.py --frames 150`)

Đo trên Apple M4 (16 GB Unified Memory), `imgsz=640`, `max_input_width=960`:

| Model & Device | Overall FPS | Avg Latency | YOLO (ms) | Track+FSM (ms) | p95 Latency | CPU % | Peak RSS (MB) | GPU/MPS Mem (MB) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`yolo11s.pt` (`mps`)** | **41.71** | **23.98 ms** | 23.20 | 0.78 | 33.71 ms | **72.8%** | 1372.6 | 36.08 |
| `yolo11n.pt` (`mps`) | 57.68 | 17.34 ms | 16.75 | 0.59 | 24.62 ms | 85.7% | 1614.2 | 46.19 |
| `yolo11s.pt` (`cpu`) | 16.91 | 59.14 ms | 58.32 | 0.82 | 67.68 ms | 259.8% | 1543.8 | N/A |
| `yolo11n.pt` (`cpu`) | 32.44 | 30.83 ms | 29.43 | 0.68 | 32.62 ms | 262.3% | 1527.5 | N/A |

Chi tiết từng camera với cấu hình mặc định **`yolo11s.pt` (`mps`)**:

| Camera ID | Độ phân giải | FPS suy luận | Latency TB | p95 Latency | Sự kiện ghi nhận (150 frames) |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `cam_road2` | `1280x720` | 37.1 FPS | 26.96 ms | 34.45 ms | `ENTER=6, DWELL=4, EXIT=3` |
| `cam_cctv3` | `1270x720` | 39.9 FPS | 25.08 ms | 34.61 ms | `ENTER=10, DWELL=5, EXIT=4` |
| `cam_factory1` | `1920x1080` | 44.4 FPS | 22.51 ms | 25.10 ms | `ENTER=2, DWELL=2, EXIT=0` |
| `cam_factory2` | `1920x1080` | 43.0 FPS | 23.25 ms | 26.03 ms | `ENTER=1, DWELL=1, EXIT=0` |
| `cam_factory3` | `1920x1080` | 45.3 FPS | 22.09 ms | 25.47 ms | `ENTER=1, DWELL=1, EXIT=0` |

### 8.2. Đo lường tải đồng thời 5 luồng RTSP thực tế (End-to-End Server)

Chạy đồng thời **MediaMTX + 5 FFmpeg loop RTSP publishers + 5 RTSP Frame Grabbers + Shared YOLO11s MPS + FastAPI + WebSocket + MJPEG** trong 18 giây:

| Phiên bản tối ưu | Active Cameras | Total Inference FPS | Avg Latency (gồm chờ lock + decode) | CPU % | Process RSS (MB) | MPS Alloc (MB) | Sự kiện phát sinh |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| Trước tối ưu (`1080p` raw + full-frame encode) | 5 | 16.49 FPS (~3.3/cam) | 359.6 ms | 65.8% | 735.3 MB | 43.58 MB | 58 events |
| **Sau tối ưu (`max_w=960`, `grab/retrieve` cap, lazy draw/960p MJPEG, `target_fps=8`)** | **5** | **25.58 FPS (~5.0/cam)** | **210.8 ms (-41%)** | **50.6% (-23%)** | 1079.8 MB | 46.40 MB | **62 events** (`ENTER=30, DWELL=9, EXIT=23`) |

### 8.3. Các tối ưu bổ sung cho Backend & Frontend
- **Backend**: Dùng `torch.inference_mode()`, bỏ qua vẽ OpenCV `draw_annotations` khi không có client đang xem live và không phát sinh sự kiện (tiết kiệm copy 1080p), theo dõi `_latest_annotated_seq` để ảnh đầu tiên sau khi quay lại tab Live luôn mới nhất, xác thực không trùng `roi.id` trả `422`, và giảm timeout thoát MJPEG xuống `0.35s`.
- **Frontend**: Chuyển vòng lặp snapshot nhiều camera từ `<img src>` sang `fetch() + Blob + ObjectURL + AbortController` để loại bỏ hiện tượng double-request dưới `Cache-Control: no-store`, giải phóng memory ngay sau `onload`, và hủy request ngay lập tức khi đổi tab.
