# Bối cảnh dự án SMIOT Smart Farm (ghi lại cho Codex)

> QUYẾT ĐỊNH MỚI 30/11/2026: Người dùng yêu cầu chuyển toàn bộ runtime sang quan sát/phục hồi riêng trên cùng EC2, bỏ Datadog khỏi giao diện và luồng vận hành; đổi nhận diện trường sang UTH. Các quy định phía dưới về vai trò, API, metric và kiểm lại Datadog là LỊCH SỬ, không áp dụng cho hướng mới. Xem TASKS.md, PROCESS.md, PROGRESS.md và ACTIVITY_LOG.md. Không in khóa; giữ bằng chứng thật; không đảo các thay đổi chưa commit của người dùng. Runtime độc lập với web app là bắt buộc cho supervisor và ingest.

> Cập nhật 29/11/2026: phần “CHƯA làm” và trạng thái EC2 bên dưới là ảnh chụp cũ. W3 guard + agent điều tra đã triển khai và diễn tập live một lượt; xem `docs/W3_AGENTIC_LIVE.md` và `ACTIVITY_LOG.md`. Không coi mọi workflow khác đã tự phục hồi theo W3.

File này gom lại những gì đã thống nhất/ghi nhận qua nhiều phiên làm việc với Claude Code, để Codex (hay bất kỳ agent nào khác) đọc được mà không phải hỏi lại từ đầu. Đây là **ảnh chụp tại một thời điểm** — kiểm lại code/trạng thái thật trước khi coi là đúng tuyệt đối, đặc biệt các mục đã cũ vài ngày.

## Mục tiêu & ràng buộc chung
- Dự án thi MUGVN Hackathon (SMIOT Smart Farm, team Simpson). Mục tiêu: cho ban giám khảo thấy MongoDB và Datadog được dùng để giải bài toán thật, hệ thống chuyên nghiệp — không chỉ để thi.
- 3 ca chính: Ca 1 (báo offline sai), Ca 2 (Node 2 đứng số đo), Ca 3 (dừng `smiot.service`). Mỗi ca cần trả lời đủ: chuyện gì, phát hiện lúc nào, bằng chứng gốc, lô ảnh hưởng, vì sao hành động, dữ liệu chứng minh phục hồi.
- Chung kết: 29/11/2026 (hôm nay, theo lịch mới nhất đã biết — kiểm lại nếu nghi ngờ).
- Hạ tầng: một EC2 duy nhất (`i-00bf2d3591d3ee0a2`, region `ap-southeast-2`, profile `aws-moi`), không ALB/NAT. Giữ nguyên instance ID và tên metric/tag Datadog. Mọi thay đổi trên EC2 phải có bước bảo vệ (sao lưu) và kiểm lại Datadog sau đó. Luôn hỏi người dùng trước khi sửa/restart/triển khai lên EC2 thật.
- Dữ liệu là synthetic (mô phỏng), không kết luận là phần cứng thật.

## Chia vai trên trang `/incident`
- **Datadog** = điều tra (phát hiện, nguyên nhân, workflow, log, trace).
- **MongoDB** = tác động (lô ảnh hưởng, khoảng thiếu dữ liệu, đề xuất bị chặn).
- **App** = điều hướng: tóm tắt ngắn + link sang Datadog, mỗi ca một thẻ.
- Không để app "tranh công" Datadog. Mỗi khối dữ liệu phải có nhãn nguồn rõ ("MongoDB" hoặc "Datadog →").

## Giọng văn hồ sơ nộp (docs/submission/01–05)
- Không viết câu tự phê bình hay nêu lỗi nhóm; giữ đúng sự thật nhưng trung tính.
- Thiếu bằng chứng → "đang bổ sung" (không viết "chưa có"/"thiếu"/"mâu thuẫn").
- Ngoài phạm vi → "nằm ngoài phạm vi hiện tại" (không viết "không làm được").
- SLO chưa đủ 7 ngày → viết đúng vậy, không viết "đã đạt"/"không đạt".
- Mô tả trạng thái kỹ thuật khách quan trong code (ví dụ "không có đường đặt `closed`") là được, không phải tự phê bình.

## Datadog — chỉ đọc qua EC2/SSM
- **Không dùng MCP Datadog trên máy local** — nó trỏ sai tổ chức, dữ liệu sai hoàn toàn (từng báo 6 monitor "No Data" sai, thực tế EC2 đọc được 19 monitor đúng).
- Mọi thao tác đọc Datadog phải chạy **trên EC2 qua SSM** (dùng khoá có sẵn trong `/etc/smiot/app.env`, chỉ GET, không in khoá ra ngoài).

## Agent điều tra (`agent/`) — trạng thái tính đến 29/11/2026
- Đã cài vào `/opt/smiot/agent` trên EC2 (28/11). Chạy dòng lệnh; ghi log vào `/var/lib/smiot-agent/runs`.
- Trên web: pha 4 "Agent điều tra" đã lên thật cho MỌI hồ sơ (`pages/incident.py` → `agent/web_live.py`), có nút cho AI tìm bằng chứng thiếu, duyệt ghi vào `incident_evidence_links`.
- AI dùng model `gpt-5.6-terra` qua relay ShopAIKey (`https://api.shopaikey.com/v1`). Khoá đặt ở `/etc/smiot/ai.key` (root:smiot 640) — **người dùng tự đặt, agent không được chép/in khoá này**. Nút gọi AI chỉ hiện khi đọc được file khoá.
- AI tìm bằng chứng: chính xác thật nhưng không vượt code viết sẵn (test: code 9/9, AI riêng 5–6/9). Không được nói AI "giỏi hơn" code viết sẵn.
- 29/11: mở rộng thêm **Mức 4 — chẩn đoán nguyên nhân + đề xuất phục hồi** (`agent/recover_agent.py`), xây trên bộ phục hồi `scripts/aws/recovery/smiot_recover.py` (28/28 unit test + 23/23 test Linux-Docker đạt). Nguyên tắc an toàn cốt lõi:
  - AI chỉ được chọn 1 nhãn trong danh sách cố định (`CAUSE_CATALOG`), không tự bịa.
  - CODE (không phải AI) quyết nhãn đó có "an toàn để thử phục hồi" hay không (`AUTO_SAFE_CAUSES`).
  - Thực thi luôn qua `smiot_recover.execute()` đã test kỹ, giữ mọi cổng an toàn cũ (dấu hiệu cấm, phụ thuộc, hạn mức thử, RAM, inode...) — AI sai nhãn cũng không vượt qua được.
  - Người luôn là người quyết định cuối, kể cả khi AI khuyên không nên thử.
  - AI thật test cho thấy hay chọn nhãn sai/quá dè dặt (ví dụ nhầm "RAM thấp" thành "stopped") — hạn chế đã biết, CHƯA sửa.
  - Đã gắn UI "Chẩn đoán nguyên nhân (thử nghiệm)" vào đúng pha 4, dùng dữ liệu **đóng băng** (ảnh chụp RAM/đĩa thật từ EC2 sáng 29/11, không nối trực tiếp máy đang chạy), đã verify trên bản xem trước local (port 8091).
  - **CHƯA làm**: chưa đưa gì (script hay AI) lên EC2 thật; UI mới chỉ chẩn đoán, chưa có nút "duyệt rồi thực thi" nối tới `execute()`; chưa trích `diagnostics` từ kết quả SSM lưu vào MongoDB; chưa đóng lại việc sửa Terraform workflow Datadog (ước tính là KHÔNG cần sửa, vì Workflow chỉ gọi SSM document theo tên).

## Những điểm kỹ thuật/vận hành cần biết (ngày ghi: 28/11/2026, kiểm lại trước khi dùng)
- `smiot-backup.service` từng thất bại 4 đêm liên tiếp (25–28/11), lỗi "Telemetry changed during export". Chưa rõ đã hết chưa.
- `smiot-external-probe.timer` từng dừng từ 15/11 dù vẫn `enabled`; chưa rõ ai dừng/đã bật lại chưa.
- Sao lưu MongoDB gần nhất trên S3 (lúc ghi): `backups/20261108T022002Z.tar.gz`. EBS snapshot gần nhất: `snap-071a30a714d37e588` (13/11). Không có DLM.
- `/var/log` từng ~7.4GB (journal 2.8GB, mongod.log 2.3GB không logrotate, syslog ~2.1GB) — có thể đã khác.
- Terraform `infra/datadog-workflows` để `ignore_changes` trên spec W3, nên `specs/w3.json` trong repo có thể lệch với workflow đang chạy thật trên Datadog.

## Quy tắc làm việc đã thống nhất (áp dụng cho mọi agent, không riêng Claude)
1. Luôn build + test ở local trước (unit test, hoặc Docker sandbox `--network none`) trước khi bàn đến việc đụng EC2/Datadog thật.
2. Không tự quyết định triển khai lên production trong ngày thi — luôn hỏi và chờ xác nhận.
3. Không dùng MCP Datadog local; đọc Datadog chỉ qua EC2/SSM.
4. Không chép/in các khoá bí mật (`/etc/smiot/ai.key`, `app.env`...).
5. Giọng văn tài liệu nộp: trung tính, không tự phê bình (xem mục "Giọng văn" trên).
6. Mọi lần sửa trên EC2 phải sao lưu trước và kiểm (`healthz`, vẽ trọn trang) sau khi áp.

---
*File này được soạn lại từ trí nhớ dài hạn của Claude Code cho dự án (lưu tại `~/.claude/projects/.../memory/`) để Codex có cùng bối cảnh. Nếu cập nhật trí nhớ ở phía Claude, nhớ đồng bộ lại file này.*
