# Trợ lý xác minh vận hành SMIOT (bản thử)

Chỉ đọc dữ liệu nghiệp vụ; chỉ ghi `agent_*`. Không điều khiển thiết bị, không đóng sự cố.
**Chưa tích hợp vào web, chưa triển khai lên máy chủ, chưa đọc Datadog trực tiếp.**

## Chạy

```bash
python -m agent.cli run
```
```bash
python -m agent.cli run --tui
```
```bash
python -m agent.evals.run
```
```bash
python -m unittest discover -s agent/tests -t .
```

Model thật (gửi nội dung hồ sơ ra ngoài):
`python -m agent.cli run --provider openai --model <tên> --allow-external`
với `OPENAI_API_KEY` và, nếu dùng dịch vụ tương thích, `OPENAI_BASE_URL`.

MongoDB cục bộ: đặt `AGENT_MONGO_URI=mongodb://127.0.0.1:27018`, rồi `seed-dev`,
`run --store mongo --incident <mã>`, `replay <mã lượt> --store mongo`.
Hàng việc: `python -m agent.remote worker | webhook | scan`.
So hai lượt: `python -m agent.diff A.jsonl B.jsonl`; dấu vết: `python -m agent.diff --spans A.jsonl`.

## Tình trạng 8 module (trung thực)

| Module | Đã có | Chưa có |
|---|---|---|
| 1 Lõi | Vòng lặp, ngân sách, sự kiện chỉ thêm, chạy tiếp | |
| 2 Công cụ, model, TUI | 11 công cụ chỉ đọc; 2 đầu nối model (tương thích OpenAI, Gemini); lái từng bước | Nhà cung cấp thứ ba; TUI toàn màn hình; ghi chú người lái chưa lưu để phát lại |
| 3 Sandbox | Đã chạy thật với `python:3.12-slim`: chặn mạng, ghi file hệ thống, quá RAM, quá tiến trình, lặp vô hạn | Chưa nối làm công cụ cho model. Đầu ra chỉ bị cắt SAU khi đã đọc hết vào bộ nhớ máy chủ: mã in cực nhiều có thể làm đầy RAM máy chủ trong thời gian cho phép, phải đọc theo luồng có trần trước khi dùng cho mã không tin cậy |
| 4 Ngữ cảnh | Kỹ năng theo loại ca, lọc bài học đã duyệt, nén | Màn hình duyệt bài học; mới có 1 kỹ năng riêng; nén chưa đo với model thật |
| 5 Nhiều agent | Hai agent khám phá tách quyền, phản biện chỉ được hạ ý | Chưa nối CLI, chưa có model phản biện, chưa so với một agent |
| 6 Chạy nền | Hàng việc, giữ việc có hạn, webhook cục bộ, quét | Chưa triển khai; webhook chỉ 127.0.0.1; worker dùng kịch bản cố định, không phải AI |
| 7 Đánh giá | 8 ca, cổng chặn, bản chuẩn | Chỉ là biến thể của một hồ sơ; mỗi ca chạy một lần |
| 8 Ghi, phát lại | Phát lại không mạng, so hai lượt, cây dấu vết ra JSON | Chế độ "đổi prompt, giữ kết quả công cụ"; chưa gửi dấu vết lên Datadog |

## Giới hạn quan trọng
- Bộ kiểm chứng kiểm nguồn và con số, **không kiểm được ý nghĩa**. Ba dòng tóm tắt do mã lập;
  câu của model chỉ là ghi chú.
- Dữ liệu mới thử trên một hồ sơ mô phỏng.
- Rào chắn ghi nằm trong mã; khi dùng thật cần thêm tài khoản MongoDB phân quyền.

## Mục tiêu: ảnh hưởng, đủ bằng chứng hay chưa, tìm bằng chứng thiếu

Chạy trên ca 2: `python -m agent.cli run --fixture agent/fixtures/ca2.json`

- `check_farm_recovery`, `find_data_gaps`, `reconcile_commands`: số đo đúng nhà màng và nút, khoảng thiếu, đối chiếu từng mã lệnh.
- Kết luận vận hành do **mã** suy ra, kèm lý do. Model không đổi được.
- `evidence_links.py`: xếp mức khớp exact / probable / ambiguous / not_found / unavailable; gắn và gỡ là
  mã ứng dụng, không phải công cụ của agent. Chưa có lệnh dòng lệnh hay giao diện để gắn.
- **Ngưỡng "đủ bằng chứng" là đề xuất, chưa được người hiểu vận hành duyệt.**
- Mới có hai hồ sơ mô phỏng (ca 2, ca 3). Ca 2 chưa xuất được lần chạy workflow nên là điểm mù.
- Phần ảnh hưởng mới dừng ở nhà màng, nút, lô được gán (`explicit_demo_fixture`) và thời gian số đo bị kẹt;
  không đánh giá được cây có bị hại hay không.

## Đọc trực tiếp MongoDB và Datadog

`run --store live --incident <mã> --env-file <file cấu hình> --log <đường dẫn>`

- Chỉ đọc: MongoDB chỉ qua `find`/`find_one` (chốt trong mã, chưa phải phân quyền ở cơ sở dữ liệu);
  Datadog chỉ GET. Nhật ký lượt chạy ghi ra file, không ghi database.
- Mặc định chỉ nhận MongoDB trên máy cục bộ. Chỉ chạy bằng luật; dữ liệu trực tiếp không gửi ra model ngoài.
- Tìm log ra 0 dòng được ghi là đọc chưa đủ, không kết luận là không có.
- Đã thử ngày 28/11/2026 trên EC2 với ca 3 và ca 2, từ thư mục tạm (chưa cài vào `/opt/smiot/agent`).

## Tìm bằng chứng bị giấu (ghép mã và model)

`python -m agent.hunt all` chạy ngoại tuyến. Thêm `--model <tên> --allow-external` để gọi model khi mã không tìm được.
Cần kho dữ liệu đã che `agent/corpus/kho.gz` (git bỏ qua).

- Mã tra chỗ đã biết trước; chỉ gọi model khi mã không có bằng chứng nào chắc hơn mức mơ hồ.
- Mã tìm được một phần thì model không được gọi, vì ngoài thực tế không biết đáp án đầy đủ.
- Ngày 28/11/2026, 6 bài trên 2 sự cố diễn tập: mã đúng 9/9 (không tính 1917 trace ca 2).
  Model chỉ được gọi cho bài trace ca 2 và không tìm thấy. Chưa có bài nào model tìm thêm được so với mã.
