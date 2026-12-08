# A07 — Kế hoạch việc chạy local: fault, benchmark, demo, gate

Người làm: agent được giao (Gemini). Người duyệt: chủ repo (A00).
Base: `master` tại commit thêm file này (sau `c4f501c`).
Task: A07-05, A07-06, A02-06, A01-07, A03-07 (phần host sleep), A07-07, A00-06 (chỉ soạn bản nháp cho A00).

## Mục tiêu

Có bằng chứng đo thật cho phần chịu lỗi, hiệu năng, tài nguyên, chạy từ checkout sạch và kịch bản demo, rồi gom vào
một ma trận gate trên một commit. Plan này viết harness và báo cáo, **không sửa nghiệp vụ** để test pass. Mục tiêu nào
không đạt (ví dụ 5.000 msg/s) thì ghi chưa đạt kèm số đo, nút thắt và hướng thử tiếp.

## Ngoài phạm vi (đang chờ chủ repo, không làm trong plan này)

- A07-02 CI: repo chưa có remote GitHub nên workflow chưa chạy được.
- A07-03, A01-05, A04-06: E2E 1.000 record và forecast chờ A00 duyệt
  `docs/agents/proposals/forecast-dlq-irrigation-events.md`.
- A05-06, A05-07, A07-04 và phần xem dashboard của A03-07: mọi bước cần đăng nhập vào stack chính chờ tài khoản do
  chủ repo cấp.
- A08: cloud.

## Chủ repo chốt trước khi bắt đầu

| ID | Câu hỏi | Mặc định nếu chưa trả lời |
| --- | --- | --- |
| Q1 | Cửa sổ được dừng stack chính (`da_cnpm_242`) để chạy stack test. Máy không đủ RAM chạy hai stack cùng lúc. | Hỏi lại trước mỗi lần dừng; chưa có OK thì chỉ làm các bước không cần dừng. |
| Q2 | Harness có được tạo tài khoản test (mật khẩu ngẫu nhiên, không in ra) **trong project cô lập/checkout sạch** không? | **Không.** Bước cần đăng nhập ghi `NOT_RUN`. |
| Q3 | Volume của các project test sau khi xong: giữ hay xóa? | Giữ; liệt kê tên và dung lượng trong báo cáo, chủ repo tự xóa. |

## Quy tắc bắt buộc

1. **File được sửa:**
   - script mới trong `scripts/` (ví dụ `fault_matrix.py`, `bench.py`) kèm target trong `Makefile`;
   - test của harness trong `tests/`;
   - overlay mới trong `infra/compose/` chỉ dùng cho project test;
   - `docs/reports/**`, `README.md`, `docs/runbooks/**`, `bigdata/spark/README.md`, `bigdata/simulator/README.md`
     (chỉ để sửa cho đúng thực tế);
   - đúng các dòng task nêu trên trong `docs/agents/task-board.md`.

   Không sửa `services/**`, `apps/web/**`, `packages/contracts/**`, logic trong `bigdata/spark/**`,
   `bigdata/simulator/**`, `bigdata/ingestion/**`. Ngoại lệ duy nhất: giá trị `--master` của Spark ở giai đoạn 2, theo
   đúng điều kiện ghi ở đó. Thấy lỗi nghiệp vụ thì ghi lại kèm cách tái hiện và đề xuất cho A00, không tự sửa.
2. **Không đụng dữ liệu stack chính:**
   - Mọi test có ghi dữ liệu hoặc gây lỗi chạy trong Compose project riêng, tên `greenhouse-fault-<run_id>`,
     `greenhouse-bench-<run_id>`, theo cách `scripts/smoke_stack.py` đang làm: `--project-name`, env tạm, overlay
     `infra/compose/smoke.yaml` mở cổng ngẫu nhiên, bỏ biến env của người dùng.
   - Trên `da_cnpm_242` chỉ được đọc: `docker stats`, đọc metrics/API, đọc kích thước, query chỉ đọc.
   - Không tạo/xóa topic, không ghi Redis/Cassandra/HDFS, không gửi lệnh bơm.
3. **Không bao giờ** `docker compose down -v`, không `docker volume rm`/`prune` volume không do mình tạo. Volume test xử
   lý theo Q3.
4. **Dừng stack chính** chỉ trong cửa sổ Q1:
   - Dừng bằng `make down` (giữ volume), ghi giờ dừng/chạy lại vào báo cáo.
   - Xong thì chạy lại `make up MODE=bigdata PIPELINE=1`.
   - Kiểm `make doctor` 0 FAIL, `curl http://localhost:5173/` trả 200, `/api/v1/health` healthy, simulator gửi lại
     dữ liệu.
5. **Tài nguyên:** máy có 20 vCPU, WSL khoảng 15 GiB RAM. Mỗi lúc chỉ chạy một stack. Container bị OOM hay restart
   ngoài kịch bản thì dừng bước đó và ghi lại, không tăng memory limit để chạy tiếp.
6. **Không dùng tài khoản trên stack chính.** Tài khoản trong project cô lập theo Q2. Lệnh bơm trong test gửi thẳng vào
   topic lệnh như `scripts/fault_downlink.py`, không cần đăng nhập.
7. **Số liệu thật:**
   - Mỗi con số trong báo cáo phải có lệnh tạo ra nó và file artifact.
   - Tốc độ danh nghĩa (từ catalog hay dry-run) không phải tốc độ đo.
   - Không làm tròn cho đẹp, không chọn lại lượt chạy để có số tốt.
   - Lượt nào hỏng thì giữ lại và ghi lý do.
8. **Không chạy batch/ML cùng benchmark.** Project bench không start `spark_batch`. Trên stack chính, xem
   `make batch-status` trước khi đo; nếu batch chạy trùng cửa sổ đo thì ghi lại hoặc đo lại.
9. **Không để lộ secret:** env file nằm trong thư mục tạm và xóa khi xong; không in mật khẩu/token/secret ra log,
   report hay ảnh chụp; `artifacts/` bị ignore và không commit.
10. **Commit:**
    - Commit nhỏ theo từng giai đoạn, message tiếng Anh (`test(fault): ...`, `feat(bench): ...`, `docs(reports): ...`).
    - Harness tách riêng khỏi tài liệu.
    - Commit xong giai đoạn này mới sang giai đoạn sau.
11. **Không đánh dấu PASS cho thứ chưa chạy.** Thiếu công cụ, tài khoản hay tài nguyên thì ghi `NOT_RUN` kèm lý do.
    Harness tự dừng sau một thời gian giới hạn và luôn dọn container khi lỗi (dọn container, không dọn volume).

## Mốc hiện tại (đo ngày 2026-12-08)

- Stack chính `da_cnpm_242` chạy 16 service healthy, simulator demo 3×4 khoảng 16,7 msg/s.
- Test: `make test-contracts` 19 PASS, `make test-unit` 84 PASS (1 skip).
- Harness có sẵn:
  - `scripts/smoke_stack.py`: project cô lập, giữ volume;
  - `scripts/fault_downlink.py` (`make fault-downlink`): crash sau PUBACK trước commit;
  - `scripts/measure_resources.py`: CPU/RAM/disk của một project;
  - `make verify-bronze` (`verify_q1.py`), `verify_q2.py` (Cassandra), `make verify-archive` (`verify_q6.py`);
  - `python -m mqtt_bridge.verify --duration N` (trong image bridge): đối chiếu mọi tin broker nhận với Kafka, được tắt
    bridge/Kafka trong lúc chạy.
- Chưa có: `make bench`, `docs/reports/`, fault matrix gộp.
- Kafka: `iot.sensor.raw` 6 partition, giữ 7 ngày; `iot.sensor.deadletter` 1 partition.
- Mosquitto: `persistence true`, `max_queued_messages 10000`, `max_inflight_messages 100`. Bridge dùng
  `clean_start=False`, session giữ 7 ngày. Ở 16,7 msg/s, hàng đợi 10.000 tin chứa được khoảng 10 phút bridge tắt.
- Spark:
  - `spark_bronze` chạy `--master local[2]` (trong `compose.yaml`);
  - `spark_streaming` lấy master từ lệnh mặc định của image (docstring ghi `local[4]`), phải đọc lại để ghi đúng;
  - Q2–Q5 trigger `TRIGGER_INTERVAL=5 seconds`; Q1 trigger 60 s.
- Web poll `/bigdata` mỗi 5 s, cảnh báo mỗi 15 s.
- Simulator:
  - `SIM_PROFILE` gồm `dev` (≈1,5 msg/s), `demo` (≈16,7), `medium` (10×8, ×5, ≈551,7), `load` (50×10, ×10, ≈6.895).
    Đây là tốc độ danh nghĩa.
  - Ghi đè được bằng `SIM_GREENHOUSES`, `SIM_ZONES_PER_GREENHOUSE`, `SIM_TIME_SCALE`.
  - `--dry-run` in bản tin ra stdout, không cần broker.
- A01-07 mới đo bản 1×1: RAM đỉnh khoảng 5,01 GiB khi demo.
- A03-07: Spark chết khi máy host ngủ rồi thức (`bigdata/spark/README.md`). Hướng thử `local[N,F]` chưa làm.

## Giai đoạn 0 — Chuẩn bị (không cần dừng stack chính)

1. Ghi lại: commit, `git status` sạch, `make doctor`, `make manifest`, `nproc`, `free -g`, `df -h`,
   `docker info` (CPU/RAM), danh sách service đang chạy. Lưu vào `artifacts/a07/<run_id>/env.json`.
2. Đọc lại những thứ cần ghi chính xác: lệnh mặc định của image Spark (master `spark_streaming`), memory limit từng
   service trong `compose.yaml`, cách `fault_downlink.py` gửi lệnh vào Kafka, cách `smoke_stack.py` dựng project cô
   lập.
3. Viết khung harness dùng chung:
   - tạo project cô lập từ `run_id`, kèm env tạm;
   - chờ healthy có giới hạn thời gian;
   - đo theo thời gian;
   - ghi JSON;
   - teardown giữ volume.

   Có unit test cho phần không cần Docker: tính hệ số góc lag, phân vị, tổng hợp report.

## Giai đoạn 1 — Fault matrix (A07-05) — cần cửa sổ Q1

Chạy trên `greenhouse-fault-<run_id>`, topology demo 3×4, `SIM_FAULTS=off` để đếm sạch. Mỗi case một lệnh
(`make fault-matrix CASE=F1`) và một file `artifacts/fault/<run_id>/<case>.json` gồm:

- run_id, commit;
- giờ bắt đầu/kết thúc lỗi;
- số tin gửi/vào/thiếu/trùng;
- thời gian phục hồi và định nghĩa "phục hồi" dùng cho case đó;
- giới hạn bảo đảm;
- PASS/FAIL.

| Case | Gây lỗi | Đo | Bảo đảm cần kiểm |
| --- | --- | --- | --- |
| F1 | Tắt `mqtt_bridge` 60 s rồi bật | `mqtt_bridge.verify` chạy suốt cửa sổ: thiếu/trùng `message_id` MQTT → Kafka, thời gian xả backlog | 0 thiếu khi số tin dồn < `max_queued_messages`; trùng được phép, phải đếm |
| F2 | `restart kafka` | Như F1, cộng thời gian bridge nối lại, `make verify-bronze` 0 trùng offset/0 lỗ hổng | 0 thiếu MQTT → Kafka; bronze liên tục offset |
| F3 / E5 | `kill spark_streaming`, chờ 2 phút, `start` (cùng checkpoint) | Backlog (offset tồn), thời gian về tồn ≈ 0, `verify_q2.py` trên cửa sổ có lỗi, `event_time` latest Redis trước/sau | Cassandra không thiếu/không trùng logical row; latest không lùi |
| F4 | `kill spark_bronze` 2 phút rồi `start` | `make verify-bronze` | 0 trùng offset, 0 lỗ hổng |
| F5 | `stop cassandra` 2 phút rồi `start` | `/readings` trả 503 lúc lỗi, thời gian phục hồi, `verify_q2.py` | Không mất dòng sau phục hồi |
| F6 | `stop redis` 2 phút rồi `start` | API latest lúc lỗi/sau lỗi, metrics, latest không lùi | Phục hồi không cần thao tác tay |
| F7 | `stop datanode` 2 phút rồi `start` | Q1/Q6 restart, `make verify-bronze`, `make verify-archive` | 0 lỗ hổng sau phục hồi |
| F8 | `stop simulator` 60 s rồi `start` | Thời điểm `is_stale` bật (sau ≈15 s) và tắt; cảnh báo `device_silent` mở/đóng | Stale hiện đúng, tự hết khi có dữ liệu |
| F9 | Gửi hai lần cùng `command_id` vào topic lệnh | Số kết quả từ thiết bị, số lần bơm chạy | Bơm đúng một lần |
| F10 | Dừng simulator, gửi lệnh hạn ngắn, chờ quá hạn, bật lại | Kết quả `expired`, bơm không chạy | Lệnh quá hạn không thực thi |
| F11 | `make fault-downlink` có sẵn | Lấy nguyên kết quả | Như report hiện có |

Gộp lại thành `artifacts/fault/<run_id>/matrix.json` và bảng trong `docs/reports/fault-matrix.md`. Bảng gồm điều kiện
chạy, kết quả từng case, giới hạn (ví dụ bridge tắt lâu hơn mức hàng đợi chứa được thì broker bỏ tin, nêu rõ con số)
và đường dẫn evidence. Case FAIL thì ghi cách tái hiện, không sửa code.

## Giai đoạn 2 — Spark khi host ngủ (A03-07) — cần cửa sổ Q1

1. Tái hiện trên `greenhouse-bench-<run_id>`:
   - `docker pause` `spark_streaming` 10 phút rồi `unpause`;
   - theo dõi 5 phút: query có chết, container có restart, bộ đếm `total_*` của metrics có về 0 không;
   - làm lại với `spark_bronze`;
   - lưu log trích đoạn.
2. Không tái hiện được thì ghi `NOT_RUN: không tái hiện bằng docker pause`. Dừng, không đổi cấu hình.
3. Tái hiện được thì thử master `local[N,F]` (cùng N, F = 4) bằng overlay trong project test, rồi chạy lại bước 1.
   Chỉ khi lỗi phía executor hết và chạy demo 30 phút không có lỗi mới mới được đổi `--master` trong `compose.yaml`
   (và lệnh mặc định của image nếu master nằm ở đó). Thay đổi này:
   - đi trong commit riêng `fix(spark): ...`;
   - kèm số liệu trước/sau;
   - cập nhật mục host sleep trong `bigdata/spark/README.md`.

   Lỗi phía driver (`listOffsets`) vẫn làm query dừng thì ghi rõ là giới hạn còn lại.
4. Phần "xem dashboard live" của A03-07 vẫn `NOT_RUN` (cần tài khoản).

## Giai đoạn 3 — Tài nguyên full 3×4 (A01-07)

1. **Demo, không cần dừng stack chính:**
   - Chạy `scripts/measure_resources.py` trên `da_cnpm_242` 30 phút, ngoài giờ batch (xem `make batch-status`).
   - Đây cũng là bằng chứng "demo ổn định 30 phút" của mục 10.1: tồn Kafka không tăng đều; p50/p95 lấy từ
     `/api/bigdata/pipeline/metrics` mỗi 10 s.
2. **Idle, cần cửa sổ Q1:** project bench đủ service như stack chính nhưng không chạy simulator, đo 10 phút.
3. Bảng từng service: RAM đỉnh/trung bình so với memory limit, CPU trung bình/đỉnh, disk theo volume.
   - Service nào RAM đỉnh > 80% limit thì đánh dấu và đề xuất limit mới cho A01.
   - **Không tự sửa limit.**
4. Ghi vào `docs/reports/resources.md`. A01-07 chỉ `DONE` khi A00 chốt budget theo đề xuất.

## Giai đoạn 4 — Benchmark E1–E5 (A07-06, A02-06) — cần cửa sổ Q1

Thêm `make bench EXPERIMENT=E1|E2|E3|E4 RUN_ID=...`. Mỗi lượt ghi `artifacts/bench/<run_id>/manifest.json`:

- commit, cấu hình máy;
- danh sách service đã start;
- `SIM_*`, trigger, master Spark, số partition;
- giờ đo.

Kết quả lượt ghi ra CSV/JSON gọn bên cạnh.

**E1 — Capacity:**
- Bậc 100 → 500 → 1.000 → 2.000 → 5.000 msg/s; lên 10.000 chỉ khi 5.000 ổn định.
- Chọn `SIM_GREENHOUSES` × `SIM_ZONES_PER_GREENHOUSE` × `SIM_TIME_SCALE` cho từng bậc bằng `--dry-run` 60 s (đếm số
  bản tin); ghi tốc độ danh nghĩa riêng.
- Mỗi bậc warm-up 2 phút rồi đo ít nhất 5 phút. Bậc kết luận (cao nhất còn ổn định) chạy lại 15 phút.
- Đo:
  - tốc độ vào thật từ chênh lệch end offset của `iot.sensor.raw`;
  - tốc độ xử lý Q5, `maxOffsetsBehindLatest` và p95 từ `pipeline:metrics:latest` (qua API metrics), mỗi 10 s;
  - CPU/RAM/disk bằng `measure_resources.py`;
  - container restart, lỗi trong log;
  - chất lượng bản ghi (`quality`).
- Zone ngoài topology catalog bị đánh invalid thì ghi tỉ lệ và nói rõ query nào xử lý ít hơn.
- **Ổn định** khi:
  - không có OOM hay restart;
  - hệ số góc hồi quy của tồn mọi query streaming trong cửa sổ đo ≤ 0,5% tốc độ vào mỗi giây;
  - p95 không tăng đều.
- **Dừng** khi:
  - hai bậc liên tiếp không ổn định;
  - có OOM;
  - hoặc simulator không đạt 90% tốc độ danh nghĩa. Khi đó ghi là giới hạn của bộ sinh tải, không phải capacity
    pipeline; không tối ưu simulator trong plan này, chỉ đề xuất cho A02.
- Kết quả: max stable rate, nút thắt (CPU nào, service nào, query nào), so với mục tiêu 5.000 msg/s ghi đạt/chưa đạt.

**E2 — Latency:**
- Tốc độ demo, `TRIGGER_INTERVAL` 1/5/10 s, mỗi mức 10 phút.
- Đo p50/p95/p99 ingest và end-to-end từ metrics, kèm số mẫu.
- Đo `served_at − event_time` bằng cách gọi `/zones/{gh}/{zone}/latest` mỗi 1 s.
- Ghi chu kỳ poll của web (5 s).
- Đo sensor → browser chỉ khi có browser automation thật, nếu không ghi `NOT_RUN`. Không cộng ước tính rồi gọi là
  số đo.
- Ghi độ lệch đồng hồ giữa container và host.

**E3 — Scale (rút gọn):**
- Cùng seed/tốc độ, `spark_streaming` chạy `local[2]` và `local[4]`, 6 partition.
- Thử 3/12 partition cần đổi `infra/kafka/create-topics.sh`, nằm ngoài phạm vi: ghi `NOT_RUN` và đề xuất cho A01.

**E4 — Storage/query (chỉ đọc trên stack chính):**
- Chọn một ngày UTC đã đóng, đủ 24 giờ.
- Đếm số bản ghi của ngày đó ở Kafka (theo offset/thời gian), bronze, silver, Cassandra; nếu lệch nhau thì giải thích.
- Bytes/record:
  - Kafka: kích thước log chia số bản ghi, nêu cách tính;
  - Parquet bronze/silver: `hdfs dfs -du` thư mục `date=`;
  - Cassandra: `nodetool tablestats`.
- Query cùng bộ lọc (một gh/zone/sensor, 20 khung 1 giờ):
  - API `/readings` (Cassandra);
  - Spark SQL đọc silver bằng `run --rm`.
- p50/p95 tách lần đầu (cold) và lần lặp (warm). Không restart service chính để có cold cache.

**E5 — Recovery:** dùng kết quả F3, bổ sung backlog và thời gian đuổi kịp ở tốc độ demo. Không chạy lặp lại.

Ghi vào `docs/reports/benchmark.md`: cấu hình máy, bảng từng bậc, biểu đồ nếu có (một trục Y mỗi biểu đồ), kết luận,
giới hạn. Cập nhật A02-06 bằng số tốc độ thật của từng profile simulator đo được trong E1.

## Giai đoạn 5 — Checkout sạch và kịch bản demo (A07-07) — cần cửa sổ Q1

1. `git clone --no-local` repo vào thư mục tạm ngoài repo, tên thư mục khác `DA_CNPM_242` để project Compose có tên
   khác và volume mới.
2. Làm theo `README.md` đúng thứ tự, không thêm bước ngoài README. Ghi thời gian từng bước, lệnh, kết quả, chỗ README
   sai hoặc thiếu.
   - Bước cần đăng nhập: làm theo Q2.
   - Sửa README/runbook cho đúng trong commit `docs(...)` riêng.
   - Lỗi ở code thì ghi lại và đề xuất, không sửa.
3. Xong thì `make down` trong bản clone (giữ volume), liệt kê volume của project đó, xóa thư mục clone (chứa `.env` có
   secret vừa sinh).
4. Viết `docs/reports/demo-script.md`, kịch bản 10–15 phút. Mỗi bước gồm:
   - phút;
   - thao tác (lệnh/URL);
   - kết quả mong đợi, mô tả bằng tính chất và khoảng lấy từ các lượt đã đo (ví dụ "16 service healthy",
     "≈16,7 msg/s ±10%", "is_stale=false"), không bịa số cụ thể;
   - cách khôi phục nếu bước hỏng.

   Nội dung nên có: khởi động, tổng quan web, đổi zone, chèn lỗi qua `sim/fault/inject` và cảnh báo hiện lên,
   pipeline metrics, `make verify-bronze`, `make batch-status`. Bước cần tài khoản (bấm bơm, `/admin`) đánh dấu "cần
   tài khoản do người vận hành tạo bằng `npm run create-admin`". Ghi kịch bản đã được chạy thử trên lượt nào.

## Giai đoạn 6 — Ma trận gate (A00-06, bản nháp cho A00)

1. Trên một commit duy nhất (HEAD sau các giai đoạn trên, working tree sạch), chạy lại:
   - `make config` (mọi mode);
   - `make test-all`, `make test-spark`, `make smoke`, `make fault-downlink`;
   - `cd apps/web && npm run lint && npm run build`;
   - `make doctor`, `make verify-bronze`, `make verify-archive`, `make batch-status`.
2. Viết `docs/reports/gate-matrix.md`, mỗi gate G0a, G0b, G1, G2, G3, G4 một bảng: tiêu chí (lấy từ mục 9 của
   `docs/PROJECT_UPGRADE_PLAN.md`), lệnh, PASS/FAIL/NOT_RUN, đường dẫn evidence, issue còn mở.
   - Các bước cần tài khoản, CI, DLQ/forecast ghi `NOT_RUN` kèm lý do.
   - Không suy PASS của gate từ test lẻ.
3. Không đổi trạng thái A00-06 thành `DONE`; chỉ A00 ký.

## Tiêu chí xong

- **A07-05:** F1–F11 đều có report. Case PASS có bảo đảm và giới hạn ghi rõ. Case FAIL có cách tái hiện.
  `docs/reports/fault-matrix.md` có trên master.
- **A07-06:**
  - E1, E2, E4, E5 có số đo thật; E3 bản rút gọn hoặc `NOT_RUN` có lý do;
  - có max stable rate và kết luận đạt/chưa đạt 5.000 msg/s;
  - có `make bench`.
- **A02-06:** tốc độ thật của các profile simulator đã chạy ở E1, kèm giới hạn của bộ sinh tải nếu có.
- **A01-07:** có bảng tài nguyên idle/demo của 3×4 và đề xuất limit. `DONE` sau khi A00 chốt.
- **A03-07:** có kết quả tái hiện host sleep (hoặc `NOT_RUN` kèm lý do) và quyết định về `local[N,F]` có số liệu.
  Phần dashboard vẫn `NOT_RUN`.
- **A07-07:** README chạy được từ checkout sạch (hoặc ghi rõ bước hỏng); `docs/reports/demo-script.md` đã chạy thử.
- **A00-06:** có `docs/reports/gate-matrix.md` trên một commit, chờ A00 ký.
- Stack chính chạy lại bình thường sau mỗi cửa sổ: `make doctor` 0 FAIL, web 200.

## Báo cáo khi xong

Cho mỗi giai đoạn:
- commit hash, file đổi;
- lệnh đã chạy kèm PASS/FAIL/NOT_RUN;
- số liệu chính, đường dẫn artifact;
- giờ dừng/chạy lại stack chính;
- danh sách project/volume test đã tạo;
- việc chưa làm và lý do.

Cập nhật đúng các dòng task trong task board bằng những số liệu đó. Chuyển `DONE` chỉ khi đạt tiêu chí ở trên.

## Đã chốt

Chủ repo chốt ngày 2026-12-08:

- **Q1 = cho phép.**
  - Được dừng stack chính `da_cnpm_242` bằng `make down` (giữ volume) khi cần chạy stack test, không phải hỏi lại
    từng lần.
  - Vẫn phải ghi giờ dừng/chạy lại vào báo cáo.
  - Xong thì chạy lại `make up MODE=bigdata PIPELINE=1` và kiểm như quy tắc 4.
- **Q2 = được tạo.**
  - Harness được tạo tài khoản test trong project cô lập và bản checkout sạch.
  - Mật khẩu sinh ngẫu nhiên, không in ra và không ghi vào repo, log, report hay ảnh chụp.
  - Vẫn **không** tạo tài khoản trên stack chính `da_cnpm_242`.
- **Q3 = giữ volume.** Không xóa volume của project test; liệt kê tên và dung lượng trong báo cáo, chủ repo tự dọn.
