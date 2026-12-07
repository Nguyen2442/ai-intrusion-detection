# 04. Plan — AI Object Detection (YOLO11) & Per-Camera ByteTrack

## Mục tiêu
Phát hiện chính xác đối tượng **người** và **xe cộ** từ các luồng camera thực tế với FPS cao, tài nguyên GPU/CPU tối ưu, và gán ID theo dõi ổn định trên từng camera.

## Lựa chọn mô hình & Lý do kỹ thuật
- **Detector**: **Ultralytics YOLO11** (`yolo11s.pt` mặc định, tùy chọn `yolo11n.pt` / `yolo11m.pt`).
  - **Bằng chứng thực nghiệm trên Apple M4 (5 video mẫu)**:
    - `yolo11s.pt` trên Apple MPS đạt **55.4 FPS (~18.0 ms/frame)** — ngang bằng `yolo11n.pt` (55.4 FPS) do GPU Apple Silicon ở kích thước batch=1 bị chi phối bởi kernel dispatch overhead.
    - Về độ chính xác: `yolo11s.pt` phát hiện thành công công nhân nằm ngã trên sàn trong `factory3.mp4` (`conf=0.77`, trong khi `yolo11n.pt` bỏ sót hoàn toàn), bắt đúng xe máy `motorcycle` (`0.67`) + người lái (`0.62`) trong `Road_2.mp4`, và loại bỏ false-positive biển báo giao thông thành `person`.
- **Ánh xạ lớp đối tượng (Class Mapping)**:
  - COCO `0` (`person`) -> category `person`
  - COCO `1` (`bicycle`), `2` (`car`), `3` (`motorcycle`), `5` (`bus`), `7` (`truck`) -> category `vehicle`
  - Lưu cả `object_class` chi tiết (VD: `truck`, `car`, `person`) và `object_category` (`person` / `vehicle`) để vừa đáp ứng tìm kiếm chi tiết vừa tổng hợp báo cáo.
- **Kiến trúc Shared Detector + Per-Camera ByteTrack**:
  - Khởi tạo **1 instance `SharedYoloDetector`** dùng chung cho toàn bộ các camera (khóa truy cập model bằng `threading.Lock` để an toàn trên PyTorch MPS/CUDA, giữ mức RAM/VRAM ổn định khi tăng số lượng camera).
  - Mỗi camera sở hữu **1 instance `ByteTrackTracker`** độc lập (`ultralytics.trackers.byte_tracker.BYTETracker`), hoạt động trên output detections `(x1, y1, x2, y2, conf, cls)` ở mỗi frame. Điều này đảm bảo `track_id` của Camera A không bao giờ xung đột hay reset theo Camera B.
  - Tham số ByteTrack tinh chỉnh cho giám sát vùng: `track_high_thresh=0.45`, `track_low_thresh=0.10`, `new_track_thresh=0.50`, `track_buffer=45` (giữ ID qua che khuất ngắn ~1.5–3s), `match_thresh=0.80`.

## Kế hoạch kiểm thử
- Test `SharedYoloDetector` trên các ảnh/frame thật từ tập video mẫu xác nhận trả về `person` (kể cả người nằm ở `factory3`) và `car/truck/motorcycle` ở `Road_2`.
- Test `ByteTrackTracker` độc lập theo 2 camera giả lập xác nhận `track_id` ổn định qua nhiều frame và khi mất detect 2–5 frame liên tiếp không bị đổi ID.

## Tham chiếu triển khai & Kiểm chứng
- Modules: [`src/intrusion/ai/detector.py`](../src/intrusion/ai/detector.py), [`src/intrusion/ai/tracker.py`](../src/intrusion/ai/tracker.py).
- Tối ưu thực tế: Downscale đầu vào vượt quá `max_input_width=960` bằng `cv2.resize(..., INTER_LINEAR)` trước khi nạp YOLO11, giúp tốc độ trên `1920x1080` tăng từ ~20 FPS lên **43–45 FPS** và giảm độ trễ trung bình 5 luồng xuống ~24 ms/lần suy luận đơn lẻ.
- Tests: `test_bytetrack_isolation_and_empty_frame_handling` và `test_shared_yolo_detector_on_sample_videos` trong [`tests/test_streaming_and_ai.py`](../tests/test_streaming_and_ai.py).
