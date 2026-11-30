# SMIOT — Trung tâm vận hành nhà màng UTH

Ứng dụng quan sát 10 nhà màng dưa lưới, điều khiển thiết bị mô phỏng, quản lý mùa vụ và điều tra/phục hồi sự cố. Số liệu giao diện lấy từ MongoDB và trạng thái dịch vụ; thiết bị trong dự án là mô phỏng.

## Kiến trúc hiện tại

Hướng triển khai từ 30/11/2026 là quan sát và phục hồi độc lập trên một EC2, không cần tài khoản hoặc khóa Datadog.

| Thành phần | Vai trò |
|---|---|
| NiceGUI/Python | Giao diện, API, phân quyền và hồ sơ sự cố |
| MongoDB | Telemetry, mùa vụ, quyết định, lệnh/ACK và bằng chứng |
| Mosquitto | MQTT và lưu phiên/QoS 1 trong giới hạn hàng đợi |
| Bộ thu độc lập | Ghi dữ liệu thiết bị khi web app dừng |
| Supervisor độc lập | Kiểm tra sức khỏe, tạo sự cố và gọi bộ phục hồi có guard |
| AI agent | Phân tích nguyên nhân và tìm bằng chứng; hành động qua quy tắc backend |

Supervisor và bộ thu phải là tiến trình riêng với app. Cả EC2 dừng thì các tiến trình này cũng dừng; không có bộ cứu máy nằm ngoài EC2 trong kiến trúc này.

## Chạy local

Cần Python 3.10 trở lên, MongoDB và Mosquitto đang chạy.

```powershell
git clone https://github.com/dungdinhhaha/code_full_server.git
cd code_full_server
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Chỉnh `.env` với địa chỉ MongoDB/MQTT của bạn và secret đăng nhập riêng. Không commit file này hoặc dùng mật khẩu production để demo local.

```dotenv
MONGODB_URI=mongodb://127.0.0.1:27017
MONGODB_DATABASE=smiot
MQTT_HOST=127.0.0.1
MQTT_PORT=1883
SMIOT_OBSERVABILITY_MODE=standalone
```

```powershell
python main.py
```

Mở `http://localhost:8080`. Cấu hình tạo tài khoản và các giá trị bắt buộc khác xem `.env.example` và `service/auth.py`. Không có tài khoản/mật khẩu production trong README.

## Kiểm tra và vận hành

- `TASKS.md`: công việc và file từng nhánh sở hữu.
- `PROGRESS.md`: phần đã làm, kiểm tra và giới hạn còn lại.
- `PROCESS.md`: quy trình thay đổi và triển khai có sao lưu.
- `ACTIVITY_LOG.md`: nhật ký thao tác.
- `deploy/local_recovery/`: dịch vụ systemd và cấu hình bộ phục hồi.
- `scripts/local_recovery/`: công cụ chạy và kiểm tra độc lập.

App có `/healthz`. Một lệnh đã ACK chưa đồng nghĩa với kết quả đã xác minh. Hồ sơ chỉ được đóng khi có bằng chứng sau hành động.

## Cấu trúc mã

| Thư mục | Nội dung |
|---|---|
| `pages/`, `components/`, `static/` | Trang web, layout và ảnh UTH |
| `service/` | MongoDB, MQTT, điều khiển, detector và supervisor |
| `agent/` | Điều tra nguyên nhân, bằng chứng và đề xuất phục hồi |
| `scripts/` | Công cụ vận hành, mô phỏng và diễn tập |
| `deploy/` | Cấu hình triển khai |
| `tests/` | Kiểm tra backend và logic an toàn |
| `velxio/`, `wokwi/` | Mô phỏng thiết bị IoT |
| `docs/`, `outputs/` | Tài liệu và kết quả theo từng thời điểm |

Các thư mục Terraform, tài liệu thi và bằng chứng Datadog cũ là lịch sử của dự án. Không chạy lại cấu hình cũ khi triển khai hướng độc lập.
