# 01. Plan — RTSP Local Video Loop Streaming & Low-Latency Frame Grabber

## Mục tiêu
1. Phát lặp lại các file video trong `Video_BE/b2_zone/` thành các luồng RTSP hợp lệ trên môi trường local.
2. Thu nhận luồng RTSP vào Python với độ trễ thấp, không dồn hàng đợi buffer, và tự động khôi phục khi rớt luồng.

## Giải pháp kỹ thuật
### A. Phát lặp local video -> RTSP (`RtspSimulatorService`)
- **RTSP Broker**: **MediaMTX** (`mediamtx` v1.22.1) chạy trên cổng `8554` với `configs/mediamtx.yml` (tắt các protocol không dùng hoặc bật RTSP TCP/UDP chuẩn, low internal read buffer).
- **Publisher**: **FFmpeg** cho mỗi video `.mp4`:
  ```bash
  ffmpeg -hide_banner -loglevel warning -re -stream_loop -1 -i <video.mp4> -an -c:v copy -rtsp_transport tcp -f rtsp rtsp://127.0.0.1:8554/<stream_name>
  ```
- **Tối ưu tài nguyên**: Toàn bộ 5 video `b2_zone` đều mã hóa H.264 -> dùng `-c:v copy` để remux trực tiếp không giải mã/mã hóa lại (<1% CPU). Nếu gặp file không phải H.264/HEVC, tự động fallback sang `libx264 -preset ultrafast -tune zerolatency`.
- **Quản lý vòng đời**: `RtspSimulatorService` hỗ trợ start/stop qua CLI (`scripts/run_rtsp_sim.py`) hoặc trực tiếp qua API `/api/v1/simulator/*` và UI, kèm watchdog kiểm tra process exit & tự khởi động lại.

### B. Thu nhận RTSP độ trễ thấp (`RtspFrameGrabber`)
- Thiết lập biến môi trường cho FFmpeg backend của OpenCV:
  `OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|max_delay;500000`
- Chạy một background thread đọc frame liên tục (`cap.read()`), ghi đè vào slot `(frame, frame_number, captured_at)` được bảo vệ bằng `threading.Lock` + `threading.Event`.
- Khi AI worker gọi `get_latest()`, nó luôn lấy **khung hình mới nhất**, loại bỏ hoàn toàn hiện tượng tích lũy trễ khi tốc độ đọc > tốc độ suy luận hoặc khi video loop quay vòng.
- Nếu đọc lỗi quá ngưỡng (`max_consecutive_failures`), thread đóng capture và reconnect theo exponential backoff (`0.5s -> 1s -> 2s -> 5s`), cập nhật trạng thái camera (`CONNECTING` / `ONLINE` / `OFFLINE`).

## Kế hoạch kiểm thử
- Unit/Integration test khởi động MediaMTX + FFmpeg loop với 1 video `b2_zone` (VD: `factory1.mp4`), xác nhận `RtspFrameGrabber` nhận được frame đúng kích thước trong < 3s, `frame_number` tăng đều, và stop sạch không để lại process zombie.
