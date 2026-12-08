# Báo cáo Fault Matrix (F1–F11) — A07-05

- **Run ID:** `20261208-132600-fault`
- **Commit đo:** `83446b2a4f36b3784439406c241574b9d975aef9` (harness F1–F11 hoàn thiện ở commit `af2cf08` trên cùng logic đo)
- **Project cô lập:** `greenhouse-fault-20261208-132600-fault` (F1–F10) và `downlink-fault-20261208-135403-515f0975` (F11)
- **Cấu hình:** topology demo `3×4` (111 luồng, ≈16,7 msg/s), `SIM_FAULTS=off`, `SIM_FAULT_COMMANDS=true`, `SIM_SEED=42`, `SIM_PRIMARY_ZONES=gh01/z1`; overlay `infra/compose/test-isolated.yaml`
- **Cửa sổ dừng stack chính (Q1):** `make down` lúc `2026-12-08T13:25:51+07:00` → `13:25:56+07:00` (giữ volume)
- **Chính sách chủ repo (Q1/Q2/Q3):** Q1 = cho phép, Q2 = được tạo (không cần tài khoản trong F1–F11), Q3 = giữ lại volume test
- **Lệnh chạy:**
  - `make fault-matrix CASE=ALL RUN_ID=20261208-132600-fault` (chạy lần đầu: 9 PASS, F5/F6 FAIL)
  - `make fault-matrix CASE=F5,F6 RUN_ID=20261208-132600-fault` (sửa lỗi khoảng > 7 ngày trong harness F5 và ghi chi tiết timeout F6)
  - `make fault-matrix CASE=F5 RUN_ID=20261208-132600-fault` (chạy lại riêng F5 với telemetry đầy đủ)
- **Tổng hợp JSON:** `artifacts/fault/20261208-132600-fault/matrix.json` — **9 PASS, 2 FAIL, 0 NOT_RUN** (lượt đầu,
  trước khi sửa core)
- **Sau khi sửa core:** F5 và F6 **PASS**, nên hiện tại là **11/11 PASS**. Xem mục "Chạy lại F5/F6 sau khi sửa core" bên
  dưới.

## Chạy lại F5/F6 sau khi sửa core (2026-12-08)

| Case | Commit core | Run ID | Lúc lỗi | Sau khi bật lại | Kết quả |
| --- | --- | --- | --- | --- | --- |
| F5 | `cad92a4` | `20261208-204400-fault-fix` | `/readings` trả `503` | `/readings` về `200` sau `17,08 s` (lượt đầu: vẫn `503` quá `180 s`); pipeline hết backlog `32,64 s`; `verify_q2` 3.819/3.819, thiếu 0, trùng 0 | **PASS** |
| F6 (lần 1) | `cad92a4` | `20261208-204400-fault-fix` | `/latest` và `/pipeline/metrics` vẫn treo quá `45 s` | Tự phục hồi `25,67 s` | **FAIL** |
| F6 (lần 2) | `0f3f3de` | `20261208-205600-fault-fix2` | Cả hai trả `503` ngay (`Error -2 connecting to redis:6379`) | Tự phục hồi `14,67 s`, 0 key latest lùi | **PASS** |

Các bản sửa:

- `cad92a4`: `RedisClient` đặt `socket_connect_timeout`/`socket_timeout` 3 s (`REDIS_CONNECT_TIMEOUT_S`,
  `REDIS_SOCKET_TIMEOUT_S`); các route Big Data đổi `RedisError` thành `503`; session Cassandra được tạo lại từ tên host
  khi driver đánh dấu mọi host down, reconnection đều đặn 2 s, cooldown 5 s sau một lần kết nối lỗi; repository
  prepare lại câu lệnh cho session mới.
- `0f3f3de`: F6 lần 1 vẫn treo vì `/health` là `async def` nhưng gọi Redis đồng bộ. Khi Redis tắt, mỗi lần Docker
  healthcheck (10 s) khóa event loop nhiều lần 4 s (mỗi lệnh Redis chờ resolve DNS tên `redis` thất bại), nên mọi
  request khác treo theo. Đổi thành hàm thường để chạy trong threadpool.

F5 đo ở `cad92a4`. Giữa `cad92a4` và `0f3f3de` chỉ có `services/core-operations/main.py` (`/health`) đổi
(`git diff --stat cad92a4..0f3f3de -- services/core-operations`), không đụng đường Cassandra, nên kết quả F5 dùng
được cho `0f3f3de`.

**Việc tồn đọng (A04):** nhiều route legacy trong `src/api/routes/control_routes.py` và `sensor_routes.py` cũng là
`async def` gọi I/O đồng bộ. Chúng không bị gọi định kỳ như `/health`, nhưng khi Redis hoặc dịch vụ ngoài chậm, mỗi
request vào các route đó vẫn khóa event loop. Nên đổi thành hàm thường, trừ route nào thật sự `await`.

## Bảng kết quả F1–F11

| Case | Kịch bản lỗi | Gửi / Vào / Thiếu / Trùng | Thời gian phục hồi & định nghĩa | Kết quả | Bảo đảm & giới hạn | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| F1 | Tắt `mqtt_bridge` 60 s rồi bật lại | 1.838 / 1.838 / 0 / 0 (Kafka đọc 1.921, delta offset 2.004) | `46,11 s` — từ lúc `start mqtt_bridge` tới khi `mqtt_bridge.verify` khớp đủ định danh | **PASS** | Không mất tin khi backlog < `max_queued_messages` (`10.000`, ~10 phút ở 16,7 msg/s) và bridge dùng `clean_start=False`; trùng at-least-once được phép. | `artifacts/fault/20261208-132600-fault/F1.json` |
| F2 | `restart kafka` | 1.501 / 1.501 / 0 / 0 (`verify_q1` 5.232 dòng, 0 gap/dup) | `84,79 s` (bridge nối lại Kafka sau `9,07 s`) — từ lúc `restart kafka` tới khi `kafka_up=true` và `verify` xong | **PASS** | Bridge không PUBACK trước Kafka ACK; restart ngắn không mất tin MQTT→Kafka và bronze liên tục offset. | `artifacts/fault/20261208-132600-fault/F2.json` |
| F3 / E5 | `SIGKILL` `spark_streaming`, chờ 2 phút, `start` cùng checkpoint | 4.064 / 4.064 / 0 / 0 (tồn tích lũy 2.023 offset; `verify_q2` 9.042/9.042, 111/111 key Redis không lùi) | `40,62 s` — từ lúc `start spark_streaming` tới khi healthy và `offsets_behind <= 50` ở Q2–Q5 | **PASS** | Q2 ghi Cassandra upsert theo `message_id`, Q5 ghi Redis bằng Lua không lùi `(event_time, seq)`. Giữ được khi offset tồn còn trong retention 7 ngày của Kafka. | `artifacts/fault/20261208-132600-fault/F3.json` |
| F4 | `SIGKILL` `spark_bronze`, chờ 2 phút, `start` cùng checkpoint | 3.335 offset mới / 13.247 dòng bronze / 0 / 0 (`verify_q1` 0 dup, 0 gap, 0 mismatch) | `63,06 s` — từ lúc `start spark_bronze` tới khi healthy và `q1_bronze` `offsets_behind <= 100` | **PASS** | File sink `_spark_metadata` + checkpoint HDFS không cam kết batch lỗi; có thể còn file mồ côi chưa commit nhưng không trùng/thiếu offset. | `artifacts/fault/20261208-132600-fault/F4.json` |
| F5 | `stop cassandra` 2 phút rồi `start` | 6.695 / 6.695 / 0 / 0 (`verify_q2` 12.716/12.716 dòng khớp, 0 thiếu, 0 trùng) | Pipeline hết backlog sau `197,56 s`, nhưng `/api/bigdata/readings` vẫn 503 quá `180 s` (`readings_recovery_s=197,27 s`) | **FAIL** | Dữ liệu pipeline/Cassandra phục hồi đủ 0 mất dòng và API trả 503 khi Cassandra tắt; **lỗi ở `data_processor`**: session Cassandra đã cache không tự kết nối lại sau 2 phút tắt Cassandra (chi tiết bên dưới). | `artifacts/fault/20261208-132600-fault/F5.json` |
| F6 | `stop redis` 2 phút rồi `start` | 111 / 111 / 0 / 0 (0 key lùi `event_time`) | `27,64 s` — từ lúc `start redis` tới khi `/latest` và `/pipeline/metrics` tự về 200 (`status=ok`) | **FAIL** | Phục hồi không cần thao tác tay và `latest` không lùi **đạt**; **lỗi khi đang sự cố**: `/latest` và `/pipeline/metrics` treo quá `45 s` (`timed out`, status `0`) thay vì trả 503 nhanh (chi tiết bên dưới). | `artifacts/fault/20261208-132600-fault/F6.json` |
| F7 | `stop datanode` 2 phút rồi `start` | 24.268 / 24.268 / 0 / 0 (`verify_q1` 24.268, `verify_q6` ground_truth=1, irrigation=28; `spark_bronze` restart +4) | `24,80 s` — từ lúc `start datanode` tới khi `datanode`/`spark_bronze` healthy và Q1+Q6 khớp Kafka | **PASS** | Với RF=1 trên 1 datanode, mất datanode làm Q1/Q6 restart; sau phục hồi 0 lỗ hổng/0 trùng trên mọi partition không compact. | `artifacts/fault/20261208-132600-fault/F7.json` |
| F8 | `stop simulator` 60 s rồi `start` | — | `is_stale=true` ở `16,70 s`; mở 16 cảnh báo `device_silent` ở `20,72 s`. Sau `start`: `is_stale=false` ở `21,12 s`, đóng hết cảnh báo ở `27,16 s` | **PASS** | `stale_after_s=15 s` cho cảm biến nhanh; Q4 timeout processing-time mở/đóng tự động khi dữ liệu ngừng/có lại. | `artifacts/fault/20261208-132600-fault/F8.json` |
| F9 | Gửi hai lần cùng `command_id` vào `iot.actuator.commands` | 2 / 2 kết quả giống nhau / 0 / 1 trùng; `pump_on_transitions=1`, `pump_off_transitions=1` | `21,29 s` — từ lệnh 1 tới khi nhận 2 `applied` giống nhau và bơm tắt hết 12 s | **PASS** | `SIM_STATE_FILE` dedup bền theo `command_id`; lần gửi lại trả nguyên văn kết quả cũ, không bật lại hoặc kéo dài timer bơm. | `artifacts/fault/20261208-132600-fault/F9.json` |
| F10 | Dừng simulator, gửi lệnh hạn 5 s, chờ quá hạn, bật lại | 1 / 1 `expired` / 0 / 0; `pump_on_transitions=0` | `17,15 s` — từ lúc `start simulator` tới khi nhận `expired` và xác nhận không bật `on` | **PASS** | Mosquitto giữ lệnh QoS 1 cho session bền (`clean_session=False`) của simulator; quá `expires_at` thiết bị từ chối thực thi và trả `expired`. | `artifacts/fault/20261208-132600-fault/F10.json` |
| F11 | `make fault-downlink` (crash sau PUBACK trước commit Kafka) | 1 / 2 kết quả / 0 / 1 giao lại MQTT; exit code `70`, consumer lag `0` | `76,20 s` — chạy độc lập `scripts/fault_downlink.py --no-build` | **PASS** | At-least-once Kafka→MQTT; phát lại cùng `command_id`, thiết bị dedup bền cho kết quả giống nhau từng byte. | `artifacts/fault/20261208-135403-515f0975/report.json` |

## Chi tiết lỗi nghiệp vụ phát hiện ở lượt đầu (đã sửa, xem mục chạy lại ở trên)

### 1. F5 — `/api/bigdata/readings` kẹt `503` sau khi Cassandra dừng 2 phút rồi khởi động lại (đã sửa ở `cad92a4`)
- **Hiện tượng đo được:**
  - Trước lỗi: `GET /api/bigdata/readings?gh=gh01&zone=z1&sensor_type=temperature&from=...&to=...&limit=5` trả `200`.
  - Lúc Cassandra tắt: trả `503` (`ConnectionShutdown('Connection to 172.20.0.6:9042 is defunct')`).
  - Sau khi `start cassandra` và Cassandra healthy (`spark_streaming` Q2/Q3/Q4 đã bắt kịp, `verify_q2.py` xác nhận 12.716/12.716 bản ghi khớp với 0 thiếu, 0 trùng): `/api/bigdata/readings` **vẫn trả `503` suốt hơn 180 s** với thông báo `Cassandra không trả lời: ('Unable to complete the operation against any hosts', {})`.
- **Nguyên nhân trong code:**
  - [factory.py](../../services/core-operations/src/infrastructure/factory.py#L190-L210): `ServiceFactory.create_cassandra_session()` cache `self.services['cassandra_session']` sau lần kết nối thành công đầu tiên, và không có cơ chế hủy/tạo lại `Cluster`/`Session` khi `NoHostAvailable` xảy ra; `cassandra-driver` dùng `ExponentialReconnectionPolicy` mặc định (backoff tăng vượt 120 s) và giữ host IP đã resolve ban đầu khi container Cassandra bị stop/start lại.
- **Cách tái hiện:** `make fault-matrix CASE=F5` (hoặc trên stack cô lập gọi `/api/bigdata/readings` thành công 1 lần, `docker compose stop cassandra` 120 s, `docker compose start cassandra`, đợi healthy rồi gọi lại `/api/bigdata/readings`).
- **Đề xuất cho A00 / A04:** Cấu hình `ConstantReconnectionPolicy(delay=2.0)` cho `Cluster`, đồng thời tại `DayPager` / `ServiceFactory` cho phép reset `cassandra_session` (gọi `cluster.shutdown()`, xóa cache session và `self._prepared = None`) khi gặp `NoHostAvailable` để request kế tiếp resolve lại DNS `CASSANDRA_HOST` và kết nối lại.

### 2. F6 — `/latest` và `/pipeline/metrics` treo quá 45 s (và `/latest` trả `500`) khi Redis dừng (đã sửa ở `cad92a4` và `0f3f3de`)
- **Hiện tượng đo được:**
  - Trong lúc Redis dừng 2 phút: gọi `GET /api/bigdata/zones/gh01/z1/latest` và `GET /api/bigdata/pipeline/metrics` với timeout `45 s` bị **timed out** (`HTTP 0` ở client). Ở lượt chẩn đoán khác (trong `steps/190`), `/latest` sau khi chờ socket lỗi trả **`500 Internal Server Error`** thay vì `503`, còn `/pipeline/metrics` vẫn treo quá `45 s`.
  - Sau khi `start redis`: hệ thống tự phục hồi hoàn toàn trong `27,64 s` không cần thao tác tay, 111/111 key `latest` không bị lùi `event_time`.
- **Nguyên nhân trong code:**
  - [redis_client.py](../../services/core-operations/src/infrastructure/database/redis_client.py#L27-L32): `RedisClient` khởi tạo `redis.Redis` không đặt `socket_timeout` và `socket_connect_timeout`, khiến socket half-open/gói tin tới container Redis đã tắt chờ TCP OS timeout rất lâu.
  - [bigdata_routes.py](../../services/core-operations/src/api/routes/bigdata_routes.py#L91-L112): route `/zones/{gh}/{zone}/latest` (và `/zones`) chỉ bắt `except DependencyUnavailable`, không bắt `RedisError` (khác với `/pipeline/metrics` ở dòng 217 bắt cả `(DependencyUnavailable, RedisError)`), nên khi Redis lỗi thì trả `500` thay vì `503`.
- **Cách tái hiện:** `make fault-matrix CASE=F6` (hoặc gọi `/zones/gh01/z1/latest` và `/pipeline/metrics` khi container `redis` đang `stop`).
- **Đề xuất cho A00 / A04:** Đặt `socket_timeout=3.0`, `socket_connect_timeout=3.0` trong `RedisClient`, và bắt `RedisError` → `503` cho các route `/bigdata/zones`, `/bigdata/zones/{gh}/{zone}/latest`, `/bigdata/zones/{gh}/{zone}/pump` và `control_pump`.

## Volume test đã tạo và giữ lại (theo Q3)

Đo bằng `docker system df -v` sau các lượt chạy F1–F11:

| Volume | Dung lượng |
| --- | ---: |
| `greenhouse-fault-20261208-132600-fault_cassandra_data` | `69.74MB` |
| `greenhouse-fault-20261208-132600-fault_redis_data` | `15.81MB` |
| `greenhouse-fault-20261208-132600-fault_hdfs_datanode` | `12.27MB` |
| `greenhouse-fault-20261208-132600-fault_kafka_data` | `11.92MB` |
| `greenhouse-fault-20261208-132600-fault_spark_checkpoints` | `9.597MB` |
| `greenhouse-fault-20261208-132600-fault_hdfs_namenode` | `3.146MB` |
| `greenhouse-fault-20261208-132600-fault_data_processor_logs` | `1.304MB` |
| `greenhouse-fault-20261208-132600-fault_simulator_data` | `866B` |
| `greenhouse-fault-20261208-132600-fault_mosquitto_data` | `5.777kB` |
| `downlink-fault-20261208-135403-515f0975_kafka_data` | `280.3kB` |
| `downlink-fault-20261208-135403-515f0975_mosquitto_data` | `5.857kB` |
| `downlink-fault-20261208-135403-515f0975_simulator_data` | `426B` |
