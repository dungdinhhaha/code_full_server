# Quy trình thay đổi và xác minh

1. Đọc hướng dẫn, kiểm tra Git và xác định file đang chạy.
2. Chia quyền sở hữu file trước khi sửa song song; thống nhất hợp đồng dữ liệu giữa các nhánh.
3. Ghi thay đổi vào ACTIVITY_LOG.md; cập nhật TASKS.md và PROGRESS.md.
4. Kiểm tra local trước khi triển khai. Ghi rõ kiểm tra nào chạy được và kiểm tra nào chưa chạy.
5. EC2: đối chiếu account/instance, sao lưu code và cấu hình, áp thay đổi, kiểm tra dịch vụ/health/login; rollback khi thất bại.
6. Diễn tập chỉ đóng incident khi có bằng chứng sau hành động. ACK đơn thuần không chứng minh phục hồi.
7. Từ 30/11/2026: SMIOT dùng quan sát và phục hồi riêng; không cấu hình lại hoặc gọi Datadog. Tài liệu và bằng chứng lịch sử không đại diện trạng thái hiện tại.

## Quy trình dự đoán mùa vụ
- Giữ nguyên route và layout `/mongodb-lab`; chỉ thêm nội dung bên trong panel tiến độ đang có.
- Đọc chu kỳ/lô đã chọn và telemetry vận hành từ MongoDB; loại các dòng seed lịch sử cố định. Telemetry từ thiết bị mô phỏng vẫn dùng được cho demo nhưng phải giữ nhãn synthetic.
- Chỉ chạy Ridge khi đủ ít nhất 7 ngày telemetry hoàn chỉnh, có đủ cảm biến cần thiết và chất lượng dữ liệu đạt ngưỡng.
- Nếu không đủ đầu vào, chỉ dùng GDD khi chu kỳ có `target_gdd`; nếu không có thì trả “chưa đủ dữ liệu”. Không điền giá trị mặc định để tạo dự báo.
- Artifact chạy là JSON coefficients, không dùng `joblib`/pickle ở runtime. Bộ dữ liệu tham khảo trên GitHub do script sinh ra, phải được đánh dấu mô phỏng; không trình bày metric tham khảo như độ chính xác của nhà màng SMIOT.
- Trước khi dùng thực tế: ghi nhãn ngày thu hoạch thật, huấn luyện theo `crop_cycle_id`, kiểm định trên các chu kỳ giữ riêng, rồi mới bật/đánh giá dự báo ML.
- Dữ liệu mô phỏng để demo phải nằm trong lô riêng, có `synthetic=true` và `prediction_demo_id`; bộ nạp telemetry phải lọc đúng mã đó để không trộn mẫu demo vào farm đang vận hành.
- Script nạp demo: `python -m scripts.seed_harvest_prediction_demo`. Trên EC2 phải nạp `/etc/smiot/app.env` trước khi gọi; script chỉ thêm mẫu còn thiếu và upsert một lô demo riêng, không sửa/xóa telemetry đang có.
- EC2 đang dùng MongoDB local `127.0.0.1`, database `smiot`; `.env` trên máy dev có thể trỏ Atlas khác. Xác minh đúng nguồn trước khi seed, không dùng kết quả lỗi TLS từ máy dev để kết luận MongoDB EC2 hỏng.
- Khi seed xong, kiểm tra số mẫu theo `meta.ai_prediction_demo_id`, gọi `load_harvest_story(farm_key, lot_id)` và `predict_harvest(story)`, rồi kiểm `/healthz`. Chỉ hiển thị dự báo với nhãn mô phỏng; không gọi đó là dự báo đã hiệu chuẩn trên vụ thật.

## Quy trình hiện hành cho lô dự báo Greenhouse A (cập nhật 30/11/2026)
- Lấy dữ liệu MongoDB theo `farm_key=greenhouse_a`, Node 1 và Node 2; dữ liệu là stream thiết bị mô phỏng và phải giữ nhãn synthetic.
- Node 99 seed cũ không còn là đầu vào/nguồn biểu đồ của lô này; giữ nguyên bản ghi cũ nhưng truy vấn vận hành loại chúng ra.
- `scripts.seed_harvest_prediction_demo` chỉ upsert metadata chu kỳ liên kết Node 1/2, không tạo telemetry.
- Xác minh bằng `load_harvest_story('greenhouse_a', lot_id)`, kiểm `nodes`, `latest_node_samples`, coverage, predictor và `/healthz` sau khi nạp `/etc/smiot/app.env` trên EC2.
- Dự báo live vẫn dùng Ridge tham khảo học từ dữ liệu tạo sinh; không tuyên bố đã hiệu chuẩn nông học nếu chưa có ngày thu hoạch thật.

## Quy trình đổi public IP EC2 — 30/11/2026
- Địa chỉ truy cập mới: `https://13-236-142-130.sslip.io` (Elastic IP `13.236.142.130`), instance SMIOT `i-00bf2d3591d3ee0a2`, region `ap-southeast-2`.
- Khi đổi IP: tạo Elastic IP mới cùng region, gắn vào ENI của EC2, cập nhật Nginx/server_name và `SMIOT_PUBLIC_BASE_URL`, phát hành chứng chỉ HTTPS cho hostname sslip.io mới, kiểm `/healthz` và trang gốc; chỉ sau đó giải phóng IP cũ.
- Không tái dùng EIP đang gắn với ENI/NAT hoặc tài nguyên khác.
