# 06. Plan — Event Persistence, Captures & Real-Time Streaming (WS / SSE / Webhook)

## Mục tiêu
Lưu trữ bền vững sự kiện theo từng camera, chụp ảnh bằng chứng có vẽ khung hình tại thời điểm xảy ra sự kiện, và truyền tải sự kiện tức thì tới client/hệ thống ngoài.

## Cấu trúc dữ liệu sự kiện (`IntrusionEvent`)
Đáp ứng đầy đủ tối thiểu từ `debai.txt` + các trường mở rộng:
- `id`: UUID string
- `occurred_at`: ISO-8601 UTC timestamp (`datetime`)
- `camera_id`: ID camera đã đăng ký
- `camera_name`: tên camera
- `event_type`: `"ENTER"` | `"DWELL"` | `"EXIT"`
- `object_class`: `"person"` | `"car"` | `"motorcycle"` | `"truck"` | `"bus"` | `"bicycle"`
- `object_category`: `"person"` | `"vehicle"`
- `roi_id`: ID khu vực phát hiện
- `roi_name`: tên khu vực
- `track_id`: ID đối tượng từ ByteTrack
- `confidence`: độ tin cậy (`0.0..1.0`)
- `frame_number`: số thứ tự khung hình tại thời điểm phát sinh
- `bbox`: `[x1, y1, x2, y2]`
- `dwell_seconds`: thời gian đã lưu trong vùng (`0.0` cho `ENTER`)
- `capture_path`: đường dẫn tương đối tới ảnh `.jpg` đã lưu (vẽ sẵn RoI + bbox đối tượng gây sự kiện + nhãn trạng thái)
- `capture_url`: `/api/v1/captures/{capture_path}`

## Lưu trữ & Truyền tải
- **SQLite (WAL Mode)** qua `aiosqlite` với chỉ mục trên `(camera_id, occurred_at DESC)`, `(event_type)`, `(object_class)`, `(roi_id)` đảm bảo truy vấn nhanh kể cả khi có hàng trăm nghìn sự kiện, và tách biệt sau `EventRepository` để dễ chuyển sang PostgreSQL/TimescaleDB ở quy mô lớn.
- **Capture Saver**: lưu ảnh JPEG chất lượng 85% không chặn luồng inference (chạy qua `asyncio.to_thread`), tổ chức theo thư mục `data/captures/<camera_id>/<YYYY-MM-DD>/<event_id>.jpg`.
- **EventBus**:
  - Nhận sự kiện từ `CameraWorker` qua `asyncio.Queue` (thread-safe `loop.call_soon_threadsafe`).
  - Ghi DB + lưu ảnh chụp -> phát song song tới:
    1. **WebSocket `/ws/events`** (broadcast JSON sự kiện + cảnh báo camera + metrics mỗi 1s).
    2. **SSE `/api/v1/events/stream`** (Server-Sent Events lọc theo `camera_id` tùy chọn).
    3. **Async Webhook Dispatcher** (nếu cấu hình `webhook_urls`, gửi POST JSON bất đồng bộ kèm retry nhẹ).

## Kế hoạch kiểm thử
- Test `CameraRepository` & `EventRepository`: insert, filter đa điều kiện (`camera_id`, `event_type`, `object_class`, `roi_id`, `from`, `to`, `limit/offset`), thống kê theo camera.
- Test WebSocket & SSE endpoint nhận sự kiện thực tế ngay khi publish vào `EventBus`.

## Tham chiếu triển khai & Kiểm chứng
- Modules: [`src/intrusion/storage/database.py`](../src/intrusion/storage/database.py), [`src/intrusion/storage/repositories.py`](../src/intrusion/storage/repositories.py), [`src/intrusion/storage/captures.py`](../src/intrusion/storage/captures.py), [`src/intrusion/events/bus.py`](../src/intrusion/events/bus.py), [`src/intrusion/api/ws.py`](../src/intrusion/api/ws.py), [`src/intrusion/api/routes_events.py`](../src/intrusion/api/routes_events.py).
- Ảnh chụp bằng chứng: Mỗi sự kiện lưu ảnh JPEG riêng qua `stamp_event_snapshot`, vẽ nổi bật bbox cuối cùng ngay cả khi đối tượng vừa rời khung hình ở sự kiện `EXIT`.
- Tests: [`tests/test_storage_repositories.py`](../tests/test_storage_repositories.py) và [`tests/test_realtime_ws_sse.py`](../tests/test_realtime_ws_sse.py).
