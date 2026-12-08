# Kịch bản Demo 10–15 phút & Kiểm chứng Checkout sạch (A07-07)

- **Lượt chạy thử checkout sạch:** project cô lập `gh-clean-20261208` (clone sạch từ commit `df68b29` sang `/tmp/gh-clean-20261208`, volume tạo mới hoàn toàn theo Q3)
- **Evidence JSON:** [`artifacts/a07/20261208-193800-clean/clean-setup-steps.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-193800-clean/clean-setup-steps.json) · [`artifacts/a07/20261208-193800-clean/demo-walkthrough.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/a07/20261208-193800-clean/demo-walkthrough.json)
- **Tài khoản dùng khi demo:** tạo bằng lệnh vận hành `npm run create-admin` trong `user_auth_service` (theo Q2 — mật khẩu ngẫu nhiên không bao giờ in ra log; người vận hành tự tạo tài khoản trước buổi demo).

---

## 1. Kết quả kiểm chứng `README.md` từ checkout sạch

| Bước | Thời gian đo | Kết quả | Ghi chú / sai lệch thực tế |
| --- | ---: | --- | --- |
| `make bootstrap` | `0,04 s` | **PASS** | Tạo đủ `.env` từ `*.example`, tự sinh `JWT_SECRET` và `MONGO_PASSWORD` không in ra terminal. |
| `make doctor` (trước `up`) | `0,94 s` | **PASS** (`0 FAIL`) | Chỉ báo `WARN` các cổng `5173/8000/8001/1883/9094` chưa lắng nghe. |
| Lần 1 `make up MODE=bigdata PIPELINE=1` (không đặt `COMPOSE_PROJECT_NAME`) | `34,57 s` | **FAIL (`rc=2`)** | Do `compose.yaml` đặt cố định `name: da_cnpm_242`, bản clone khác thư mục trên cùng máy vẫn gắn vào `da_cnpm_242_mongodb_data` cũ có mật khẩu khác → `user_auth_service` lỗi `SCRAM authentication failed`. **Đã ghi chú bổ sung vào [`README.md`](file:///home/canxphung/big-data/DA_CNPM_242/README.md).** |
| Lần 2 `COMPOSE_PROJECT_NAME=gh-clean-20261208 make up MODE=bigdata PIPELINE=1` *(cache layer sẵn)* | `94,77 s` | **PASS** | Đủ 16 container/init healthy trên bộ volume mới tinh; dựng mới từ trắng không cache image có thể mất 5–10 phút tùy mạng. |
| `make doctor` (sau `up`) | `1,69 s` | **PASS** (`0 FAIL`) | `web:5173`, `api_gateway:8000`, `data_processor:8001`, `mosquitto:1883`, `kafka:9094` đều phản hồi; chỉ `ai_service:8080` `WARN` (chưa bật `AI=1`). |
| Tạo admin & đăng nhập Gateway (`POST /api/v1/user-auth/auth/login`) | `0,60 s` + `55,7 ms` | **PASS** | Yêu cầu `/zones` thiếu token trả `401`; có JWT admin trả `200` cả `/zones` và `/zones/gh01/z1/latest`. |
| `make verify-bronze LAST=5000` | `15,28 s` | **PASS** | Khớp `3.208 / 3.208` bản ghi across 6 partition Kafka (`0` missing, `0` bytes/key mismatch, `0` orphan file). |
| `make verify-archive` | `14,64 s` | **PASS** | `ground_truth`: `1/1`, `irrigation_events`: `12/12` (`0` missing, `0` mismatch). |
| `make batch-status` | `1,13 s` | **PASS** (`rc=0`) | `b0` (`18,3 s`), `b1` (`15,3 s`), `b2` (`6,2 s`), `retention` (`3,3 s`) đều `ok`; riêng `b3` tuần `2026-W50` trên lake vừa khởi tạo chưa có ngày bạc quá khứ ghi `ok=false, returncode=1` (`failed`) thay vì `insufficient_data` (ghi nhận cho A06 kiểm tra). |

---

## 2. Kịch bản Demo 10–15 phút (đã chạy thử trọn luồng)

> **Chuẩn bị trước giờ demo (T−3 phút):**
> 1. Khởi động stack demo: `make up MODE=bigdata PIPELINE=1` (nếu là bản clone thứ hai trên cùng máy, export `COMPOSE_PROJECT_NAME=<tên_riêng>` trước).
> 2. Tạo sẵn tài khoản admin cho người trình bày:
>    `docker compose --profile bigdata exec -e ADMIN_EMAIL=admin-demo@example.com -e ADMIN_PASSWORD='<mật_khẩu_12+_ký_tự>' user_auth_service npm run create-admin`
> 3. Xác nhận `make doctor` ra `0 FAIL`, mở trình duyệt tới `http://localhost:5173/` (HTTP `200`) và kiểm tra `/api/bigdata/pipeline/metrics` đã đạt `status: "ok"`.

### Phút 00:00 – 02:30 · Khởi động & Kiểm tra sức khỏe toàn stack
- **Thao tác / Lệnh:**
  ```bash
  make doctor
  curl -s http://localhost:8000/api/v1/health
  curl -s http://localhost:8001/api/bigdata/pipeline/metrics
  ```
- **Output kỳ vọng (đã kiểm chứng):**
  - `make doctor`: `0 FAIL` (chỉ có thể `WARN` ở `ai_service:8080` nếu không bật `AI=1`).
  - Gateway `/api/v1/health`: HTTP `200`, `{"status": "healthy", "version": "v1"}`.
  - `/api/bigdata/pipeline/metrics`: `status: "ok"`, `ingest_rate_1m` khoảng **`14–17 msg/s`**, `p95_ingest_latency_ms` **`25–42 ms`**, `p50_latency_ms` **`4,5–6,0 s`**, `p95_latency_ms` **`7,0–8,2 s`**, `spark_lag_events = 0` và 7 query (`q1_bronze`..`q6_irrigation_events`) có `offsets_behind = 0`.

### Phút 02:30 – 05:30 · Giám sát 12 Zone & Bảng điều khiển Pipeline trên Web UI
- **Thao tác trên Web UI (`http://localhost:5173/bigdata`):**
  1. Đăng nhập bằng tài khoản người vận hành tạo bởi `npm run create-admin` (`login` ~`55 ms` trả JWT).
  2. Trình bày grid 12 zone (`gh01`..`gh03` × `z1`..`z4`) và mở chi tiết `gh01/z1`: 9 cảm biến zone + `water_level` cấp nhà kính, kèm lịch sử từ Cassandra và trung bình 1 phút (`Q3`).
  3. Giải thích chu kỳ làm mới UI `5 s` khớp với `TRIGGER_INTERVAL = 5 seconds` của Spark Q5 (tổng trễ đến màn hình ~`7–12 s`, luôn `< stale_after_s = 15 s` với cảm biến nhanh).

### Phút 05:30 – 09:00 · Chèn lỗi thực tế qua MQTT & Tự phục hồi cảnh báo (Q4)
- **Thao tác / Lệnh (từ host):**
  ```bash
  # 1) Chèn spike vượt khoảng hợp lệ ở gh01/z4 temperature
  docker compose --profile pipeline exec -T mosquitto \
    mosquitto_pub -q 1 -t sim/fault/inject \
    -m '{"fault":"spike","greenhouse_id":"gh01","zone_id":"z4","sensor_type":"temperature","extreme":true}'

  # 2) Giả lập mất kết nối cảm biến (dropout 30 s) ở gh03/z2
  docker compose --profile pipeline exec -T mosquitto \
    mosquitto_pub -q 1 -t sim/fault/inject \
    -m '{"fault":"dropout","greenhouse_id":"gh03","zone_id":"z2","duration_s":30}'

  # 3) Theo dõi cảnh báo mở và tự đóng
  curl -s "http://localhost:8001/api/bigdata/alerts?gh=gh03&rule=device_silent&status=active"
  ```
- **Output kỳ vọng (đã đo trên `gh-clean-20261208`):**
  - Cảnh báo `out_of_range` (`gh01/z4`) xuất hiện sau khoảng **`8 s`** (`8,23 s` ở lượt chạy thử).
  - Cảnh báo `device_silent` (`gh03/z2`) tự mở sau **`15–23 s`** (`22,37 s` ở lượt chạy thử) và tag stale chuyển sang `is_stale: true`.
  - Sau khi hết `30 s` dropout, dữ liệu tự nối lại và cảnh báo `device_silent` **tự động đóng hoàn toàn** ở mốc **`~45–50 s`** tính từ lúc tiêm lỗi (`46,56 s` ở lượt chạy thử).

### Phút 09:00 – 12:00 · Điều khiển bơm có phân quyền RBAC & Idempotency-Key
- **Thao tác:**
  1. Ở tab điều khiển bơm của `gh01/z1` (hoặc gọi Gateway với token `admin`): bật bơm `30 s` (nếu trình bày bằng CLI, cần header `Authorization: Bearer <TOKEN>` và `Idempotency-Key`). Tài khoản `user` thường không thấy nút / bị Gateway chặn `403`.
  2. Sau khi xác nhận bơm chuyển `state: "on"`, bấm tắt bơm hoặc đợi hết thời lượng.
- **Output kỳ vọng (đã đo trên `gh-clean-20261208`):**
  - Gateway trả `HTTP 202` kèm `command_id`, `status: "pending"` và `expires_at` (`+60 s`).
  - Sau `~1–3 s`, kiểm tra `/zones/gh01/z1/pump` (hoặc UI) chuyển `state: "on"` và `water_flow` tăng từ `0 L/min`. Bấm lặp cùng `Idempotency-Key` không tạo lần bật trùng; bấm tắt trả `HTTP 202`.

### Phút 12:00 – 14:30 · Đối chiếu Hồ dữ liệu HDFS (Bronze/Archive) & Batch
- **Thao tác / Lệnh:**
  ```bash
  make verify-bronze LAST=5000
  make verify-archive
  make batch-status
  ```
- **Output kỳ vọng:**
  - `verify-bronze` (~`15 s`): `missing_in_bronze = 0`, `bytes_or_key_mismatch = 0`, `orphan_files = 0`, `quality` tách riêng bản ghi hợp lệ và bản ghi hỏng (được giữ nguyên ở `_unknown` / từng phân vùng ngày).
  - `verify-archive` (~`15 s`): `ground_truth` và `irrigation_events` khớp `Kafka == HDFS bronze` (`0` missing, `0` mismatch).
  - `batch-status` (~`1 s`): hiển thị trạng thái `lock.holder = null` và kết quả chu kỳ gần nhất (`b0`, `b1`, `b2`, `retention`).

---

## 3. Hướng dẫn xử lý nhanh sự cố khi đang Demo

| Tình huống trong lúc demo | Dấu hiệu | Cách khôi phục nhanh |
| --- | --- | --- |
| **Một service Spark/Kafka vừa khởi động chưa warmup** | `/pipeline/metrics` `status: "unavailable"` hoặc `offsets_behind > 0` | Chờ `30–60 s` (Q2–Q5 trigger `5 s`, Q1 `60 s`); xem `docker compose logs --tail=30 spark_streaming`. |
| **Sau khi dừng/bật Cassandra, `/readings` kẹt `503`** *(lỗi F5 đã báo cáo)* | Trang lịch sử tải lỗi dù pipeline metrics `ok` | Khởi động lại riêng `data_processor`: `docker compose --profile bigdata restart data_processor` (`~3 s`) để làm mới Cassandra `Session`. |
| **Docker/máy vừa sleep làm `spark_streaming` restart** *(lỗi A03-07)* | Spark mất kết nối Heartbeat (`120 s`), container tự restart `unless-stopped` | Đợi `~40–60 s` để Spark tự lên lại và đọc bù từ checkpoint (không mất dữ liệu). |
| **Tài khoản demo báo 401/thiếu quyền bật bơm** | Không có nút bật bơm trên `/bigdata` | Kiểm tra lại email vừa chạy `create-admin`; nếu cần đổi mật khẩu mà user đã tồn tại, thêm `-e ADMIN_RESET_PASSWORD=true`. |

---

## 4. Volume test checkout sạch đã tạo & giữ lại (theo Q3)

Đo từ `docker system df -v` trước khi `make down` (`gh-clean-20261208`, tổng `~1,90 GB`; thư mục `/tmp/gh-clean-20261208` chứa `.env` đã được xóa):

| Volume (`gh-clean-20261208`) | Dung lượng |
| --- | ---: |
| `gh-clean-20261208_kafka_data` | `1.511GB` |
| `gh-clean-20261208_mongodb_data` | `315.3MB` |
| `gh-clean-20261208_cassandra_data` | `67.21MB` |
| `gh-clean-20261208_spark_checkpoints` | `1.379MB` |
| `gh-clean-20261208_hdfs_datanode` | `1.212MB` |
| `gh-clean-20261208_redis_data` | `1.113MB` |
| `gh-clean-20261208_hdfs_namenode` | `1.049MB` |
| `gh-clean-20261208_data_processor_logs` | `39.54kB` |
| `gh-clean-20261208_mosquitto_data` | `11.24kB` |
| `gh-clean-20261208_batch_state` | `3.019kB` |
| `gh-clean-20261208_simulator_data` | `691B` |
