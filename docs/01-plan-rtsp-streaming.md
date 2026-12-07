# 01. Plan — RTSP Local Video Loop Streaming & Low-Latency Frame Grabber

## Mục tiêu
1. Phát lặp lại các file video giám sát mẫu (`Video_BE/b2_zone/`) thành các luồng RTSP hợp lệ trên môi trường local.
2. Thu nhận luồng RTSP vào Python với độ trễ thấp, không dồn hàng đợi buffer, và tự động khôi phục khi rớt luồng.

## Giải pháp kỹ thuật
### A. Phát lặp local video -> RTSP (`RtspSimulatorService`)
- **RTSP Broker**: **MediaMTX** (`mediamtx` v1.22.1) chạy trên cổng `8554` với `configs/mediamtx.yml` (tắt các protocol không dùng hoặc bật RTSP TCP/UDP chuẩn, low internal read buffer).
- **Publisher**: **FFmpeg** cho mỗi video `.mp4`:
  - Qua kiểm tra keyframe thực tế, các file nguồn có khoảng cách IDR rất thưa (`factory1`/`factory2` chỉ có 1 keyframe ở `0s` cho 8s video, `factory3` 10.4s/keyframe). Nếu dùng `-c:v copy` thuần túy, client kết nối giữa luồng phải chờ 6–10 giây mới giải mã được frame đầu tiên.
  - Do đó simulator áp dụng **1-second IDR GOP (`-g 24 -bf 0`)** với bộ mã hóa phần cứng **`h264_videotoolbox`** trên Apple Silicon (hoặc fallback `libx264 -preset ultrafast -tune zerolatency`), giảm độ trễ kết nối xuống dưới ~2 giây và không lỗi giải mã frame tham chiếu:
  ```bash
  ffmpeg -hide_banner -loglevel error -re -stream_loop -1 -i <video.mp4> -an -c:v h264_videotoolbox -realtime 1 -g 24 -bf 0 -b:v 2500k -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:8554/<stream_name>
  ```
- **Quản lý vòng đời**: `RtspSimulatorService` hỗ trợ start/stop qua CLI (`scripts/run_rtsp_sim.py`) hoặc trực tiếp qua API `/api/v1/simulator/*` và UI, kèm watchdog kiểm tra process exit & tự khởi động lại.

### B. Thu nhận RTSP độ trễ thấp (`RtspFrameGrabber`)
- Thiết lập biến môi trường cho FFmpeg backend của OpenCV:
  `OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|max_delay;500000`
- Chạy một background thread đọc frame liên tục (`cap.read()`), ghi đè vào slot `(frame, frame_number, captured_at)` được bảo vệ bằng `threading.Lock` + `threading.Event`.
- Khi AI worker gọi `get_latest()`, nó luôn lấy **khung hình mới nhất**, loại bỏ hoàn toàn hiện tượng tích lũy trễ khi tốc độ đọc > tốc độ suy luận hoặc khi video loop quay vòng.
- Nếu đọc lỗi quá ngưỡng (`max_consecutive_failures`), thread đóng capture và reconnect theo exponential backoff (`0.5s -> 1s -> 2s -> 5s`), cập nhật trạng thái camera (`CONNECTING` / `ONLINE` / `OFFLINE`).

## Kế hoạch kiểm thử
- Unit/Integration test khởi động MediaMTX + FFmpeg loop với 1 video mẫu (VD: `factory1.mp4`), xác nhận `RtspFrameGrabber` nhận được frame đúng kích thước trong < 3s, `frame_number` tăng đều, và stop sạch không để lại process zombie.

## Tham chiếu triển khai & Kiểm chứng
- Modules: [`src/intrusion/streaming/rtsp_simulator.py`](../src/intrusion/streaming/rtsp_simulator.py), [`src/intrusion/streaming/frame_grabber.py`](../src/intrusion/streaming/frame_grabber.py), [`src/intrusion/api/routes_videos.py`](../src/intrusion/api/routes_videos.py), [`configs/mediamtx.yml`](../configs/mediamtx.yml), [`scripts/run_rtsp_sim.py`](../scripts/run_rtsp_sim.py).
- Hỗ trợ không cần video đặt sẵn: `RtspSimulatorService` quét đồng thời `uploads_dir` (`data/videos/`) và `video_dir` (`Video_BE/b2_zone/` hoặc `--video-dir`), hỗ trợ `.mp4/.mov/.avi/.mkv`, bật/tắt từng luồng (`start_stream` / `stop_stream`), và cho phép client upload trực tiếp qua `POST /api/v1/videos/upload` (đặt chỗ file nguyên tử với `_reserve_upload_path` chống trùng khi upload song song từ background queue, ghi chunk qua `asyncio.to_thread`, kiểm tra stream bằng `ffprobe` + `ffmpeg` decode frame đầu với fallback OpenCV, tự publish RTSP & đăng ký camera giữ nguyên RoI hiện có nếu trùng `cam_id`).
- Tối ưu bổ sung: `RtspFrameGrabber` hỗ trợ `max_retrieve_fps` (gọi `cap.grab()` liên tục để xả TCP buffer và chỉ `cap.retrieve()` khi cần chuyển YUV$\rightarrow$BGR), đồng thời cô lập `OPENCV_FFMPEG_CAPTURE_OPTIONS` riêng cho RTSP URL.
- Tests: `test_rtsp_simulator_and_frame_grabber_live_loop` trong [`tests/test_streaming_and_ai.py`](../tests/test_streaming_and_ai.py) và [`tests/test_videos_upload.py`](../tests/test_videos_upload.py).
