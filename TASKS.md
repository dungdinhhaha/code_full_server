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

## Bổ sung 30/11/2026 — Dự đoán thu hoạch trong trang mùa vụ
- [x] Giữ nguyên menu, bố cục và CSS; đưa khối dự đoán vào panel tiến độ mùa vụ hiện có.
- [x] Gọi dự báo nền trong worker để không chặn render trang.
- [x] Lấy đặc trưng ngày từ telemetry MongoDB và chu kỳ đã chọn; không tự lấp số đo thiếu.
- [x] Xuất mô hình Ridge dạng JSON, không nạp artifact pickle khi chạy app.
- [x] Hiển thị trạng thái ML/GDD/thiếu dữ liệu và nhãn nguồn mô phỏng.
- [ ] Huấn luyện lại bằng ngày thu hoạch thực của SMIOT, rồi đánh giá tách theo từng chu kỳ trước khi tin dùng ngoài demo.
- [ ] Chưa triển khai thay đổi dự đoán này lên EC2.

## Bổ sung 30/11/2026 — Bộ dữ liệu mô phỏng để xem dự báo chạy end-to-end
- [x] Tạo script seed một lô demo riêng và telemetry synthetic theo giờ, không đụng dữ liệu farm đang có.
- [x] Gắn nhãn mô phỏng trên lô và từng mẫu; lọc đúng `prediction_demo_id`/node để không trộn telemetry của farm.
- [x] Ghi 732 mẫu synthetic vào MongoDB `smiot` trên EC2; local `.env` trỏ Atlas và gặp lỗi SSL nên seed được thực thi trên EC2 bằng `/etc/smiot/app.env`.
- [x] Đưa predictor và UI mùa vụ lên EC2; gọi predictor trên dữ liệu MongoDB cho kết quả `ml`, 30 ngày đủ mẫu, độ phủ 100%.
- [ ] Mở trang mùa vụ bằng trình duyệt và kiểm tra trực quan lô demo trên web.
- [ ] Thu ngày thu hoạch thật của nhiều lô trước khi huấn luyện/đánh giá mô hình thực tế.

## Đính chính nguồn dữ liệu 30/11/2026 — Greenhouse A
- [x] Đổi lô dự báo từ Node 99 seed riêng sang telemetry MongoDB của Greenhouse A Node 1 + Node 2; không chèn thêm telemetry.
- [x] Sửa bộ đếm ngày đủ mẫu để dùng đúng cờ `complete` sau khi pipeline gộp ngày.
- [x] Deploy EC2 và xác minh live: Node 1 28,6 °C, Node 2 28,7 °C; predictor trả `ml`, coverage 90%, `/healthz` app/MongoDB/MQTT `ok` lúc 13:44 UTC.
- [ ] Kiểm tra trực quan sau đăng nhập; thu nhãn thu hoạch thật và hiệu chuẩn mô hình trước khi coi kết quả là dự báo nông học.
- Lịch sử Node 99 vẫn còn trong MongoDB, nhưng không được chọn làm nguồn cho lô Greenhouse A.

## Cập nhật địa chỉ truy cập 30/11/2026
- [x] Đổi Elastic IP của EC2 SMIOT sang `13.236.142.130`; IP cũ `13.238.30.218` đã được giải phóng sau khi kiểm tra IP mới.
- [x] Cập nhật hostname `13-236-142-130.sslip.io`, Nginx, chứng chỉ Let's Encrypt và `SMIOT_PUBLIC_BASE_URL`.
- [x] Kiểm tra URL HTTPS: `/healthz` trả app/MongoDB/MQTT `ok`, trang gốc HTTP 200; chứng chỉ hợp lệ đến 28/02/2027.
- Backup Nginx: `/var/backups/smiot/nginx-smiot-before-ip-switch-20261130`; backup env: `/var/backups/smiot/app-env-before-ip-switch-20261130`.
