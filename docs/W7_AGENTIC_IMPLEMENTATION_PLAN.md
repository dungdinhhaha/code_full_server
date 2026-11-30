# W7 · Điều tra độ ẩm và xử lý theo từng vùng

Ưu tiên W7 trước các ca còn lại. Một Luna 6 phụ trách code và test. Agent chính giữ kế hoạch, kiểm tích hợp và ghi nhật ký. Đợt này triển khai và kiểm ở môi trường local với thiết bị mô phỏng.

## Luồng thực hiện

1. App đọc mẫu MongoDB và quy tắc hiện có. Khi đủ tín hiệu ướt ở hai node cùng vùng, hoặc phát hiện điều kiện nghi rò theo dữ liệu thủy lực, app chặn lịch của đúng vùng tại nơi lịch chuẩn bị phát lệnh. Trạng thái chặn phải tồn tại qua các lần chạy lịch. Nếu ứng dụng chỉ có ánh xạ farm, giới hạn xử lý ở farm mô phỏng và ghi rõ phạm vi.
2. Agent điều tra mẫu trước và sau cảnh báo, tuổi mẫu, sequence, node đối chứng, lịch hoặc lệnh, trạng thái van/bơm và số đo lưu lượng. Nếu nguồn nào thiếu thì đưa vào báo cáo. Với mẫu cũ, đọc lần cuối thiết bị phát, broker nhận, app ingest và MongoDB ghi ở đâu có bằng chứng.
3. Với một node tăng, xem dấu hiệu rò cục bộ cùng lúc với lỗi đo. Lưu lượng khi vùng không được lệnh tưới là một dấu hiệu nghi rò. S2 chỉ cho tự sửa khi xác nhận node đang sử dụng profile mô phỏng có thể khôi phục và lệnh khớp farm, node và lượt diễn tập.
4. UI có nút Khóa van cho vùng quá ẩm hoặc nghi rò. Dùng đường lệnh thiết bị ảo hiện có. Hiển thị riêng lệnh đã gửi, ACK đúng lệnh, và đọc lại van đóng/lưu lượng giảm nếu bộ mô phỏng có đủ dữ liệu. Lịch vẫn bị chặn sau khi van đóng.
5. Với mẫu hợp lệ liên tiếp dưới ngưỡng đã cấu hình, tạo đề xuất tưới kèm vùng, các mẫu và lần tưới gần nhất nếu có. Chỉ đi qua luồng duyệt hoặc điều khiển hiện hữu. Dữ liệu quá ẩm chưa ổn định, nghi rò hoặc mẫu cũ phải chặn đề xuất thực thi.
6. Sau khi trả profile về bình thường, chờ ACK khớp rồi đọc ba mẫu mới liên tiếp, hợp lệ và hết spike. Với nghi rò hoặc quá ẩm, ghi kết quả an toàn hiện tại và chỉ xem xét mở lại lịch khi có bằng chứng của đúng vùng. Ghi nguồn và thời điểm của mỗi phép kiểm.

## Datadog

Giữ monitor, Terraform và JSON W7 hiện tại trong đợt đầu. Callback có thể bổ sung bằng chứng khi ghép chắc chắn với hồ sơ. Nếu callback thiếu phạm vi thì dùng phát hiện nội bộ của app làm nguồn cho lượt diễn tập và ghi đúng nguồn trên web. Kiểm đường Alert → workflow → callback riêng trước khi công nhận kích hoạt tự động từ Datadog.

## Cấu hình diễn tập

`SMIOT_DEMO_MODE=true` bật bộ mô phỏng. `SMIOT_W7_AUTO_INTERLOCK=true` cho phép W7 chặn phát lịch tưới trong môi trường diễn tập. `SMIOT_W7_AUTO_PROFILE_RESTORE=true` cho phép dừng profile lỗi S2 sau khi bằng chứng cùng farm xác nhận điều kiện. Kiểm dải độ ẩm của farm trước khi thử nhánh đất khô và hai node cùng ướt. Nếu thiếu dải ngưỡng dùng được cho nguồn mô phỏng, hồ sơ cần hiển thị thiếu cấu hình.

Khi cần chứng minh Alert → workflow trên Datadog trước lúc app tự khôi phục profile S2, đặt `SMIOT_W7_MIN_FAULT_SECONDS=110` cho môi trường demo. Mặc định `0` để giữ hành vi khôi phục ngay. Giới hạn tối đa 300 giây; đây chỉ là cửa sổ quan sát của thiết bị mô phỏng, không áp dụng cho lệnh điều khiển thật.

Kiểm cả hai trường hợp chặn lịch và khóa van. Chặn lịch chỉ áp dụng cho các lượt bắt đầu. Lượt dừng đang tới giờ vẫn phải chạy. Khi thử nút khóa van, dùng đúng hồ sơ đang có interlock và đối chiếu mã lệnh trong ACK. Tắt cấu hình diễn tập sau khi đã dọn trạng thái thử.

## Nghiệm thu

| Ca thử | Kết quả mong đợi |
|---|---|
| Hai node cùng vùng tăng, mẫu mới và vượt ngưỡng | Lịch của vùng bị chặn. Lịch ngoài phạm vi vẫn chạy. |
| Một node tăng, có bằng chứng S2, đường nước ổn | Đúng node được đưa về profile bình thường. Chỉ xác minh sau ACK và ba mẫu mới phù hợp. |
| Một node tăng, nước vẫn chảy ngoài lệnh | Hồ sơ ghi nghi rò, lịch bị chặn và có nút Khóa van. Lần đọc lại mới được xác nhận van đã đóng. |
| Mẫu cũ hoặc dữ liệu đối chứng thiếu | Hồ sơ nêu bằng chứng có được, chỗ thiếu và bước kiểm tra tiếp. |
| Mẫu hợp lệ liên tiếp cho thấy đất khô | Có đề xuất tưới đúng vùng và cần người duyệt. |
