# 03. Plan — RoI Geometry Engine (Rectangle, Polygon & Boundary Handling)

## Mục tiêu
Xây dựng engine hình học chính xác, hỗ trợ đầy đủ 4 cách thiết lập RoI và xử lý triệt để bài toán đối tượng nằm trên đường ranh giới.

## Thiết kế dữ liệu RoI
- `RoiDefinition`:
  - `id`: chuỗi định danh duy nhất trong camera (VD: `zone_gate_1`)
  - `name`: tên hiển thị (VD: `Cửa chính / Quầy thu ngân`)
  - `shape`: `"rectangle"` | `"polygon"`
  - `coord_mode`: `"normalized"` (`[0.0..1.0]`, mặc định) | `"pixel"` (tự quy đổi khi biết `(W, H)`)
  - `points`: danh sách điểm `[[x1, y1], ...]` (với `rectangle` có thể truyền 2 góc `[[x1, y1], [x2, y2]]` hoặc 4 đỉnh; engine chuẩn hóa thành Polygon 4 đỉnh).
  - `allowed_classes`: danh sách lớp áp dụng (VD: `["person"]` hoặc `["person", "car", "motorcycle", "truck", "bus", "bicycle"]`).
  - `anchor_strategy`: `"hybrid"` (mặc định) | `"bottom_center"` | `"center"` | `"bbox_overlap"`
  - `min_overlap_ratio`: ngưỡng `IoA = area(bbox ∩ roi) / area(bbox)` để tính là xâm nhập (mặc định `0.25`).
  - `exit_overlap_ratio`: ngưỡng `IoA` tối đa để xác nhận đã ra hẳn khỏi vùng (mặc định `0.08` — tạo **vùng trễ không gian / spatial hysteresis**).
  - `boundary_margin_px`: khoảng đệm ngoài đường biên RoI (mặc định `12px`) cho điều kiện rời vùng.
  - `dwell_seconds`: thời gian lưu lại tối thiểu để phát sinh sự kiện `DWELL` (mặc định `3.0s`).

## Logic đánh giá xâm nhập & xử lý ranh giới
Sử dụng thư viện **Shapely** (`Polygon`, `Point`, `box`, `prepare`) với `shapely.prepared.prep` để đạt tốc độ O(1) thực tế (<0.05 ms/object):
1. **Anchor Points**:
   - `bottom_center`: `( (x1+x2)/2, y2 )` — chính xác nhất cho góc camera nhìn nghiêng xuống mặt đất (`cctv3`, `factory1`, `factory2`), tránh trường hợp đầu người cao thò ra khỏi vùng nhưng chân vẫn ở trong (hoặc ngược lại).
   - `center`: `( (x1+x2)/2, (y1+y2)/2 )`.
   - `bbox_overlap`: dùng tỷ lệ diện tích giao cắt trên diện tích bbox (`IoA`) — tối ưu cho xe tải/ô tô dài (`Road_2`) hoặc người nằm ngang (`factory3`) khi tâm hoặc cạnh đáy chạm vùng cấm.
   - `hybrid` (mặc định): thỏa mãn khi `bottom_center` thuộc RoI **HOẶC** `IoA >= min_overlap_ratio`.
2. **Xử lý đối tượng nằm trên ranh giới (Boundary Jitter Prevention)**:
   - Một đối tượng đứng sát mép đường biên sẽ có bounding box rung ±3–8 px giữa các frame.
   - Áp dụng **Dual-Threshold Spatial Hysteresis**:
     - Điều kiện **vào vùng (`is_entry_inside`)**: phải thỏa điều kiện chặt (điểm anchor nằm trong RoI hoặc `IoA >= min_overlap_ratio`).
     - Điều kiện **giữ trạng thái trong vùng (`is_stay_inside`)**: khi đã ở trạng thái `INSIDE`/`DWELL`, đối tượng chỉ bị xem là ra ngoài nếu **cả** điểm anchor nằm ngoài vùng mở rộng `roi.buffer(boundary_margin_px)` **VÀ** `IoA < exit_overlap_ratio`.

## Kế hoạch kiểm thử
- Test bằng Pytest với hàng loạt ca biên: rectangle 2-point & 4-point, polygon lồi & lõm, quy đổi normalized <-> pixel, đối tượng rung quanh đường biên 1px..10px không bị nhấp nháy, đối tượng nằm ngang cắt mép RoI.

## Tham chiếu triển khai & Kiểm chứng
- Modules: [`src/intrusion/geometry/roi.py`](../src/intrusion/geometry/roi.py), [`src/intrusion/domain/models.py`](../src/intrusion/domain/models.py).
- Điểm kỹ thuật: Dùng `shapely.prepared.prep` + `covers(Point(...))` (xử lý chính xác điểm nằm đúng trên biên) và trục bounding-box pre-check trước khi dựng `shapely.box(...)`.
- Tests: Toàn bộ 6 unit tests trong [`tests/test_roi_geometry.py`](../tests/test_roi_geometry.py).
