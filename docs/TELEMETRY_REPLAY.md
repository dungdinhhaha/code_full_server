# Telemetry khi app SMIOT khởi động lại

## Đường dữ liệu

Thiết bị/Velxio phát `farm/sensor` với QoS 1 và `device_id`, `boot_id`,
`sample_sequence`, `measured_at` → Mosquitto giữ phiên subscriber
`smiot-mongo-ingest-v1` → app kết nối lại và lưu mẫu vào MongoDB.
MongoDB bỏ qua bản phát lại trùng theo farm, kênh, message ID và readings.
Thời điểm đo gốc vẫn nằm trong `source.device_measured_at`; `timestamp`
của tài liệu là lúc app nhận mẫu.

Agent đối chiếu mẫu đã được ghi, ví dụ:

```powershell
python -m agent.telemetry_reconcile --farm greenhouse_a --device DEVICE_ID --boot BOOT_ID --node 1 --first 100 --last 120
```

`complete=true` chỉ có nghĩa toàn bộ dải số thứ tự yêu cầu đã có trong
MongoDB. `missing_sequences` là lỗ còn thiếu, không được tạo mẫu thay thế.
Sau mỗi lần MQTT kết nối, app tự chạy audit sau 30 giây và lưu kết quả theo
farm/node/device/boot vào `telemetry_reconciliation`. Đây là bước quan sát;
việc ghi bù là do broker phát lại và đường ingest hiện có thực hiện.

## Điều kiện và giới hạn

- Phiên MQTT bền chỉ có hiệu lực sau khi app kết nối một lần với cấu hình mới.
- Broker phải còn chạy và publisher phải dùng QoS 1. Hàng đợi broker có giới
  hạn 10.000 bản tin; quá giới hạn có thể mất mẫu.
- Broker và app cùng một EC2: nếu EC2 hoặc Mosquitto cũng dừng, cần bộ đệm
  trên thiết bị/bridge để giữ dữ liệu. Cấu hình này không bảo đảm trường hợp đó.
- `smiot_demo_stream` phát trong cùng process app. Khi app dừng, nguồn demo
  cũng dừng; không có mẫu được tạo trong khoảng đó để ghi bù.
- Trước khi triển khai trên EC2, sao lưu cấu hình Mosquitto và code, kiểm tra
  cấu hình bằng `mosquitto -c ... -v`/công cụ phù hợp rồi kiểm tra `/healthz`.
  Kiểm chứng với một publisher riêng: app dừng → phát các sequence tăng dần →
  app lên → agent báo `complete=true` và MongoDB có đúng một bản mỗi mẫu.

## Diễn tập đã chạy

Ngày 29/11/2026, một publisher độc lập gửi hai mẫu QoS 1 khi `smiot.service`
đang dừng. Sau khi app khởi động lại, MongoDB `telemetry` có đúng sequence
`1, 2`; agent đối chiếu báo `complete=true`, `missing_count=0`; app và hai
phụ thuộc trở lại `ok`. Ca dùng `farm_key=replay_drill`, tách khỏi 10 farm
trên giao diện. Chi tiết và mã SSM ở `ACTIVITY_LOG.md`.
