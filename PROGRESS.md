# Tiến độ SMIOT

## 30/11/2026 — Chuyển sang phục hồi độc lập

- Đã xác định repo `D:\IOT Trung\code_full_server`, đọc hướng dẫn và kiểm tra trạng thái Git.
- Repo có thay đổi chưa commit từ các vòng trước, giữ nguyên và tích hợp tiếp.
- Đang chạy ba nhánh backend, supervisor/ingest và giao diện UTH.
- Chưa triển khai các thay đổi của vòng này lên EC2, chưa diễn tập lỗi live.
- Phát hiện ingest hiện nằm trong app và dùng MQTT client ID cố định; phải tách đúng chủ sở hữu để tránh ghi trùng và giữ dữ liệu khi app dừng.

## 30/11/2026 — Tích hợp dự đoán thu hoạch
- Đã xem `Dự đoán` trong repo Thuloan081026/IOT. Trang riêng của họ gọi FastAPI ở `localhost:8000`; phần SMIOT đã được tích hợp trực tiếp vào trang mùa vụ hiện có thay vì nhúng dịch vụ riêng.
- Trang giữ nguyên menu/layout. Dự báo nền đọc chu kỳ và telemetry MongoDB, hiển thị ngày/khoảng dự kiến và cảnh báo nguồn dữ liệu.
- Đã xuất Ridge reference thành JSON; runtime không tải pickle. Bộ huấn luyện tham khảo được sinh bằng script, vì vậy chưa coi các metric của nó là độ chính xác trên SMIOT.
- Chưa chạy ứng dụng với MongoDB thật, chưa xác minh hiển thị trên trình duyệt và chưa triển khai EC2. Huấn luyện bằng ngày thu hoạch thật của SMIOT vẫn mở.

## 30/11/2026 — Bổ sung dữ liệu mô phỏng để chạy dự báo ngay
- Đã thêm `scripts/seed_harvest_prediction_demo.py`: tạo một lô demo riêng cùng 30 ngày mẫu cảm biến theo giờ, có cờ synthetic rõ ràng.
- Mẫu được cô lập bằng `prediction_demo_id` và node ảo 99; truy vấn lịch sử và đầu vào dự báo chỉ lấy đúng bộ mẫu này, tránh trộn với dữ liệu nhà màng khác.
- Danh sách lô đánh dấu “MÔ PHỎNG AI” để không nhầm với vụ thật.
- Chưa ghi được dữ liệu vào MongoDB: kết nối Atlas từ máy local trả `SSL handshake failed`. Chưa có dự báo end-to-end trên MongoDB hoặc web.
- Cập nhật: xác minh app EC2 dùng MongoDB local `127.0.0.1`, database `smiot`; đã ghi 732 mẫu synthetic cùng lô `melon-ai-prediction-demo-v1`.
- Đã triển khai các file dự báo và UI mùa vụ lên EC2, có sao lưu tại `/var/backups/smiot/harvest-prediction-20261130T112040Z`; sau restart `/healthz` trả app/MongoDB/MQTT `ok`.
- Predictor trên EC2 đọc 720 mẫu của 30 ngày hoàn chỉnh, độ phủ 100%, trả dự báo tham khảo `2026-12-12` (cửa sổ kiểm tra `2026-12-03`–`2026-12-15`), có nhãn synthetic. Chưa mở trình duyệt kiểm tra trực quan.

## 30/11/2026 — Đính chính dự báo lô Greenhouse A
Lô đã chuyển khỏi Node 99 sang telemetry MongoDB Greenhouse A Node 1 + Node 2; không chèn telemetry mới. Lúc 13:44 UTC, Node 1 28,6 °C / Node 2 28,7 °C; predictor live trả `ml`, coverage 90%, `/healthz` app/MongoDB/MQTT `ok`. Dữ liệu và thiết bị vẫn mô phỏng; Ridge chưa hiệu chuẩn theo thu hoạch thật. Node 99 seed cũ còn trong DB nhưng không được dùng cho lô này. Còn mở: kiểm tra trực quan sau đăng nhập.

## 30/11/2026 — Đổi IP EC2
IP EC2 SMIOT đã đổi từ `13.238.30.218` sang Elastic IP `13.236.142.130`. HTTPS hostname mới `https://13-236-142-130.sslip.io`, chứng chỉ Let's Encrypt đã cấp, app base URL và Nginx đã cập nhật. Health app/MongoDB/MQTT OK, trang gốc trả 200. IP cũ đã giải phóng. Fallback URL trong `service/traceability.py` và script seed cũng đổi.
