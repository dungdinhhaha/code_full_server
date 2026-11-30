# Xác minh sự cố: dịch vụ ứng dụng dừng

Trình tự gợi ý:
1. Đọc hồ sơ, chú ý bên mở hồ sơ và các mốc giờ.
2. Đối chiếu từng lần chạy workflow với mốc phục hồi: lần nào ghi `recovered`, lần nào `already_healthy`.
3. Kiểm tra bằng chứng phục hồi: HTTP và mẫu mới.
4. Dịch vụ chạy lại KHÔNG có nghĩa vận hành nhà màng đã ổn.
5. Sự cố cấp dịch vụ: không suy ra lô trồng bị ảnh hưởng.

Bằng chứng cần có:
- [ ] fault_started_at
- [ ] application_logs
- [ ] traces
- [ ] workflow_runs
- [ ] command_record
- [ ] recovery_verification
