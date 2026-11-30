# Quy trình thay đổi và xác minh

1. Đọc hướng dẫn, kiểm tra Git và xác định file đang chạy.
2. Chia quyền sở hữu file trước khi sửa song song; thống nhất hợp đồng dữ liệu giữa các nhánh.
3. Ghi thay đổi vào ACTIVITY_LOG.md; cập nhật TASKS.md và PROGRESS.md.
4. Kiểm tra local trước khi triển khai. Ghi rõ kiểm tra nào chạy được và kiểm tra nào chưa chạy.
5. EC2: đối chiếu account/instance, sao lưu code và cấu hình, áp thay đổi, kiểm tra dịch vụ/health/login; rollback khi thất bại.
6. Diễn tập chỉ đóng incident khi có bằng chứng sau hành động. ACK đơn thuần không chứng minh phục hồi.
7. Từ 30/11/2026: SMIOT dùng quan sát và phục hồi riêng; không cấu hình lại hoặc gọi Datadog. Tài liệu và bằng chứng lịch sử không đại diện trạng thái hiện tại.
