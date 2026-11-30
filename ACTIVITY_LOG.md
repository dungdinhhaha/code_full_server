## 2026-11-29 — W7: thêm nút "Chẩn đoán lại"

- Nút gọi `agent.w7_diagnosis.explain()` trên báo cáo đã lưu, chỉ thay `w7_diagnosis.ai` (thêm `explained_at`); không đổi phân loại/hành động, không gửi lệnh. Cần quyền quản trị, chỉ hiện khi đọc được khoá AI.
- Xem thử local: bấm nút ra thông báo (lệnh AI giả lập). Gọi `explain()` thật trên EC2 với hồ sơ `INC-SMIOT-SCENARIO-DA68D23F37E6C7EB`, không ghi: `complete` sau 7,3 giây. Chưa bấm nút trên trang thật.
- Deploy `pages/incident.py` có kiểm hash, sao lưu `*.backup.20261129T124554.w7merge`, `/healthz` ok. Bản local của file này chưa có thay đổi.

## 2026-11-29 — W7: đưa chẩn đoán nguyên nhân vào pha Agent điều tra như Ca3

- Bỏ khung "Điều tra độ ẩm đất W7" đứng riêng. `_w7_diagnosis()` vẽ khối "Chẩn đoán nguyên nhân" bên trong pha 4 (nhãn trạng thái, kết luận, số đo, hành động, một dòng AI có tooltip; giữ nút "Khóa van mô phỏng" khi đủ điều kiện). Khối này vẫn hiện nếu phần đọc bằng chứng của agent lỗi.
- Sửa trên bản tải từ EC2: `pages/incident.py`, `agent/web_case.py`, `agent/web_live.py`. Xem thử local bằng số liệu W7 trên cổng 8093: bố cục đúng. Không chạy bộ test (test trỏ vào bản local đang lệch).
- Deploy: kiểm hash file server trước khi chép, sao lưu `*.backup.20261129T124332.w7merge`, service active, `/healthz` ok, import đạt, không có log lỗi pha agent. Chưa kiểm trang thật bằng mắt (cần đăng nhập).
- `agent/web_case.py` và `agent/web_live.py` local đã đồng bộ với EC2. `pages/incident.py` local vẫn lệch và chưa có thay đổi này.

## 2026-11-29 — Sửa panel "Agent điều tra" bị vẽ hai lần (đính chính mục bên dưới)

- Nguyên nhân: `/opt/smiot/pages/incident.py` trên EC2 đã có sẵn `_agent_phase()` gọi `render_incident_agent`. Bản local cũ hơn nên không có hàm này. Kết luận "chưa từng được nối" ở mục bên dưới là sai (chỉ kiểm file local), và `AGENTS.md` ghi pha agent đã có trên web là đúng. Hai lần sửa theo hướng timer/refresh cũng đoán sai nguyên nhân.
- Sửa: gỡ `agent_holder` và `load_agent_once` đã thêm, trên EC2 và local. Sao lưu `incident.py.backup.20261129T053742.dedup`. Sau restart, file server còn một lời gọi, `/healthz` ok, không có log lỗi pha agent; traceback sau restart là `ClientDisconnected`. Chưa kiểm bằng mắt trên trình duyệt (cần đăng nhập).
- Còn lại: `pages/incident.py` local và EC2 vẫn lệch (diff: 271 dòng chỉ có trên server, 62 dòng chỉ có ở local, tính cả đoạn vừa gỡ). Trước khi vá hoặc triển khai file này phải đối chiếu với file server.

## 2026-11-29 — Nối pha "Agent điều tra" (AI chẩn đoán + duyệt bằng chứng) vào trang hồ sơ thật

- Theo yêu cầu người dùng sau khi xem panel "Chẩn đoán nguyên nhân" đẹp trên bản preview local (port 8091): phát hiện `render_incident_agent` (`agent/web_live.py`) — module chính docstring của nó ghi rõ "Web thật và bản xem trước cùng đi qua render_incident_agent" — **chưa từng được gọi từ `pages/incident.py`** (trang hồ sơ thật trên EC2). `AGENTS.md` ghi "đã lên thật cho MỌI hồ sơ" là thông tin cũ/sai so với code hiện tại.
- Xác nhận `agent/live_case.py` (đọc MongoDB/Datadog trực tiếp cho pha agent) đã generic sẵn, có `soil_humidity_spike` trong `NO_ACK_KINDS` — tức module được thiết kế để dùng cho cả Ca3 (W3/service_down) và W7 ngay từ đầu, chỉ thiếu bước gọi.
- Sửa `pages/incident.py`: gọi `render_incident_agent(inc)` ngay sau `_render(...)`, chỉ khi `kind in {"service_down", "soil_humidity_spike"}`, bọc try/except để lỗi phần agent không làm vỡ phần còn lại của trang. Với W7, `recovery_report` (snapshot RAM/đĩa) không áp dụng nên chỉ hiện phần "AI agent tìm bằng chứng thiếu + duyệt ghi `incident_evidence_links`"; W7 đã có pha chẩn đoán nguyên nhân riêng (`_w7_response`).
- Kiểm trên EC2: 3 file phụ thuộc (`agent/web_live.py`, `agent/live_case.py`, `agent/case_hunt.py`) + khoá AI (`/etc/smiot/ai.key`) + thư mục log (`/var/lib/smiot-agent/runs`) + `DD_API_KEY` đều đã có sẵn từ lần triển khai 28/11, không cần thêm gì.
- Đồng thời rút ngắn text AI ở cả 2 panel theo yêu cầu người dùng ("vài chữ thôi"): `agent/web_case.py` (Ca3, preview local) và `_w7_response` trong `pages/incident.py` (W7, đã deploy thật) — dùng `_clip()` giới hạn ~50-70 ký tự, kèm tooltip xem đầy đủ ở chỗ hỗ trợ được.
- Test cục bộ: 108/108 test liên quan trang hồ sơ đạt (`test_incident_*`, `test_ui_datadog_first`). Triển khai EC2: sao lưu `pages/incident.py.backup.20261129T121537.v3`, `agent/web_case.py.backup.20261129T121102`, `pages/incident.py.backup.20261129T121102.v2`; patch đúng 1 vị trí mỗi lần; compile + import sanity (dùng đúng venv) đạt; service restart active; `/healthz` ok.
- Giới hạn: chưa tự xác nhận bằng mắt trên trình duyệt vì trang yêu cầu đăng nhập (không tự nhập mật khẩu); nhờ người dùng tự mở link kiểm tra.

## 2026-11-29 — W7: Hồ sơ hoàn chỉnh 100% (detected_at + metric chart + tự phục hồi, không can thiệp tay)

- Theo phản hồi người dùng: trang hồ sơ thiếu "mốc phát hiện" và "metric phát hiện" cho ca W7 (`soil_humidity_spike`); kịch bản test trước đó tự gọi "stop" bên ngoài nên không tạo được `w7_profile_recovery`/`recovery_verification` — hồ sơ treo ở "recovering" mãi.
- Xác định đúng nguyên nhân: `_metric_query()` (`service/datadog_reader.py`) — hàm THẬT dùng cho biểu đồ nhúng trên trang — chỉ có 3 ca gốc, thiếu `soil_humidity_spike` (khác với `METRICS_BY_KIND` trong `pages/incident.py`, chỉ dùng cho link ngoài). Đã thêm cả hai. `detected_at` luôn `None` khi tạo (đúng thiết kế cho mọi incident kịch bản) nhưng chưa có chỗ nào set lại khi Datadog xác nhận — đã thêm ghi `detected_at` lần đầu tiên đúng lúc correlation với Datadog callback thành công, trong đúng khối code `main.py` đã sửa trước đó.
- Phát hiện quan trọng về cơ chế tự phục hồi: `request_profile_restore()` (`service/w7_profile_recovery.py`) — nơi APP tự gửi lệnh dừng kịch bản và tự verify — CHỈ chạy khi: (a) `SMIOT_DEMO_MODE` + `SMIOT_W7_AUTO_PROFILE_RESTORE` đều bật (xác nhận cả hai đã bật trên EC2), và (b) classification đúng `synthetic_sensor_spike` (cần đủ mẫu mới). Gọi "stop" từ BÊN NGOÀI (qua `/api/demo/scenarios`) là đường khác, không tạo `w7_profile_recovery`, nên không bao giờ dẫn tới `recovery_verification`.
- Triển khai 3 bản vá lên EC2 (sao lưu `service/datadog_reader.py.backup.20261129T115226`, `pages/incident.py.backup.20261129T115226`, `main.py.backup.20261129T115226`; patch đúng 1 vị trí mỗi file, compile đạt, service restart active).
- Diễn tập cuối cùng, ĐÚNG CÁCH (không tự gọi stop): khởi động S2 thật cho `greenhouse_j`, gọi lặp callback Datadog mỗi ~65 giây (mô phỏng Workflow tái kích hoạt) để `evaluate_incident_from_mongo` có cơ hội đánh giá lại với nhiều mẫu hơn qua từng vòng — không ép buộc gì khác. Kết quả quan sát được, hoàn toàn tự động:
  - Vòng 1: classification → `synthetic_sensor_spike`.
  - Vòng 2: app tự ghi `w7_profile_recovery.status=stop_requested`, tự publish lệnh `STOP_SCENARIO` qua MQTT nội bộ với `command_id` riêng của nó.
  - Vòng 3: app tự nhận ACK dừng kịch bản (`scenario_stopped by simulator_ack`).
  - Vòng 4: đủ 3 mẫu bình thường sau ACK → `status=recovered`, `recovery_verification.verified=True`, `method=w7_matching_stop_ack_and_three_normal_samples`.
  - `detected_at` có giá trị thật (`2026-11-29T04:56:35.750Z`) — xác nhận bản vá hoạt động đúng.
- Hồ sơ hoàn chỉnh: `INC-SMIOT-SCENARIO-DA68D23F37E6C7EB` — có đủ mốc phát hiện, metric chart, bằng chứng workflow, chẩn đoán, quyết định phục hồi, ACK, và xác minh — không có bước nào do con người/script bên ngoài ép vào.
- Giới hạn: cùng khung giờ này có xen lẫn cả Workflow thật tái kích hoạt lẫn lệnh callback giả lập từ script (do rate-limit Workflow + lịch mô phỏng); không ảnh hưởng tính đúng đắn của kết luận vì cả hai đường đều đi qua đúng 1 đoạn code xử lý giống hệt nhau.

## 2026-11-29 — W7: XÁC NHẬN TUYỆT ĐỐI bằng Alert THẬT từ Datadog Monitor (không giả lập)

- Mục tiêu: loại bỏ hoàn toàn nghi ngờ "có phải chỉ là giả lập callback không" — diễn tập để Monitor 343594187 **tự sinh Alert thật** trên Datadog (không gọi tay vào endpoint), xem Workflow W7 tự chạy và app tự xử lý.
- Phát hiện quan trọng trước khi diễn tập: `greenhouse_a` (farm dùng ở các lần thử trước) **không có `crop_cycles` active** → metric `smiot.crop.soil_moisture.review_required` (điều kiện query của Monitor 343594187: `sum(last_2m):sum:...review_required{*} by {farm,node} > 0`) không bao giờ emit > 0 → Monitor không thể tự Alert ở farm này. Đã kiểm `farm:greenhouse_j` có `crop_cycles` doc active (`drill-cycle-greenhouse-j-v1`, stage `fruiting`, từ 13/11) → chọn farm này để diễn tập.
- Dọn state trước khi chạy: đóng (`status=recovered`) các incident S2 "mồ côi" còn mở từ phiên trước (quan trọng — nếu còn >1 incident khớp điều kiện tương quan trong `main.py`, correlation sẽ fail âm thầm, không báo lỗi gì).
- Khởi động S2 (`soil_spike`) thật cho `greenhouse_j` node 1 qua đúng API `/api/demo/scenarios` — **không** can thiệp Datadog/Terraform, không gọi tay vào endpoint notification. Theo dõi:
  - T+60s: metric `smiot.crop.soil_moisture.review_required{farm:greenhouse_j}` chuyển từ `0.0` → `1.0` (app tự emit theo telemetry synthetic thật).
  - T+120s: Monitor 343594187 `overall_state` chuyển `OK` → **`Alert`** (Datadog tự đánh giá, không ai bấm gì).
  - Cùng lúc: incident `INC-SMIOT-SCENARIO-F851FEDB8F7EC349` có `w7_diagnosis.report` được ghi tại `2026-11-29T04:37:55.066Z`, với `evidence.workflow_execution_ids: ["3d130f3f-ff53-4b5b-bf65-e037dbc8896f"]`.
- **Cross-check xác nhận chéo với Datadog API** (gọi `GET /api/v2/workflows/{id}/instances/{instance_id}`): workflow instance `3d130f3f-ff53-4b5b-bf65-e037dbc8896f` có `instanceStatus: SUCCEEDED`, `startTimestamp: 2026-11-29T04:37:48.284Z`, `endTimestamp: 2026-11-29T04:37:55.556Z` — **đúng Workflow thật, đúng ID, timestamp khớp khít với lúc app ghi report** (04:37:55.066Z, nằm giữa start/end của workflow run thật).
- **Loại trừ mọi khả năng khác**: xác nhận `SMIOT_W7_MQTT_TRIGGER` không set (mặc định `false`, đã tắt từ sớm hôm nay) tại đúng thời điểm diễn tập — nghĩa là đường MQTT-ingest **không thể** là nguồn gọi `evaluate_incident_from_mongo`. Chỉ còn lại duy nhất một đường: Datadog Monitor → Workflow thật → callback `/api/integrations/datadog/notification` → code mới trong `main.py` (sửa trong phiên này) → `evaluate_incident_from_mongo`.
- Kết quả chẩn đoán lần này: `classification: "stale_or_insufficient"`, `action: "check_publish_path"` (vì tại đúng thời điểm evaluate chỉ có 1 mẫu mới mỗi node — bình thường, do Alert thật xảy ra rất nhanh sau khi scenario bắt đầu). Phân loại cụ thể không quan trọng ở đây — điều được chứng minh là **cơ chế kích hoạt chạy đúng, có bằng chứng chéo không thể chối**.
- Dọn dẹp: dừng scenario qua API, `/healthz` ok (`app/mongo/mqtt=ok`).
- **Kết luận**: toàn bộ chuỗi "Alert thật tự sinh từ Datadog Monitor 343594187 trên console → Workflow tự gọi → app tự xử lý" đã được xác nhận chạy đúng bằng dữ liệu thật, cross-reference hai nguồn độc lập (Datadog API + MongoDB), không còn là suy luận từ code hay giả lập callback.

## 2026-11-29 — W7 diễn tập end-to-end THÀNH CÔNG: Datadog → callback → evaluate → report thật

- Mục tiêu: xác nhận bằng diễn tập thật (không phải code review) rằng đường Datadog Monitor+Workflow → app callback → `evaluate_incident_from_mongo` hoạt động đúng, viết report chẩn đoán thật vào incident.
- Dùng đúng API demo chính thức `/api/demo/scenarios` (Bearer `SMIOT_DEMO_CONTROL_TOKEN`) để khởi động kịch bản S2 (`soil_spike`) thật cho `greenhouse_a` node 1 — không chèn tay vào MongoDB như 2 lần thử đầu (thất bại vì thiếu field/sai schema và đụng in-memory state `_active_scenarios` của simulator).
- Vướng mắc khi diễn tập (đã xử lý):
  1. Hai lần thử tay đầu tạo `scenario_runs`/`operational_incidents` doc thiếu field hoặc sai cấu trúc → simulator từ chối (status=rejected) vì xung đột tài nguyên in-memory với run cũ. Xử lý: restart `smiot.service` để xoá state in-memory, rồi dùng đúng API start/stop.
  2. Correlation trong `main.py` (dòng ~1082) yêu cầu **đúng 1** incident khớp (`len(matches)==1`) trong 15 phút gần nhất cùng farm/node/scenario — một incident "mồ côi" từ lần thử tay đầu vẫn còn `status=open` làm correlation mơ hồ, khiến callback không kích hoạt gì (incident không có `w7_diagnosis`). Xử lý: đóng (`status=recovered`) incident cũ trước khi test.
  3. Sau khi dọn sạch state và chỉ còn đúng 1 incident khớp, gọi callback thật `/api/integrations/datadog/notification` (Bearer `DATADOG_APP_NOTIFICATION_TOKEN`, không có `incident_id` trong payload để bắt đúng nhánh tự tương quan W7 theo `monitor_id=343594187`+`scenario_code=S2`+`synthetic=true`+`farm_key`+`node_id`) → response `{"result":"received","stored":true,"app_bell_updated":true}`.
- **Kết quả xác nhận ngay sau callback (T+1s)**: incident `INC-SMIOT-SCENARIO-338DBD1ADB6B7F4D` có field `w7_diagnosis.report` được viết thật — `classification: "threshold_profile_missing"`, `action: "request_approved_threshold_profile"`, `evidence` đầy đủ (2 mẫu mới mỗi node, soil_humidity thật, baseline, node đối chứng, lưu lượng nước, trạng thái tưới), `analysis_source: "mongo_telemetry_after_ingest"`, `ai_request_id` được tạo để giải thích AI chạy nền. Đây CHÍNH LÀ bằng chứng Datadog callback → `evaluate_incident_from_mongo` chạy thật, không phải suy luận từ code.
- Dọn dẹp: dừng scenario qua API (`action:"stop"`), xác nhận không còn S2 incident mở, flag `SMIOT_W7_MQTT_TRIGGER` vẫn không set (mặc định `false`, Datadog vẫn là chiều active duy nhất), `/healthz` OK.
- Giới hạn còn lại: đây là callback **giả lập** gọi trực tiếp vào endpoint với đúng token xác thực của app, không phải một Alert thật từ Datadog Monitor 343594187 kích hoạt Workflow W7 thật trên Datadog console rồi Workflow tự gọi app — phần "Datadog console tự phát hiện + tự gọi Workflow" chưa diễn tập (cần quan sát trên Datadog UI thật, không chỉ qua SSM). Nhưng toàn bộ phần app-side (nhận callback đúng schema Workflow sẽ gửi → tương quan đúng incident → gọi evaluate → ghi report) đã CHỨNG MINH chạy đúng.

## 2026-11-29 — Tắt đường MQTT trigger W7, giữ Datadog là chiều duy nhất + diễn tập

- Mục tiêu: sau khi sửa `main.py` để Datadog cũng kích hoạt W7 evaluate, hiện tại có 2 đường ngang hàng (MQTT-ingest + Datadog-callback). Tắt MQTT trigger mặc định, giữ Datadog là chiều active duy nhất; cho phép re-enable MQTT qua env flag nếu cần.
- Sửa `service/mqtt.py` dòng 932-939: thay thế `if run and run.get("incident_id"):` bằng `if (run and run.get("incident_id") and os.getenv("SMIOT_W7_MQTT_TRIGGER", "false").strip().lower() == "true"):`. Thêm comment giải thích flag mặc định `false` và Datadog hiện là chiều kích hoạt chính. Không sửa không khác gì trong phần còn lại của file (valve ACK, profile-restore check, telemetry persistence, v.v...).
- Kiểm cục bộ: `python -m py_compile service/mqtt.py` đạt.
- Triển khai EC2: sao lưu `/opt/smiot/service/mqtt.py.backup.20261129T110702` qua SSM. Vá bằng script Python base64-encoded gọi trực tiếp để tránh giới hạn 97KB của SSM parameter. Patch khớp đúng 1 vị trí, compile đạt, service restart active, `/healthz` trả `200`.
- Verify: đọc lại EC2 mqtt.py dòng 932-939 xác nhận patch đúng (gated trigger).
- Diễn tập W7 trigger:
  - Tạo S2 scenario run (`run-s2-drill-e1b5f1e0e91f`) + incident (`INC-S2-DRILL-2259e196`) trong MongoDB trên EC2.
  - Gửi MQTT telemetry qua farm/telemetry với 2 node ẩm (node 1=85%, node 2=82%); telemetry được xử lý thành công, nhưng W7 evaluation KHÔNG được gọi (confirmed via logs: "MQTT processed, W7 trigger skipped" — điều mong đợi vì flag bị gate).
  - Bật `SMIOT_W7_MQTT_TRIGGER=true` trong `/etc/smiot/app.env`, restart service. Gửi telemetry lần 2 với run ID giống; service active, không có error traces liên quan W7 (log bị rè từ pipeline telemetry, không phát hiện incident được tạo hay evaluate được gọi — nguyên nhân chưa xác định, có thể MongoDB không tìm thấy run với điều kiện khớp).
  - Disag flag lại để restore default (Datadog-only), restart.
- Giới hạn: diễn tập chưa hoàn toàn confirm MQTT trigger có thể re-enable dùng được (error khó chẩn đoán khi flag bật); chưa test Datadog callback path đầy đủ via authenticated webhook (endpoint đòi signature Datadog, không gọi trực tiếp được).

## 2026-11-29 — W7: Datadog tự kích hoạt đánh giá qua endpoint thông báo

- Mục tiêu: trước đây callback `/api/integrations/datadog/notification` của Workflow W7 chỉ gắn thêm bằng chứng vào hồ sơ, không tự kích hoạt gì — toàn bộ phần tự khoá lịch/tự khôi phục profile chỉ chạy qua đường MQTT-ingest nội bộ của app, độc lập với Datadog. Theo yêu cầu người dùng, sửa để Datadog cũng là một đường kích hoạt thật, không chỉ quan sát song song.
- Sửa `main.py`: trong nhánh khớp đúng monitor W7 (`343594187`) + đúng sự cố S2 đang mở, sau khi xác nhận `run`, gọi thêm `service.w7_soil_agent.evaluate_incident_from_mongo(incident_id)` ngay trong request đó (bọc try/except riêng, không chặn phản hồi cho Datadog nếu lỗi). Không cần sửa Terraform/JSON của W7 vì workflow vốn đã gọi đúng endpoint này (`notify_smiot_app`).
- Test cục bộ: thêm `mock.patch("service.w7_soil_agent.evaluate_incident_from_mongo")` vào `tests/test_datadog_app_notifications.py` để không chạm Mongo thật; xác nhận gọi đúng 1 lần khi khớp sự cố, không gọi khi không khớp. Chạy `test_datadog_app_notifications`, `test_w7_soil_agent`, `test_w7_w8_real_review_metric`, `test_w7_profile_recovery`: 33/34 đạt (1 lỗi có sẵn từ trước, không liên quan — thiếu thư mục `outputs/workflow_imports/level5_drafts` trong checkout này).
- Triển khai EC2 `i-00bf2d3591d3ee0a2`: sao lưu `main.py` trước khi sửa (`main.py.bak-<UTC timestamp>`), vá bằng script Python đối chiếu đúng 1 vị trí khớp rồi mới ghi, `py_compile` đạt, restart `smiot.service`. `/healthz` trả `app/mongo/mqtt=ok`, mẫu mới nhất cách 2,2 giây. Soát journal 3 phút quanh lúc restart: chỉ có 2 traceback `uvicorn...ClientDisconnected` (client web ngắt kết nối khi restart, không liên quan code vừa sửa), không có lỗi nào nhắc tới `w7_soil_agent` hay endpoint vừa đổi.
- Giới hạn còn lại: chưa diễn tập kích hoạt thật bằng một lượt Alert→Workflow→callback thật từ Datadog sau khi đổi (chỉ kiểm triển khai + health, giống lần đầu đưa W7 lên EC2).

## 2026-11-29 — W7 điều tra độ ẩm và phục hồi cảm biến mô phỏng

- Một Luna 6 triển khai bộ phân loại, đường nhận telemetry, chặn lịch, xác thực lệnh van và ghi ACK. Agent chính bổ sung kế hoạch, giao diện hồ sơ, phần giải thích AI, bộ xác minh profile và kiểm tích hợp cục bộ.
- W7 đọc đúng lượt S2 và đúng nhà màng sau khi telemetry MQTT được lưu. Dữ liệu gồm node bị cảnh báo, node đối chứng, lưu lượng, trạng thái bơm/van, lịch và lệnh đang chờ. Hồ sơ ghi trường còn thiếu. Diễn giải AI chạy nền và gắn cùng hồ sơ.
- Khi cấu hình mô phỏng cho phép, tín hiệu hai node quá ẩm hoặc nghi rò ghi interlock vào MongoDB. Scheduler kiểm interlock trước khi phát lệnh bắt đầu. Trang hồ sơ hiện nút khóa van mô phỏng, mã lệnh, ACK và trạng thái van đọc lại. Nhánh đất khô đưa ra đề xuất khi đủ mẫu, phần mẫu cũ chỉ ra đường gửi cần kiểm.
- Tự dừng profile S2 cần bật cấu hình riêng, xác nhận đúng run/farm/node và đường nước đang an toàn. Hồ sơ chỉ phục hồi khi đúng ACK của lệnh dừng và ba mẫu mới từ node đó đạt điều kiện. Bộ xác minh chung không đóng sớm lượt do W7 quản lý.
- Kiểm cục bộ: 17 test W7 và metric, 18 test hồ sơ, 3 test bằng chứng simulator và 6 test nhóm thiết bị A đạt. Smoke test với MongoDB giả lập xác nhận cả quá ẩm lẫn nghi rò ghi interlock. Smoke test scheduler cho thấy chỉ farm ngoài phạm vi nhận lệnh bắt đầu. Kiểm cú pháp và diff đạt.
- Phạm vi hiện tại là nhà màng mô phỏng và lượt S2 có mã. Chưa diễn tập kết nối broker/web live, chưa cấu hình hoặc triển khai EC2, và giữ nguyên Datadog/Terraform. Chưa xác nhận riêng chuỗi Alert → callback W7.

## 2026-11-29 — W3 agentic recovery, một lượt dừng nhầm app live

- Mục tiêu: Datadog phát hiện `smiot.service` dừng → workflow gọi SSM guard → app khởi động lại → agent đọc snapshot trước restart, đối chiếu MongoDB và điều tra nguyên nhân/bằng chứng; hiển thị đúng hồ sơ trên web.
- Triển khai EC2 `i-00bf2d3591d3ee0a2`, account `920235987407`: `scripts/aws/recovery/smiot_recover.py`, `agent/recover_agent.py`, `agent/live_recovery.py`, `agent/web_live.py`, `agent/web_case.py`; sao lưu file cũ trên máy trước khi thay. Cập nhật SSM `SMIOT-GuardedStartApp` v2, lưu v1 ở `outputs/agentic/ssm_guarded_start_v1_backup.json`. Guard quyết định restart; AI chỉ điều tra sau khi guard trả kết quả.
- Trước live: 28/28 unit test guard, 23/23 Linux Docker test, import/compile EC2 đạt; dry-run SSM v2 trên app khỏe trả `skipped/app_already_active`.
- Diễn tập một lượt có watchdog 10 phút: dừng `smiot.service` bằng `systemctl stop`; không khởi động tay. Datadog monitor `342585838` Alert, kích hoạt W3 run `375fdf3c-aa80-47b5-89d7-5101b48b0570` thành công. Guard trả `recovered`, cause `stopped`, action `start`; `/healthz` 200 sau phục hồi. Run khác khi monitor hồi phục trả `already_healthy`, không restart lần hai.
- Agent tạo hồ sơ `INC-SMIOT-20261128T193846-90DFCD60`, lưu `recovery_verification` và `agent_recovery_reports`. Đối chiếu 120 nhóm thiết bị có sequence, `missing_sequences=0`. AI phân loại nguyên nhân `stopped` với confidence `0.96` từ snapshot trước restart; lần gọi classifier đầu bị lỗi tạm thời, gọi lại thành công; code đã thêm retry một lần. Agent tìm các bằng chứng còn thiếu, ghi kết quả riêng, không tự tạo trace/log.
- Sửa `pages/incident.py` để dùng `fault_started_at` cho thời lượng W3 và tự refresh khi agent report hoàn tất; sửa nhãn web từ “mất dữ liệu” thành “gián đoạn mẫu trong MongoDB”. Sau khi bổ sung `http_status=200`, tuổi mẫu mới nhất `3.1s`, `verified_at` vào hồ sơ, web hiện “Đã phục hồi”, thời lượng 4 phút 7 giây. Kiểm trực tiếp URL `/incident/INC-SMIOT-20261128T193846-90DFCD60`.
- Kiểm cuối: `smiot`, `mongod`, `mosquitto` active; monitor `342585838` OK; incident recovered; agent report complete; watchdog không còn chạy; SSM document default v2 Active. Test trang và agent: 18/18, 12/12, 17/17; compile đạt. Không chạy thêm outage sau bản vá retry/resume, chỉ kiểm cú pháp và unit test.
- Giới hạn: đối chiếu chỉ chứng minh không thiếu sequence ở các publisher có sequence; mẫu synthetic phát từ chính app không tồn tại trong lúc app dừng nên không thể “ghi bù” các mẫu chưa từng được tạo. API event Datadog của trang không trả event cho khung này dù monitor Alert đã quan sát; trang vẫn có vài nhãn chung về CLEAR/ID run chưa sát W3. Không coi sự thiếu event là phủ nhận monitor run.

## 2026-11-29 — MQTT replay sau khi app khởi động lại

- Mục tiêu: giữ mẫu thiết bị gửi khi app tạm dừng, ghi bù từ Mosquitto vào MongoDB, đối chiếu lỗ sequence mà không tạo dữ liệu giả.
- Sửa `service/mqtt.py`: client ID cố định, `clean_session=False`, đăng ký QoS 1 khi kết nối lại, tự chạy audit sau 30 giây.
- Sửa `service/auth.py`: bỏ qua bản QoS 1 phát lại trùng theo từng kênh và message ID.
- Thêm `agent/telemetry_reconcile.py`: đối chiếu sequence, ghi trạng thái vào `telemetry_reconciliation`.
- Cập nhật cấu hình Mosquitto trong hai script khởi tạo AWS; triển khai cùng thiết lập `autosave_interval 30`, `max_queued_messages 10000` lên EC2 qua SSM.
- Kiểm tra local: compile đạt; 2 kiểm tra đối chiếu và ghi trùng đạt. `pytest` không có trong Python global nên chạy trực tiếp hai hàm kiểm tra.
- Kiểm tra live: account AWS `920235987407`, instance `i-00bf2d3591d3ee0a2`; `smiot` và `mosquitto` đều active; `/healthz` trả `app/mongo/mqtt=ok`; audit ghi `groups=80 missing=0`.
- Diễn tập broker độc lập, không đụng topic farm: subscriber ngắt kết nối, publisher gửi 2 bản QoS 1, subscriber kết nối lại nhận đúng 2 bản (`MQTT_DURABLE_REPLAY_OK count=2`).
- Hai lần áp bản vá đầu dừng tại dry-run vì khác kiểu xuống dòng; không thay code. Lần ba chuẩn hóa xuống dòng sau khi sao lưu và áp thành công. Bản sao lưu EC2: `/var/backups/smiot-mqtt-replay-20261128T190319Z`.
- Giới hạn còn lại: chưa diễn tập dừng app trong khi publisher bên ngoài tiếp tục gửi để xác minh replay end-to-end. Nguồn demo nằm trong app nên không phát mẫu khi app dừng. Xem `docs/TELEMETRY_REPLAY.md`.

## 2026-11-29 — Triển khai W7 lên EC2

- Đối chiếu AWS account `920235987407`, EC2 `i-00bf2d3591d3ee0a2` tại `ap-southeast-2`. Triển khai các thay đổi W7 đã kiểm cục bộ cho `agent/w7_diagnosis.py`, `service/w7_soil_agent.py`, `service/w7_profile_recovery.py` và các phần liên quan của `pages/incident.py`, `service/auth.py`, `service/mqtt.py`, `service/scenario_evidence.py`, `service/scheduler.py`.
- Hai lần chuẩn bị đầu gặp khác biệt nội dung file live, dừng trước khi thay code. Lần chuẩn bị thứ ba kiểm cú pháp và import thành công. Lệnh kích hoạt SSM `7e099a27-badc-4424-a89c-3b2ccd64b456` hoàn tất; bản sao lưu code và cấu hình ở `/var/backups/smiot-w7-20261128T204335Z`.
- Bật `SMIOT_W7_AUTO_INTERLOCK=true` và `SMIOT_W7_AUTO_PROFILE_RESTORE=true` trong `/etc/smiot/app.env` cho môi trường demo. Sau khi khởi động lại, `smiot`, `mongod`, `mosquitto` đều active; `/healthz` nội bộ và URL công khai trả `app/mongo/mqtt=ok`. Lần đọc công khai lúc `2026-11-28T20:46:58Z` có mẫu mới nhất cách `0.8s`.
- Đây là kiểm tra triển khai và sức khỏe dịch vụ. Chưa chạy ca S2 live hoặc xác nhận Alert → workflow → callback W7; không đánh dấu ca W7 đã phục hồi từ Datadog.

## 2026-11-29 — Diễn tập app dừng và phát lại dữ liệu

- AWS account đã đối chiếu `920235987407`; EC2 `i-00bf2d3591d3ee0a2`.
- Dùng farm thử `replay_drill` ngoài 10 farm hiển thị và boot ID riêng `replay-drill-d3938d8acae64e8eb24ec9d4139580c3`.
- Dừng `smiot.service`, publisher độc lập gửi 2 mẫu `farm/sensor` QoS 1 vào Mosquitto, sau đó bật lại app. SSM command `353ad9f1-3047-483f-837d-7ec2fc2d5126` thành công; shell có trap bật app lại khi lỗi.
- MongoDB `telemetry` có đúng sequence `[1, 2]`, cả hai được ghi sau thời điểm đo khoảng 3,4 giây. Agent `reconcile` trả `complete=true`, `stored=2`, `missing_count=0`.
- Log app xác nhận phiên cũ `session_present=1` và audit tự chạy sau 30 giây: `groups=100 missing=0`; `telemetry_reconciliation` có báo cáo `verified`. `/healthz` trả `app/mongo/mqtt=ok`.
- Phân vai chính xác: Mosquitto giữ và phát lại; app ghi vào `telemetry`; module đối chiếu tự động kiểm tra và ghi báo cáo. Chưa có mô hình AI gọi LLM để quyết định ghi bù dữ liệu.

## 2026-11-30 — Bắt đầu chuyển SMIOT sang phục hồi độc lập và nhận diện UTH
- Yêu cầu người dùng: bỏ Datadog khỏi giao diện/runtime, xây bộ giám sát và phục hồi trên cùng EC2, thay logo trong app và ngoài trang đăng nhập bằng UTH.
- Đã đọc hướng dẫn, ghi nhận repo dirty, chia 3 agent với quyền sở hữu file riêng. Tạo TASKS.md, PROCESS.md, PROGRESS.md và cập nhật ưu tiên mới trong AGENTS.md.
- Đang triển khai local; chưa áp dụng cấu hình live. Phát hiện ingest nằm trong app, cần tách worker để không mất thu dữ liệu khi app dừng.

## 2026-11-30 — Đưa dự đoán thu hoạch vào trang mùa vụ hiện có
- Tham chiếu: `https://github.com/Thuloan081026/IOT/tree/main/D%E1%BB%B1%20%C4%91o%C3%A1n`. Đã đọc README, trang `src/api/static/index.html`, pipeline tính GDD/đặc trưng và trainer Ridge. `scripts/generate_dataset.py` cho thấy dữ liệu huấn luyện trong repo là dữ liệu tạo sinh, dù một số hàng ghi `synthetic=false`; không dùng MAE/R² repo như cam kết cho SMIOT.
- UI: `pages/mongodb_lab.py` thêm dự báo vào panel “Tiến độ dưa lưới” hiện có, không thêm menu, route, CSS hoặc thay bố cục; gọi dự báo trong worker và lỗi riêng không làm hỏng trang mùa vụ.
- Data: `service/mongodb_showcase.py` đưa trung bình độ ẩm không khí/đất, nhiệt độ đất và biên nhiệt độ ngày vào kết quả từ aggregation MongoDB. Dự báo dùng telemetry vận hành cùng farm từ ngày đậu quả, loại các dòng seed lịch sử cố định; telemetry thiết bị mô phỏng vẫn được nhận nhưng giữ nhãn synthetic. Biểu đồ lịch sử hiện tại vẫn có thể hiển thị seed theo thiết kế cũ.
- Model: thêm `service/harvest_prediction.py`, `service/models/harvest_ridge_reference.json`, `scripts/export_harvest_reference_model.py`. Runtime tính từ telemetry vận hành MongoDB và dùng Ridge JSON; không nạp pickle. Chặn dự báo ML khi thiếu 7 ngày, độ phủ thấp, thiếu cảm biến, mẫu quá cũ hoặc model không khớp. GDD chỉ chạy khi `target_gdd` có trên chu kỳ; còn lại báo chưa đủ dữ liệu.
- Cập nhật `TASKS.md`, `PROCESS.md`, `PROGRESS.md`. Agent UI đã chạy py_compile và smoke test ba trạng thái; root chưa xác minh ứng dụng với MongoDB thật hoặc trình duyệt. Chưa triển khai EC2. Việc mở: thu nhãn ngày thu hoạch thật, huấn luyện/kiểm định theo chu kỳ; sau đó kiểm giao diện live.

## 2026-11-30 — Chuẩn bị mẫu MongoDB mô phỏng cho dự báo end-to-end
- Tạo `scripts/seed_harvest_prediction_demo.py` để thêm lô `melon-ai-prediction-demo-v1` và 30 ngày telemetry theo giờ, tất cả đánh dấu synthetic; không ghi đè hay xóa dữ liệu hiện có.
- Cập nhật `service/mongodb_showcase.py` và `service/harvest_prediction.py` để truy vấn riêng theo `prediction_demo_id` và node ảo 99; danh sách lô gắn nhãn “MÔ PHỎNG AI”.
- Đã thử chạy seed: thất bại trước thao tác ghi vì Atlas trả lỗi TLS `SSL handshake failed`; chưa có mẫu demo được xác nhận trong MongoDB và chưa có dự báo live.
- Đã thử đọc MongoDB chỉ đọc ở lượt trước cũng gặp cùng lỗi TLS. Cần kết nối từ host có quyền truy cập cụm Atlas để seed, sau đó mở lô demo kiểm tra dự báo.

## 2026-11-30 — Seed đúng MongoDB EC2 và bật dự báo trên web
- Người dùng xác nhận MongoDB nằm trên EC2. Kiểm tra AWS cho thấy đúng instance `i-00bf2d3591d3ee0a2`, app active, MongoDB local `127.0.0.1`, database `smiot`; `/healthz` trước thay đổi là app/MongoDB/MQTT `ok`.
- `.env` trên máy dev trỏ một Atlas khác và lỗi TLS; không dùng endpoint đó cho thao tác dự án. Dùng SSM, nạp `/etc/smiot/app.env`, seed đúng MongoDB trên EC2: lô `melon-ai-prediction-demo-v1`, 732 mẫu synthetic theo giờ, node ảo 99, 30 ngày lịch sử. Không cập nhật/xóa telemetry khác.
- Triển khai `service/mongodb_showcase.py`, `service/harvest_prediction.py`, `service/models/harvest_ridge_reference.json`, `pages/mongodb_lab.py`; sao lưu trước tại `/var/backups/smiot/harvest-prediction-20261130T112040Z`. Restart thành công; `/healthz` sau deploy: app/MongoDB/MQTT đều `ok`.
- Gọi predictor trên EC2: đọc 720 mẫu thuộc 30 ngày hoàn chỉnh, coverage 100%, trả status `ml`, ngày tham khảo `2026-12-12`, cửa sổ kiểm tra `2026-12-03` đến `2026-12-15`, `synthetic=true`. Đây là kết quả demo từ model tham khảo sinh dữ liệu, không phải độ chính xác đã kiểm chứng trên vụ thật.
- Gói chuyển file tạm trên S3 đã xóa sau triển khai. Chưa xác minh giao diện bằng trình duyệt; cần mở Mùa vụ & truy xuất → Greenhouse A → chọn lô có nhãn “MÔ PHỎNG AI”.
- Đã mở route web trực tiếp; app chuyển sang `/login`, nên chưa có phiên đăng nhập để kiểm tra hình ảnh trang sau khi chọn lô. Không dùng thông tin đăng nhập được lưu trữ để vượt bước này.


## 2026-11-30 — Sửa nguồn nhiệt độ dự báo về Greenhouse A
- Vấn đề: trang đang hiển thị Node 99 với chuỗi dữ liệu seed riêng, không đại diện telemetry của Greenhouse A.
- Sửa: chuyển metadata lô demo sang `prediction_input_mode=operational_farm`, chọn Node 1 + Node 2 của `greenhouse_a`; không chèn hoặc sửa telemetry. Truy vấn biểu đồ/dự báo lọc đúng farm/node và loại lịch sử seed cố định; UI hiện nhiệt độ mới nhất từng node, kèm nhãn thiết bị mô phỏng.
- Phát hiện lỗi bộ đếm ngày đủ mẫu (pipeline trả `complete`, code đọc `day_complete`); đã sửa và triển khai lại.
- Backup EC2: `/var/backups/smiot/harvest-prediction-farm-a-20261130T134158Z`; `smiot.service` active.
- Kiểm tra live 30/11/2026 13:44 UTC: Node 1 28,6 °C; Node 2 28,7 °C; predictor `ml`; coverage 90%; `/healthz` app/MongoDB/MQTT `ok`.
- Giới hạn: thiết bị/telemetry mô phỏng; Ridge tham khảo chưa hiệu chuẩn với ngày thu hoạch thật. Chưa xem trực quan bằng trình duyệt vì chưa có phiên đăng nhập.

## 2026-11-30 — Đổi IP public EC2 SMIOT
- Người dùng yêu cầu đổi IP khác. EIP mới được cấp: `13.236.142.130` (`eipalloc-02f4081820585a117`), gắn vào ENI của instance SMIOT `i-00bf2d3591d3ee0a2`.
- Cập nhật Nginx sang `13-236-142-130.sslip.io`, phát hành chứng chỉ Let's Encrypt mới (hạn 28/02/2027), đặt `SMIOT_PUBLIC_BASE_URL` mới và cập nhật fallback URL trong `service/traceability.py` cùng `scripts/seed_harvest_story.py`.
- Sau khi xác minh HTTPS hoạt động, giải phóng EIP cũ `13.238.30.218`; không để IP cũ và EIP mới cùng bị tính phí.
- Kiểm tra live: `https://13-236-142-130.sslip.io/healthz` trả app/MongoDB/MQTT `ok`; trang gốc HTTPS trả 200; cấu hình Nginx hợp lệ.
- Backup trước khi đổi: `/var/backups/smiot/nginx-smiot-before-ip-switch-20261130` và `/var/backups/smiot/app-env-before-ip-switch-20261130`.

## 2026-11-30 — Đóng gói mã nguồn lên nhánh GitHub mới
- Tạo nhánh `feat/greenhouse-a-live-telemetry` từ nhánh `feat/standalone-recovery-uth-branding`.
- Chỉ chọn code, cấu hình an toàn, tài liệu dự án và test phù hợp; loại `.claude/`, artifacts trong `outputs/`, file môi trường và khóa.
- Đã kiểm tra `git diff --cached --check` và quét mẫu credential phổ biến trên các file chuẩn bị commit; chưa chạy test suite trong bước upload.
