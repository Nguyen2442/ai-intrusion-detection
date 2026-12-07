# 02. Plan — Camera RTSP Registry API & Quản lý Cấu hình

## Mục tiêu
Cung cấp REST API chuẩn xác để đăng ký, quản lý địa chỉ RTSP, cấu hình RoI, kiểm tra kết nối luồng, và tự động điều khiển worker xử lý cho từng camera.

## Thiết kế API (`/api/v1/cameras`)
| Method | Endpoint | Chức năng |
| :--- | :--- | :--- |
| `POST` | `/api/v1/cameras` | Đăng ký camera RTSP mới + danh sách RoI tùy chọn; tự động khởi chạy worker nếu `enabled=true` |
| `GET` | `/api/v1/cameras` | Danh sách tất cả camera kèm trạng thái realtime (`ONLINE`, `OFFLINE`, `CONNECTING`, `STOPPED`), FPS, số sự kiện |
| `GET` | `/api/v1/cameras/{camera_id}` | Chi tiết một camera và các RoI |
| `PATCH` | `/api/v1/cameras/{camera_id}` | Cập nhật tên, `rtsp_url`, `enabled`, ngưỡng confidence, hoặc RoIs (hot-reload worker) |
| `DELETE` | `/api/v1/cameras/{camera_id}` | Dừng worker và xóa camera khỏi registry |
| `POST` | `/api/v1/cameras/{camera_id}/probe` | Kiểm tra nhanh kết nối RTSP bằng OpenCV/FFprobe, trả về độ phân giải & FPS gốc |
| `PUT` | `/api/v1/cameras/{camera_id}/rois` | Cập nhật riêng danh sách RoI (từ UI editor hoặc tọa độ JSON) và hot-reload |
| `POST` | `/api/v1/config/import` | Nạp hàng loạt camera + RoI từ JSON/YAML config (`configs/cameras.yaml`) |
| `GET` | `/api/v1/config/export` | Xuất toàn bộ cấu hình camera + RoI ra JSON |
| `POST` | `/api/v1/cameras/presets/demo` | Nạp nhanh bộ preset 5 camera mẫu trỏ về local RTSP server |

## Validation & Bảo mật URL
- `rtsp_url` phải hợp lệ định dạng `rtsp://...` hoặc `rtsps://...` (khi testing có thể bật tùy chọn `allow_file_sources` cho đường dẫn file `.mp4` trong môi trường unit test).
- `camera_id` chuẩn hóa slug `[a-zA-Z0-9_-]+`, chống path traversal khi lưu file capture theo `camera_id`.
- Mật khẩu trong RTSP URL (`rtsp://user:pass@host/...`) sẽ được che khi log ra console (`mask_rtsp_url`).

## Kế hoạch kiểm thử
- Test CRUD đầy đủ với FastAPI `TestClient` / `httpx.AsyncClient`: tạo, trùng ID trả `409`, sửa RTSP URL/RoI, probe lỗi/thành công, import/export YAML/JSON, xóa camera.

## Tham chiếu triển khai & Kiểm chứng
- Modules: [`src/intrusion/api/routes_cameras.py`](../src/intrusion/api/routes_cameras.py), [`src/intrusion/storage/repositories.py`](../src/intrusion/storage/repositories.py), [`src/intrusion/engine/pipeline.py`](../src/intrusion/engine/pipeline.py).
- Hot-reload: `PUT /api/v1/cameras/{id}/rois` và `PATCH /api/v1/cameras/{id}` tự đồng bộ tên, RoI, và ngưỡng `confidence_threshold` của `ByteTrackTracker` mà không ngắt luồng RTSP khi URL không đổi; kiểm tra không trùng `roi.id` (trả HTTP `422`).
- Tests: `test_camera_crud_roi_update_and_validation` trong [`tests/test_api_cameras_events.py`](../tests/test_api_cameras_events.py).
