# Chuyển SMIOT sang phục hồi độc lập — 30/11/2026

## Mục tiêu
Một EC2 chạy app, MongoDB, Mosquitto, bộ thu dữ liệu độc lập và bộ giám sát/phục hồi độc lập. Giao diện mang nhận diện UTH, không có tab hoặc liên kết Datadog. Chỉ công bố trạng thái phục hồi khi có dữ liệu xác minh.

## Phân công và quyền sở hữu file
1. `local_recovery`: `service/local_supervisor.py`, `scripts/local_recovery/`, `deploy/local_recovery/`, test supervisor. Xây tiến trình độc lập, lưu incident và bằng chứng, giới hạn thử lại, tái sử dụng guard phục hồi hiện có.
2. `backend_migration`: `main.py`, các file `service/` khác, `agent/`, `requirements.txt`, `.env.example`, test backend. Chuyển metric/log/điều tra về MongoDB; chặn gọi Datadog; phối hợp tách bộ thu MQTT tránh hai bên ghi trùng.
3. `frontend_migration`: `pages/`, `components/`, `static/`. Home hiển thị sức khỏe nội bộ; incident đi theo phát hiện → bằng chứng → quyết định → lệnh/ACK → xác minh. Bỏ tab và mọi link Datadog. Logo, favicon và trang đăng nhập dùng nhận diện UTH.
4. Agent chính: tích hợp, kiểm tra, hướng dẫn chạy, nhật ký và cấu hình bootstrap/resume. Không sửa đè file agent sở hữu.

## Tiêu chí kiểm tra
- App chạy khi không có SDK, agent và khóa Datadog; không gọi dịch vụ này.
- Backend phân biệt không có dữ liệu, mẫu cũ, ACK và kết quả đã xác minh.
- Bộ thu MQTT tiếp tục ghi dữ liệu khi web app dừng; chỉ có một chủ sở hữu ingest.
- Supervisor sống ngoài app, tạo incident id, chống trùng và không restart vô hạn.
- Không gán bằng chứng giả vào hồ sơ hoặc tự đánh dấu W1–W10 đã phục hồi.
- Kiểm tra unit/integration phù hợp, đăng nhập, Home, incident, desktop và mobile nếu runtime khả dụng.
- Triển khai EC2 có sao lưu và đối chiếu danh tính máy trước khi thay đổi; trạng thái live phải được ghi riêng với trạng thái local.

## Trạng thái
- [x] Đọc AGENTS.md, kiểm tra thay đổi đang có và chia 3 agent.
- [ ] Backend độc lập và dữ liệu quan sát nội bộ.
- [ ] Supervisor và bộ thu dữ liệu độc lập.
- [ ] Giao diện và nhận diện UTH.
- [ ] Tích hợp, kiểm tra và hướng dẫn triển khai.
