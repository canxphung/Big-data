# Ma trận Cổng G0–G4 (Bản nháp A07 trình A00 ký) — A00-06

> [!IMPORTANT]
> Tài liệu này là bản nháp tổng hợp bằng chứng do **A07** thực hiện để **A00** xem xét và ký nghiệm thu task `A00-06` (`task-board.md` giữ trạng thái chờ A00 ký, không tự đóng `DONE`).

- **Commit tích hợp chạy toàn bộ Stage 6:** `d6cbcbb59feba571d912ba1e52a9e6336e05fe81` (`d6cbcbb`), kiểm tra lúc working tree sạch (`git status --porcelain` rỗng).
- **Evidence JSON gốc cho `d6cbcbb`:**
  - Phần A (khi `da_cnpm_242` dừng): [`artifacts/a07/20261208-gate-d6cbcbb/part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json)
  - Phần B (sau `make up MODE=bigdata PIPELINE=1` trên `da_cnpm_242`): [`artifacts/a07/20261208-gate-d6cbcbb/part_b.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_b.json)
- **Các báo cáo thành phần gắn kèm (cùng chuỗi commit Stage 1–5 trước `d6cbcbb`):**
  - Stage 1 (`A07-05`): [`docs/reports/fault-matrix.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/fault-matrix.md) (`83446b2` / `af2cf08`)
  - Stage 2 (`A03-07` host sleep): [`docs/reports/host-sleep.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/host-sleep.md) (`e085d80`)
  - Stage 3 (`A01-07` tài nguyên 3×4): [`docs/reports/resources.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/resources.md) (`4f2fa87`)
  - Stage 4 (`A07-06` / `A02-06` benchmark): [`docs/reports/benchmark.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/benchmark.md) (`f22925e` / `446ed56`)
  - Stage 5 (`A07-07` checkout sạch & demo): [`docs/reports/demo-script.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/demo-script.md) (`df68b29` / `7d81db0`)

---

## 1. Tổng quan trạng thái Gate

| Gate | Phạm vi chính | Trạng thái trên `d6cbcbb` | Tóm tắt điều kiện / mục mở |
| --- | --- | --- | --- |
| **G0a** | Contract, layout, `make config`, unit/gateway/bigdata test | **PASS** | Mọi mode `bigdata`/`pipeline`/`tools`/`backfill`/`DEV_SMALL` PASS (`legacy` mặc định fail-fast `rc=2` đúng thiết kế; `legacy` config-only PASS); toàn bộ test offline `rc=0`. |
| **G0b** | Web lint/build, Smoke auth/RBAC/AOF, Clean checkout, TLS/Legacy | **PASS** *(phạm vi Big Data local)* | Web build + Smoke 9/9 + Clean checkout PASS; **các mục `NOT_RUN`**: Legacy live (thiếu credential), Server TLS với domain thật (`SEC-04`), bấm nút bơm trên trình duyệt bằng tài khoản admin (`A05-06`). |
| **G1** | Ingestion & Spark Streaming Q1–Q6, verify-bronze/archive, fault F1–F11 | **FAIL** | `test-spark` 50/50 & `fault-downlink` & `verify-bronze` PASS; **FAIL ở `F5`** (`/readings` kẹt 503 sau khi restart Cassandra), **FAIL ở `F6`** (`/latest`/`/metrics` treo >45 s khi Redis dừng), và **`verify-archive` `rc=2`** trên volume lịch sử `da_cnpm_242` (`51` nhãn late cũ + `1` offset command đã compact; trên volume sạch Stage 5 `verify-archive` PASS `rc=0`). |
| **G2** | Storage 4 tầng, Batch DAG B0→B1→B2→B3, `batch-status` | **PASS** *(có ghi nhận)* | `batch-status` `rc=0`, E4 đối chiếu ngày `2026-12-06` khớp `0` sai lệch Kafka=Bronze→Silver=Cassandra (`1.424.172`→`1.419.207`); còn `b3` lỗi `rc=1` khi chạy lần đầu trên hồ rỗng chưa có ngày bạc quá khứ (`gh-clean-20261208`) và Forecast serving API chờ A00 duyệt proposal. |
| **G3** | Sức khỏe vận hành `doctor`, tài nguyên 3×4, kịch bản Demo | **IN_PROGRESS** *(có mục mở)* | `doctor` `0 FAIL`, Web `200`, demo script PASS; nhưng `spark_streaming` chạm **`99,53%` của `mem_limit: 3g`** ở demo 3×4 (chờ A01/A00 duyệt budget `4g` để đóng `A01-07`) + còn `F5`/`F6` + `A05-06`. |
| **G4** | Benchmark E1–E5 & mục tiêu tải `5.000 msg/s` | **FAIL** *(đạt `~2.000 msg/s`)* | Đạt **`1.994,72 msg/s`** ổn định 15 phút (`0` lag slope, `0` restart); **KHÔNG ĐẠT `5.000 msg/s`** (`simulator` MQTT QoS 1 nghẽn ở `2.973,37 msg/s`, `spark_streaming` restart 2 lần ở `r5000` 15m). E3 `3`/`12` partition và browser latency `NOT_RUN`. |

---

## 2. Chi tiết kiểm tra từng Gate (Lệnh, Kết quả, Bằng chứng)

### G0a — Nền tảng Contract, Cấu hình & Kiểm thử Offline (Commit `d6cbcbb`)

| Hạng mục | Lệnh chạy trên `d6cbcbb` | Kết quả | Chi tiết đo được | Evidence |
| --- | --- | --- | --- | --- |
| Contract & Catalog | `make test-contracts` | **PASS** | `19 tests` in `0.123 s`, OK | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Suite offline gộp | `make test-all` | **PASS** (`34,33 s`) | Contracts `19` OK; `tests/unit`: `102` run, `1` skipped (`0.700 s`); `bigdata/tests`: `229` run, `54` skipped (`32.193 s`); `services/core-operations/test`: `17` run, `15` skipped (`0.001 s`); `api-gateway`: `4` Go packages OK (`cmd/server`, `internal/auth`, `internal/config`, `internal/middleware`), `2` `[no test files]` | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Compose `bigdata` | `make config MODE=bigdata` | **PASS** (`0,05 s`) | `rc=0` | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Compose `bigdata+pipeline` | `make config MODE=bigdata PIPELINE=1` | **PASS** (`0,05 s`) | `rc=0` | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Compose `bigdata+ai` | `make config MODE=bigdata AI=1` | **PASS** (`0,05 s`) | `rc=0` | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Compose `bigdata+pipeline+ai` | `make config MODE=bigdata PIPELINE=1 AI=1` | **PASS** (`0,05 s`) | `rc=0` | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Compose `DEV_SMALL=1` | `make config MODE=bigdata PIPELINE=1 DEV_SMALL=1` | **PASS** (`0,06 s`) | `rc=0` | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Compose `pipeline` / `tools` / `backfill` | `make config MODE=pipeline`, `MODE=tools`, `docker compose --profile backfill config -q` | **PASS** | Đều `rc=0` (`0,05–0,06 s`) | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Compose `legacy` | `make config MODE=legacy` (mặc định vs giá trị mẫu) | **PASS** *(config-only)* | Mặc định thiếu credential fail-fast `rc=2`; đặt biến config-only trả `rc=0` (`0,06 s`) | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |

### G0b — Web Build, Smoke Auth/RBAC & Checkout sạch

| Hạng mục | Lệnh / Phạm vi | Kết quả | Chi tiết đo được | Evidence |
| --- | --- | --- | --- | --- |
| Web Lint & Build | `cd apps/web && npm run lint && npm run build` (`d6cbcbb`) | **PASS** (`4,15 s`) | `eslint .` `rc=0` (`0` errors); `vite build` `2.345` modules (`2,72 s`) | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Smoke Stack | `make smoke` (`d6cbcbb`) | **PASS** (`61,06 s`) | Project `greenhouse-smoke-20261208-201336-7fd9b26b`: **9/9 PASS** (health, snapshot, auth JWT, RBAC 401/403, `create-admin`, per-IP rate limit, Redis AOF restart, 0 leak mật khẩu/JWT) | [`artifacts/smoke/20261208-201336-7fd9b26b/report.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/smoke/20261208-201336-7fd9b26b/report.json) |
| Checkout sạch + Demo flow | `gh-clean-20261208` (`df68b29`, `README` đã vá ở `7d81db0`) | **PASS** | `make bootstrap` `0,04 s`, `make up` `94,77 s` (`COMPOSE_PROJECT_NAME`), `doctor` `0 FAIL`, admin login `200`, `spike` `8,23 s`, `dropout` mở `22,37 s`/tự đóng `46,56 s`, pump `202`→`state=on` | [`demo-script.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/demo-script.md) |
| Legacy live, Server TLS domain thật, Admin UI browser | Ngoài khả năng xác minh không credential/không login browser tự động | **`NOT_RUN`** | Không có Firebase/Adafruit live credentials, không có DNS domain thật, không chạy thao tác trình duyệt với quyền `admin` (`A05-06`) | — |

### G1 — Ingestion & Spark Streaming Q1–Q6, Fault Tolerance

| Hạng mục | Lệnh / Commit | Kết quả | Chi tiết đo được | Evidence |
| --- | --- | --- | --- | --- |
| Spark Transform Suite | `make test-spark` (`d6cbcbb`) | **PASS** (`114,44 s`) | `50 tests in 107.454 s`, OK trong image `da_cnpm_242-spark:local` | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Downlink Crash Boundary | `make fault-downlink` (`d6cbcbb`) | **PASS** (`75,20 s`) | `downlink-fault-20261208-201437-f28963cc`: `crash_exit_code=70`, `mqtt_command_deliveries=2`, `identical_device_results=true`, `consumer_lag_zero=true` | [`part_a.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_a.json) |
| Q1 Bronze Verify | `make verify-bronze` (`da_cnpm_242`, `d6cbcbb`) | **PASS** (`142,91 s`) | `2.584.949` dòng, so `300.000` offset trên 6 partition (`50.000`/partition): `0` missing, `0` mismatch, `0` orphan file, `14.916` parquet files | [`part_b.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_b.json) |
| Q6 Archive Verify (`da_cnpm_242`) | `make verify-archive` (`da_cnpm_242`, `d6cbcbb`) | **FAIL (`rc=2`, `52,87 s`)** | Trên volume lịch sử `da_cnpm_242`: `ground_truth` Kafka `22.627/22.627` khớp byte, **nhưng** còn `51` nhãn `late` cũ trước bản vá `A03-06` thiếu trong bronze, `1` `duplicate` mismatch, `2` episode chưa đóng và `1` offset `iot.actuator.commands:1` đã compact (`not_in_kafka=1`). *(Trên volume sạch `gh-clean-20261208` ở Stage 5 đạt **PASS `rc=0`**).* | [`part_b.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_b.json) · [`demo-walkthrough.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/../20261208-193800-clean/demo-walkthrough.json) |
| Ma trận Fault F1–F11 | `make fault-matrix CASE=ALL` (`83446b2`/`af2cf08`) | **9 PASS / 2 FAIL** | PASS: F1–F4, F7–F11. **FAIL F5:** `/api/bigdata/readings` kẹt `503 > 180 s` sau khi restart Cassandra (session cache + IP cũ trong `data_processor`). **FAIL F6:** `/latest` & `/pipeline/metrics` treo `> 45 s` (và `/latest` `500`) khi Redis dừng. | [`fault-matrix.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/fault-matrix.md) |
| Host Sleep (`A03-07`) | `host_sleep_check.py` (`e085d80`) | **Tái hiện lỗi** | Ngủ `600 s` làm `spark_streaming` & `spark_bronze` tự restart; `local[4,4]`/`local[2,4]` vẫn bị `HeartbeatReceiver` (`120 s`) gỡ executor nên giữ `local[4]`/`local[2]`; dashboard live trình duyệt `NOT_RUN`. | [`host-sleep.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/host-sleep.md) |

### G2 — Storage 4 tầng & Batch DAG B0→B1→B2→B3

| Hạng mục | Lệnh / Commit | Kết quả | Chi tiết đo được | Evidence |
| --- | --- | --- | --- | --- |
| Scheduler & Job State | `make batch-status` (`da_cnpm_242`, `d6cbcbb`) | **PASS** (`1,12 s`) | `lock.holder=null`; `finalized=[2026-12-05..07]`; chu kỳ mới nhất `20:16:53–20:17:48+07:00`: `b0` `36,6 s` (`changed=[2026-12-08]`), `b1` `18,5 s` (`ok=true`); `b2` xong `05..07/12`; `b3` `insufficient_data`; `retention` `ok`. | [`part_b.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_b.json) |
| Đối chiếu 4 tầng (`E4`) | `make bench EXPERIMENT=E4` (`f22925e`, ngày `2026-12-06`) | **PASS** | Kafka `iot.sensor.raw` (`1.424.172`) = Bronze (`1.424.172`, `531` invalid) → bỏ `4.434` bản trùng = Silver (`1.419.207`, `57,63 B/rec`) = Cassandra (`1.419.207`, `64,97 B/rec`); API & Spark SQL khớp `20/20` cửa sổ. | [`benchmark.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/benchmark.md) |
| Mở rộng cần xử lý | — | **Ghi nhận** | 1) Trên volume sạch vừa khởi tạo (`gh-clean-20261208`), `b3` tuần `2026-W50` lỗi `rc=1` thay vì `insufficient_data` (ghi nhận cho A06); 2) Forecast serving (`A04-06` / `A06-06`) chờ A00 duyệt proposal. | [`demo-walkthrough.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-193800-clean/demo-walkthrough.json) |

### G3 — Sức khỏe Vận hành, Tài nguyên 3×4 & Demo

| Hạng mục | Lệnh / Commit | Kết quả | Chi tiết đo được | Evidence |
| --- | --- | --- | --- | --- |
| Vận hành `da_cnpm_242` | `make doctor` + kiểm endpoint (`d6cbcbb`) | **PASS** (`1,47 s`) | `0 FAIL` (`ai_service:8080` `WARN` do không bật `AI=1`); `web:5173` HTTP `200`; `/api/v1/health` `healthy`; `pipeline/metrics` `status=ok`, `ingest_rate_1m=17,11 msg/s`, 7 query `lag=0`; `gh01/z1` `temperature=21,59 °C`, `is_stale=False`. | [`part_b.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-gate-d6cbcbb/part_b.json) |
| Tài nguyên 3×4 (`A01-07`) | `scripts/resource_study.py` (`4f2fa87`) | **Cảnh báo > 80%** | Idle `5,57 GB`; Demo 30m `8,45 GB` (`181/181` metrics OK, 7 query lag `0`); **`spark_streaming` đạt `99,53%` của `mem_limit: 3g` (`over_80_percent=true`)** và `spark_bronze` `77,40%` (`1536m`). Chờ A01/A00 chốt nâng `4g`/`2g`. | [`resources.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/resources.md) |
| Kịch bản Demo 10–15 phút | `gh-clean-20261208` (`df68b29`) | **PASS** | Trọn luồng khởi động, đăng nhập, tiêm lỗi/tự đóng, điều khiển bơm qua Gateway `202`, `verify-bronze`/`archive`, recovery runbook. | [`demo-script.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/demo-script.md) |

### G4 — Benchmark E1–E5 & Mục tiêu `5.000 msg/s`

| Hạng mục | Kết quả | Chi tiết đo được | Evidence |
| --- | --- | --- | --- |
| E1 — Mức ổn định tối đa | **PASS tới ~2.000 msg/s** | `r100` (`98,7`), `r500` (`499,1`), `r1000` (`998,4`), `r2000` (`1.990,8` 5m & **`1.994,72 msg/s` 15m**) ổn định: `0` restart/OOM, lag slope `0,0`, e2e p95 `6.929 ms`. | [`benchmark.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/benchmark.md) |
| E1 — Mục tiêu `5.000 msg/s` | **FAIL** (`target_achieved=false`) | `r5000` (`4.980` danh nghĩa) dừng do `generator_limited=true`: `simulator` MQTT QoS 1 nghẽn ở `2.973,37 msg/s`, e2e tăng vọt `82,4 s / 94,3 s`, `spark_streaming` restart `2` lần ở lượt 15m. | [`benchmark.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/benchmark.md) |
| E2 — Latency `1/5/10 s` | **PASS** *(browser `NOT_RUN`)* | E2E p50/p95: `2.955/4.534` (`1 s`), `4.528/7.081` (`5 s`), `8.140/13.054 ms` (`10 s`); `/latest` `served-event`; clock skew giữa container chỉ `58–80 ms` (trong RTT `docker exec`). | [`benchmark.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/benchmark.md) |
| E3 — Scale `local[2]` vs `local[4]` | **PASS** *(3 & 12 partition `NOT_RUN`)* | Ở `~2.000 msg/s` (6 partition): `local[4]` giảm `23,8%–29,8%` batch duration của Q2/Q4 so với `local[2]`, giữ mọi query `< 4,8 s` (< trigger `5 s`). | [`benchmark.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/benchmark.md) |
| E4 & E5 | **PASS** | E4 4 tầng khớp `0` sai lệch, API nhanh hơn Spark SQL ~`12–13×` trên cửa sổ 1 giờ; E5 (kế thừa F3) phục hồi `SIGKILL spark_streaming` trong `40,62 s` với `0` mất/trùng. | [`benchmark.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/benchmark.md) |

---

## 3. Các vấn đề mở cần A00 / A01 / A02 / A04 / A05 / A06 xử lý

1. **[A04 / Core API — `FAIL F5 & F6`]:** Đặt `socket_timeout=3.0` + `RedisError -> 503` cho Redis routes; reset Cassandra `Session` + `ConstantReconnectionPolicy` khi `NoHostAvailable`.
2. **[A01 / A00 — Budget RAM `A01-07`]:** `spark_streaming` đang chạm `99,53%` của `3g` ngay ở demo 3×4 (và `99,97%` ở tải cao), `spark_bronze` đạt `83,4%–89,3%` của `1536m` ở `r2000`/`r5000`; đề xuất nâng lên `4g` / `2g` (hoặc cao hơn nếu scale) và đặt budget cho `kafka`.
3. **[A02 — Mục tiêu `5.000 msg/s` `A02-06`]:** 1 container `simulator` MQTT QoS 1 bão hòa ở `2.973 msg/s`; cần shard đa simulator nếu vẫn giữ mục tiêu `5.000 msg/s`, hoặc chốt nghiệm thu ở trần `~2.000 msg/s`.
4. **[A06 — `verify-archive` & `b3` trên lake mới]:** Cân nhắc xử lý lệch lịch sử `iot.actuator.commands` đã compact trong `verify_q6.py` / dọn dữ liệu lịch sử cũ nếu cần `verify-archive` sạch trên `da_cnpm_242`, và kiểm tra `b3` trả `insufficient_data` thay vì `rc=1` khi HDFS silver chưa có ngày quá khứ (`< today`).
5. **[A05 / A03 — Giao diện trình duyệt có login]:** `A05-06` (nút bơm admin trên UI) và phần quan sát live browser của `A03-07`/`E2` vẫn `NOT_RUN`.

---

## 4. Mốc vận hành stack chính & Tổng hợp 165 volume test giữ lại (theo Q3)

### Mốc dừng / bật lại stack chính `da_cnpm_242` (không dùng `-v`)
- **Cửa sổ 1 (Stage 1–3):** Dừng `2026-12-08T13:25:51+07:00` → `13:25:56+07:00`; Bật lại `16:54:55+07:00` → `16:56:05+07:00`.
- **Cửa sổ 2 (Stage 4–6):** Dừng `2026-12-08T17:41:46+07:00` → `17:41:50+07:00`; Bật lại **`2026-12-08T20:16:05+07:00` → `20:17:13+07:00`** (`67,82 s`), xác nhận khỏe tại thời điểm chốt báo cáo (`make doctor` `0 FAIL`, Web `200`, Gateway `healthy`, `pipeline/metrics` `ok`, `gh01/z1` `is_stale=False`).

### Tổng hợp 165 volume test đã tạo trong đợt `20261208` (`~14,91 GB` tổng trong `docker system df -v` lúc kết thúc Stage 6)

- **Stage 1 — Fault Matrix F1–F10 & Downlink F11 (`12` volume, `~0,124 GB`):** chi tiết tại [`docs/reports/fault-matrix.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/fault-matrix.md) (`greenhouse-fault-20261208-132600-fault_*`, `downlink-fault-20261208-135403-515f0975_*`).
- **Stage 2 — Host Sleep 2 lượt (`18` volume, `~0,256 GB`):** chi tiết tại [`docs/reports/host-sleep.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/host-sleep.md) (`greenhouse-bench-20261208-142500-sleep_*`, `greenhouse-bench-20261208-145800-sleep-nf_*`).
- **Stage 3 — Idle 3×4 (`10` volume, `~0,384 GB`):** chi tiết tại [`docs/reports/resources.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/resources.md) (`greenhouse-bench-20261208-164500-res-idle_*`).
- **Stage 4 — Benchmark 12 project (`108` volume, `~13,421 GB`):** chi tiết tại [`docs/reports/benchmark.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/benchmark.md) (`greenhouse-bench-20261208-174000-bench-*`, `greenhouse-bench-20261208-184600-e1-15m-e1-r2000_*`).
- **Stage 5 — Checkout sạch (`11` volume, `~0,389 GB`):** chi tiết tại [`docs/reports/demo-script.md`](file:///home/canxphung/big-data/DA_CNPM_242/docs/reports/demo-script.md) (`gh-clean-20261208_*`).
- **Stage 6 — Gate Smoke & Downlink trên `d6cbcbb` (`6` volume, `~0,336 GB`):**

| Volume Stage 6 (`d6cbcbb`) | Dung lượng |
| --- | ---: |
| `greenhouse-smoke-20261208-201336-7fd9b26b_mongodb_data` | `315.2MB` |
| `greenhouse-smoke-20261208-201336-7fd9b26b_data_processor_logs` | `21.87kB` |
| `greenhouse-smoke-20261208-201336-7fd9b26b_redis_data` | `5.449kB` |
| `downlink-fault-20261208-201437-f28963cc_kafka_data` | `21.25MB` |
| `downlink-fault-20261208-201437-f28963cc_mosquitto_data` | `5.857kB` |
| `downlink-fault-20261208-201437-f28963cc_simulator_data` | `426B` |

*(Ngoài ra trên máy còn giữ nguyên các volume nền không đụng tới: `da_cnpm_242_*`, `greenhouse-smoke-20261202-*`, `greenhouse-servertest-200241_*`, `laundry-management_postgres_data`.)*
