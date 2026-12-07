# 07. Plan — Giao diện Web Tối giản & Kiểm thử Trực quan

## Mục tiêu
Xây dựng giao diện web nhẹ, trực quan, tối giản nhưng đầy đủ công cụ để giám sát, thiết lập RoI, đăng ký camera RTSP, theo dõi cảnh báo thời gian thực, tra cứu sự kiện + xem ảnh chụp, và quan sát benchmark hiệu năng.

## Kiến trúc UI (Zero-Build FastAPI Static ES Modules)
Phục vụ trực tiếp từ FastAPI tại `/` (`src/intrusion/web/`), không phụ thuộc Node build step phức tạp:
1. **Top Header & Status Bar**:
   - Tên hệ thống (`AI Intrusion Detection`), đèn trạng thái kết nối WebSocket (`LIVE`), nút **1-Click `Start Demo Streams`** (tự bật MediaMTX + FFmpeg loop 5 video mẫu và nạp preset camera nếu chưa có), nút `+ Register Camera`.
   - Badge tổng hợp: Active Cameras, Active Intrusions, Total Events, Inference FPS, CPU/RAM.
2. **4 Tab Tối giản trong 1 màn hình rõ ràng**:
   - **Live Monitor**:
     - Lưới camera hiển thị luồng **MJPEG có overlay AI** (RoI polygon màu xanh lá khi bình thường / **đỏ nhấp nháy khi có xâm nhập**, bounding box màu theo trạng thái `OUTSIDE`/`ENTER`/`DWELL`, `track_id`, FPS camera).
     - Thanh **Real-time Alert Banner & Live Event Feed** bên phải cập nhật tức thì qua WebSocket (`ENTER` cam/vàng, `DWELL` đỏ, `EXIT` xám) kèm badge đếm cảnh báo trên từng thẻ camera.
   - **RoI Editor (Trực quan trên Canvas)**:
     - Chọn camera -> hiển thị khung hình trực tiếp từ camera làm nền Canvas.
     - Chọn chế độ vẽ **Polygon** (click từng điểm, double-click hoặc bấm Finish để đóng đa giác) hoặc **Rectangle** (kéo thả), hoặc nhập/sửa trực tiếp JSON tọa độ.
     - Chọn `allowed_classes` (`person`, `car`, `motorcycle`, `truck`, `bus`, `bicycle`), `anchor_strategy` (`hybrid`, `bottom_center`, `center`, `bbox_overlap`), `dwell_seconds`.
     - Lưu xuống backend -> áp dụng tức thì lên luồng live không cần khởi động lại.
   - **Event History & Captures**:
     - Bộ lọc: Camera, Event Type (`ENTER` / `DWELL` / `EXIT`), Object Class, RoI ID, Limit.
     - Bảng danh sách sự kiện đầy đủ các trường yêu cầu (`Time`, `Camera`, `Event`, `Class`, `RoI`, `Track ID`, `Conf`, `Frame #`, `Dwell`).
     - Click vào dòng sự kiện mở modal/preview **ảnh chụp màn hình tại thời điểm xảy ra sự kiện** (`capture_url`).
   - **Cameras & System Metrics**:
     - Quản lý camera RTSP (thêm mới, probe kiểm tra RTSP, bật/tắt, xóa, import/export JSON config).
     - Bảng đo lường thời gian thực: Per-camera Inference FPS, Latency (ms), CPU %, Memory (MB), Device (`MPS`/`CUDA`/`CPU`).

## Kế hoạch kiểm thử
- Chạy live server + RTSP simulator trên 5 video giám sát mẫu, mở trình duyệt thật (qua Browser subagent) kiểm tra hiển thị luồng live, vẽ thêm/sửa RoI trên canvas, xác nhận sự kiện đẩy real-time qua WebSocket, tra cứu bảng sự kiện và mở ảnh capture.

## Tham chiếu triển khai & Kiểm chứng
- Modules: [`src/intrusion/web/index.html`](../src/intrusion/web/index.html), [`src/intrusion/web/static/styles.css`](../src/intrusion/web/static/styles.css), [`src/intrusion/web/static/api.js`](../src/intrusion/web/static/api.js), [`src/intrusion/web/static/roi-editor.js`](../src/intrusion/web/static/roi-editor.js), [`src/intrusion/web/static/app.js`](../src/intrusion/web/static/app.js).
- Tính năng UI hoàn thiện: Live Monitor (khu vực kéo-thả/upload video ngay tại màn hình trống khi chưa có video, tự động chuyển MJPEG $\le 3$ camera hoặc Zoom Focus, và dùng `fetch() + Blob + ObjectURL + AbortController` khi $\ge 4$ camera để tránh nghẽn giới hạn 6 kết nối HTTP/1.1 mà không bị double-fetch), RoI Canvas Editor hỗ trợ cả `normalized` và `pixel` + nút `+ New Zone` + `Undo Point`, Event History có lọc `RoI ID` + phân trang `Prev/Next`, modal Upload Video, modal Add/Edit Camera kèm chip chọn nhanh luồng RTSP local, quản lý thư viện Video (`Start`/`Stop`/`+ Camera`/`Delete`), và bảng hiệu năng chi tiết từng camera.
- Kiểm tra: `node --check` cho toàn bộ JS modules, kiểm thử route UI `/` & `/static/*` trong `test_api_cameras_events.py`, và kiểm thử luồng live 5 camera với WebSocket/MJPEG/Capture.
