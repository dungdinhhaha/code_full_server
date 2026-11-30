# Xác minh sự cố: cảm biến độ ẩm đất đứng số đo

Trình tự gợi ý:
1. Đọc hồ sơ: nhà màng, nút, lô, giá trị bị kẹt.
2. Xem số đo đúng nhà màng và nút: kẹt từ lúc nào đến lúc nào, sau lệnh CLEAR có thay đổi trở lại không.
3. Tìm khoảng thiếu mẫu.
4. Đối chiếu từng mã lệnh trong hồ sơ với sổ lệnh. Đã nhận (ACK) chưa phải đã xác minh.
5. Mã nào không có trong sổ lệnh thì tìm ở nơi khác và nêu đúng loại bản ghi tìm được.
6. Không suy ra cây trong lô bị hại: số đo kẹt là lỗi dữ liệu, không phải bằng chứng đất khô hay ướt.

Bằng chứng cần có:
- [ ] fault_started_at
- [ ] application_logs
- [ ] traces
- [ ] lot_impact
- [ ] command_record
- [ ] farm_samples
- [ ] recovery_verification
