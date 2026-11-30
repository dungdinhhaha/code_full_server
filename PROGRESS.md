# Tiến độ SMIOT

## 30/11/2026 — Chuyển sang phục hồi độc lập

- Đã xác định repo `D:\IOT Trung\code_full_server`, đọc hướng dẫn và kiểm tra trạng thái Git.
- Repo có thay đổi chưa commit từ các vòng trước, giữ nguyên và tích hợp tiếp.
- Đang chạy ba nhánh backend, supervisor/ingest và giao diện UTH.
- Chưa triển khai các thay đổi của vòng này lên EC2, chưa diễn tập lỗi live.
- Phát hiện ingest hiện nằm trong app và dùng MQTT client ID cố định; phải tách đúng chủ sở hữu để tránh ghi trùng và giữ dữ liệu khi app dừng.
