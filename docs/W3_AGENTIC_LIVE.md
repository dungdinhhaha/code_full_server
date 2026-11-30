# W3: phục hồi dịch vụ và agent điều tra sau sự cố

Trạng thái kiểm chứng ngày 29/11/2026: đã triển khai trên EC2 `i-00bf2d3591d3ee0a2` (`ap-southeast-2`, account `920235987407`) và chạy **một** lượt dừng nhầm `smiot.service` live. Hồ sơ web: `INC-SMIOT-20261128T193846-90DFCD60`.

## Chuỗi đang chạy

1. Datadog monitor `342585838` thấy `systemd.unit.active=0`, kích hoạt W3 workflow.
2. Workflow gọi SSM document `SMIOT-GuardedStartApp` v2. `smiot_recover.py` kiểm tra dấu hiệu cấm, phụ thuộc MongoDB/MQTT, tài nguyên và hạn mức trước khi start. AI không được quyền vượt guard.
3. Sau guard trả `recovered`, SSM xếp `agent.live_recovery` chạy nền. Worker đọc snapshot đã chụp trước restart, tạo hồ sơ `service_down`, kiểm `/healthz` và mẫu MongoDB mới rồi mới ghi `recovery_verification`.
4. Worker chạy `telemetry_reconcile.audit_recent` với sequence của publisher độc lập, phân loại nguyên nhân bằng AI từ snapshot, tìm bằng chứng thiếu và lưu `agent_recovery_reports` trong MongoDB. Web `/incident/<id>` đọc các bản ghi này.

## Bằng chứng lượt live

- Workflow run: `375fdf3c-aa80-47b5-89d7-5101b48b0570`, Success; guard `recovered`, cause `stopped`, action `start`.
- Hồ sơ `INC-SMIOT-20261128T193846-90DFCD60`: recovered, `/healthz` HTTP 200, mẫu mới nhất cách 3,1 giây ở bước xác minh; thời gian từ lúc lỗi đến phục hồi 4 phút 7 giây.
- Agent report complete: AI đề xuất `stopped`, confidence 0,96; 120 nhóm sequence, 0 sequence thiếu. Monitor sau diễn tập OK; ba dịch vụ `smiot`, `mongod`, `mosquitto` active.
- Test guard 28/28 và Linux Docker 23/23; test trang/agent 18/18, 12/12, 17/17. SSM v1 đã lưu tại `outputs/agentic/ssm_guarded_start_v1_backup.json`.

## Vị trí và giới hạn

- EC2 code: `/opt/smiot/scripts/aws/recovery/smiot_recover.py`, `/opt/smiot/agent/live_recovery.py`; trạng thái guard: `/var/lib/smiot/recovery`; báo cáo agent: `/var/lib/smiot-agent/runs` và MongoDB `agent_recovery_reports`.
- Secret: `/etc/smiot/app.env` và `/etc/smiot/ai.key`. Không sao chép khóa vào log hoặc Git. Datadog local MCP từng chỉ sai tổ chức; đối chiếu Datadog qua EC2/SSM.
- Mosquitto QoS 1 giữ và phát lại **chỉ** thông điệp publisher độc lập đã phát trong lúc app dừng. Dữ liệu synthetic do app tự sinh tạm ngừng khi app dừng; agent không chế tạo mẫu thay thế. `missing_sequences=0` không chứng minh có dữ liệu từ mọi nguồn trong khoảng dừng.
- Một lần classifier gặp lỗi tạm thời rồi chạy lại thành công. Code retry/resume được triển khai sau lượt diễn tập và đã qua compile/unit test; chưa có lượt outage thứ hai xác minh riêng bản vá này.
- Trang Datadog events có thể báo không có event trong khung giờ mặc dù monitor Alert và workflow run đã được ghi nhận. Xem monitor/run trực tiếp khi đối chiếu. Một số nhãn chung về CLEAR và ID run trên trang W3 còn cần sửa để diễn đạt chính xác hơn.
