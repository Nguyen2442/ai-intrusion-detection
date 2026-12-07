# 05. Plan — Intrusion Finite State Machine & Anti-Duplicate Engine

## Mục tiêu
Quản lý vòng đời xâm nhập cho từng cặp `(roi_id, track_id)`, loại bỏ hoàn toàn sự kiện trùng lặp khi đối tượng đứng yên/rung lắc tại biên, đồng thời phân biệt chính xác 3 trạng thái: **`ENTER`**, **`DWELL`**, **`EXIT`**.

## Thiết kế Máy trạng thái (FSM)

Với mỗi `(roi_id, track_id)` đang theo dõi, duy trì một `TrackZoneState`:
```
  [OUTSIDE]
      |  (entry_hit && consecutive_in >= enter_debounce_frames)
      |  (AND now - last_exit_at >= reentry_cooldown_sec)
      v
  [ENTERED]  ---> Emit ENTER (đúng 1 lần)
      |  (dwell_elapsed >= roi.dwell_seconds)
      v
  [DWELLING] ---> Emit DWELL (đúng 1 lần mỗi lượt xâm nhập)
      |
      |  (không còn stay_hit trong >= exit_grace_seconds / exit_grace_frames)
      v
  [EXITED]   ---> Emit EXIT (đúng 1 lần, ghi kèm tổng dwell_seconds) ---> [OUTSIDE]
```

### Cơ chế chống trùng lặp & xử lý nhiễu (4 lớp bảo vệ)
1. **Temporal Enter Debounce (`enter_debounce_frames = 3`, hoặc `min_enter_duration_sec`)**:
   - Đối tượng mới xuất hiện trong RoI cần tồn tại tối thiểu 3 khung hình liên tiếp mới kích hoạt `ENTER`, loại bỏ nhiễu false-positive 1 khung hình.
2. **Spatial Hysteresis (từ Plan 03)**:
   - Khi đã vào trạng thái `ENTERED`/`DWELLING`, đối tượng chỉ bắt đầu đếm thoát khi vượt qua vùng đệm `boundary_margin_px` và `IoA < exit_overlap_ratio`.
3. **Occlusion & Detection-Drop Grace Window (`exit_grace_seconds = 1.5s`)**:
   - Trong video thực tế (`cctv3.mp4`), người có thể bị che khuất 0.5–1.0s hoặc detector mất box vài frame. Nếu tracker chưa thấy lại trong `< 1.5s`, state giữ nguyên không vội bắn `EXIT` giả rồi lại bắn `ENTER` lặp.
   - Sau `exit_grace_seconds` không thấy track quay lại trong vùng (hoặc track biến mất khỏi khung hình), mới phát sự kiện `EXIT` và dọn bộ nhớ state để không leak RAM khi chạy lâu.
4. **Re-entry Cooldown (`reentry_cooldown_sec = 2.0s`) & Spatial Same-Spot Guard**:
   - Nếu cùng `track_id` vừa `EXIT` sát mép và quay lại ngay trong `< 2.0s`, làm mượt thành tiếp tục ở trong vùng (hoặc ức chế spam `ENTER`).
   - Ngoài ra, nếu một đối tượng đang đứng yên trong RoI nhưng ByteTrack gán nhầm `track_id` mới tại đúng vị trí cũ (IoU bbox > 0.65 với track vừa mất `< 1.5s` trước đó trong cùng RoI), engine **kế thừa trạng thái** thay vì bắn `ENTER` trùng!

## Kế hoạch kiểm thử
- Viết bộ test tổng hợp (~12 kịch bản): đi vào bình thường (`ENTER` 1 lần), đứng yên 10s (`ENTER` + đúng 1 `DWELL`), đi ra (`EXIT` kèm `dwell_seconds`), nhấp nháy 1–2 frame (bị lọc), mất detect 0.8s (không bắn `EXIT`/`ENTER` giả), tái xâm nhập trong cooldown, và đổi `track_id` tại cùng vị trí (kế thừa state không spam).

## Tham chiếu triển khai & Kiểm chứng
- Modules: [`src/intrusion/engine/state_machine.py`](../src/intrusion/engine/state_machine.py).
- Chi tiết cài đặt: Tách riêng mốc `exit_started_at` khi chuyển vào `PENDING_EXIT` (tránh tính nhầm khoảng trễ giữa các frame) và lọc các box confidence thấp chưa từng xác nhận trong FSM trước khi vào state machine (`confidence_threshold=0.42`).
- Tests: 6 kịch bản unit test trong [`tests/test_state_machine.py`](../tests/test_state_machine.py) + kiểm thử thực tế qua `test_e2e_factory1_triggers_real_intrusion_events_and_captures`.
