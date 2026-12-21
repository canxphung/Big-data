# Chạy local bằng Docker

## Stack nền Big Data

Yêu cầu Docker Engine, Compose >= 2.24.4 (smoke dùng `!override`), Python 3.10+
để chạy smoke và Make nếu muốn dùng lệnh tắt. Build image cần truy cập package
registries. Từ root repo:

```bash
make bootstrap
make doctor
make up MODE=bigdata PIPELINE=1
```

Bootstrap chỉ tạo env còn thiếu và không ghi đè giá trị đã có. Ngoại lệ là `JWT_SECRET`:
nếu thiếu hoặc yếu, bootstrap sinh mới và dùng chung cho `.env` gốc, auth và gateway (phiên
đăng nhập cũ sẽ hết hạn). `MONGO_PASSWORD` chỉ được sinh khi `.env` vừa được tạo. Nếu `.env`
đã có từ trước và volume MongoDB tạo với mật khẩu mặc định cũ, giữ `MONGO_PASSWORD=password`.
Compose báo lỗi ngay nếu thiếu `JWT_SECRET` hoặc `MONGO_PASSWORD`; gateway và auth từ chối
khởi động nếu secret ngắn hơn 32 ký tự hoặc là chuỗi mẫu.

Muốn dùng chung env giữa các máy, lưu chúng trên Infisical (environment `dev`): `infisical login`, đặt
`INFISICAL_PROJECT_ID` (hoặc chạy `infisical init`), rồi `make env-push` ở máy đã có env và `make env-pull` ở máy khác.
`make env-check` so tên khóa, không in giá trị. Chi tiết và cách dùng trên server:
[server-deployment.md](server-deployment.md#lưu-env-trên-infisical).

Người dùng tự đăng ký có role `user` và chỉ xem được. Bật bơm, sửa lịch và cấu hình cần role
trong `CORE_WRITE_ROLES` (mặc định `admin,manager`). Tạo admin bằng
`docker compose --profile bigdata exec -e ADMIN_EMAIL=… -e ADMIN_PASSWORD=… user_auth_service npm run create-admin`.
Triển khai lên server có HTTPS: xem [server-deployment.md](server-deployment.md).

Compose lấy cấu hình chung từ `.env` root, đặt service DNS/port trong container một cách
tường minh; không tự nạp `.env` riêng của web/gateway/auth/core. Các env riêng vẫn phục vụ
chạy native. Big Data luôn dùng Redis, không đọc cloud credentials.

| Địa chỉ mặc định | Chức năng |
| --- | --- |
| http://localhost:5173 | Web build sẵn, SPA fallback và proxy `/api/` tới gateway |
| http://localhost:8000/health | Gateway |
| http://localhost:8001/health | Core; Big Data có thể healthy khi chưa có telemetry |
| Gateway `/api/v1/user-auth/...` | Auth trên service DNS `user_auth_service:3001` |
| Gateway `/api/v1/core-operations/...` | Core trên service DNS `data_processor:8000` |

Chỉ web/gateway/core được publish trên localhost. Đổi `WEB_PUBLISH_PORT`,
`GATEWAY_PUBLISH_PORT`, `CORE_PUBLISH_PORT` trong env root nếu trùng cổng.
Auth/MongoDB/Redis dùng network nội bộ. `VITE_API_BASE_URL=/api/v1` được truyền
khi build web Docker, nên đổi cổng host không cần sửa frontend.

Stack này gồm sáu service: web, api_gateway, user_auth_service, data_processor,
mongodb và redis. Kafka/MQTT/Spark/HDFS/Cassandra chưa có trong profile này.
Gateway và web chờ backend healthy; AI không nằm trong dependency bắt buộc.

## Các chế độ

- `make up MODE=bigdata`: stack nền dùng Redis, không cần cloud.
- `make up MODE=bigdata PIPELINE=1 DEV_SMALL=1`: toàn app nhưng simulator chỉ 1 nhà kính × 1 zone;
  các số đo của cấu hình này không thay cho full demo 3 × 4.
- `SIM_GREENHOUSES= SIM_ZONES_PER_GREENHOUSE= SIM_TIME_SCALE= SIM_PROFILE=medium make up MODE=pipeline`:
  10 × 8, tần suất ×5; `SIM_PROFILE=load` là 50 × 10, tần suất ×10. Ba biến để trống ở đầu lệnh là cần
  thiết nếu `.env` cũ còn topology/tần suất riêng, vì giá trị riêng thắng preset. Chỉ bật medium/load
  khi chạy benchmark riêng, không cùng batch.
- `make up MODE=bigdata AI=1`: bật thêm profile AI/PostgreSQL và build web với `VITE_AI_ENABLED=true` để hiện
  3 trang AI (Trợ lý, Khuyến nghị, Phân tích). Không có `AI=1` thì web ẩn chúng: không có menu, gõ thẳng `/ai-*`
  ra 404. Resolver Python đã được kiểm bằng build thật; kết quả smoke nền không bao gồm AI và chưa thay cho kiểm
  chứng API AI end-to-end.
- `make up MODE=tools`: chỉ MongoDB/Redis, dùng `docker compose exec` để truy cập.
- `make up MODE=pipeline`: chỉ pipeline Big Data (Mosquitto, Kafka KRaft, tạo topic,
  bridge MQTT ↔ Kafka, simulator, Spark Q1–Q6, HDFS/Cassandra/Redis và batch scheduler).
  `make up MODE=bigdata PIPELINE=1` bật cả pipeline lẫn stack nền.

## Pipeline Big Data local

Hiện có: simulator → Mosquitto → bridge → Kafka `iot.sensor.raw` → Spark Q5 → Redis latest và
Spark Q2 → Cassandra `iot.sensor_readings` (lịch sử 30 ngày), đọc qua `/api/bigdata/*` cho cả 12 zone;
Q3 → `iot.sensor_agg_1m` (cửa sổ 1 phút đã chốt), Q4 → `iot.alerts` (Kafka + Cassandra), đọc qua
`/api/bigdata/aggregates` và `/api/bigdata/alerts`; batch B0 (bronze → silver trên HDFS), B1 (`spark_batch`) → `iot.sensor_daily_stats` và B2 → `/iot/gold/` (feature, tương quan, bất thường, đánh giá theo ground truth, [ADR-0010](../adr/0010-b2-correlation-anomaly.md)); B1 đọc qua
`/api/bigdata/daily-stats`; metrics Spark → Redis `pipeline:metrics:latest`, đọc qua `/api/bigdata/pipeline/metrics`.
Q1 (`spark_bronze`) → HDFS `/iot/bronze/sensor_readings`: mọi record của Kafka, kể cả hỏng, invalid, trùng, trễ
([ADR-0006](../adr/0006-hdfs-lake-and-q1-bronze.md)). Route cũ `/api/sensors/*` vẫn chỉ đọc zone chính
(`PRIMARY_GREENHOUSE_ID`/`PRIMARY_ZONE_ID`, mặc định `gh01/z1`).

| Service | Địa chỉ | Ghi chú |
| --- | --- | --- |
| mosquitto | `mosquitto:1883`, host `localhost:${MQTT_PUBLISH_PORT:-1883}` | Persistence trong volume `mosquitto_data` |
| kafka | `kafka:9092`, host `localhost:${KAFKA_PUBLISH_PORT:-9094}` | KRaft một node, heap 512 MB, volume `kafka_data` |
| kafka_init | chạy một lần rồi thoát 0 | `infra/kafka/create-topics.sh`, idempotent |
| mqtt_bridge | `mqtt_bridge:9108` (`/metrics`, `/healthz`), không publish ra host | At-least-once, ACK MQTT sau khi Kafka xác nhận; [bigdata/ingestion/README.md](../../bigdata/ingestion/README.md) |
| simulator | — | 111 luồng ≈ 16,7 msg/s; chèn lỗi ngẫu nhiên bật (`SIM_FAULTS=off` để tắt), lệnh `sim/fault/inject`, ground truth → `iot.sim.ground_truth` (ADR-0008); cấu hình ở [bigdata/simulator/README.md](../../bigdata/simulator/README.md) |
| cassandra | `cassandra:9042`, host `localhost:${CASSANDRA_PUBLISH_PORT:-9042}` | 4.1.9, heap 768 MB, volume `cassandra_data` |
| cassandra_init | chạy một lần rồi thoát 0 | Tạo keyspace `iot` từ `packages/contracts/cql/schema.cql`, rồi chạy `cql/migrations/*.cql` |
| spark_streaming | UI host `localhost:${SPARK_UI_PUBLISH_PORT:-4040}` | Q5 → Redis latest, Q2 → Cassandra, Q3, Q4, metrics mỗi 10 s; checkpoint ở volume `spark_checkpoints`; [bigdata/spark/README.md](../../bigdata/spark/README.md) |
| namenode | `namenode:8020`, UI host `localhost:${HDFS_UI_PUBLISH_PORT:-9870}` | HDFS 3.4.2, heap 384 MB, volume `hdfs_namenode`; chỉ format khi volume chưa có namespace |
| datanode | `datanode:9866` | Heap 256 MB, giới hạn 768 MB, volume `hdfs_datanode`, một bản sao |
| hdfs_init | chạy một lần rồi thoát 0 | Chờ safe mode tắt và datanode sống, tạo `/iot/{bronze,silver,gold,models,checkpoints,backfills}` thuộc `spark`, ghi thử một block; idempotent |
| spark_bronze | UI host `localhost:${SPARK_BRONZE_UI_PUBLISH_PORT:-4041}` | Q1: Kafka từ earliest → Parquet partition `date`/`sensor_type`, trigger 60 s, checkpoint `/iot/checkpoints/q1_bronze`. Q6: ground truth → `/iot/bronze/ground_truth`, lệnh/kết quả/trạng thái bơm → `/iot/bronze/irrigation_events`, trigger 5 phút |
| spark_batch | — | Lịch batch (ADR-0013): B0 bronze → silver rồi B1 daily stats, hôm nay mỗi 15 phút, chốt hôm qua sau 00:10; B2 cho hôm qua sau 01:00 khi B1 đã chốt → `/iot/gold/`; B3 mỗi thứ Hai 02:00. B0 lỗi thì job sau không chạy; thử lại rồi backoff. Volume `batch_state` giữ khóa dùng chung với job chạy tay, trạng thái, lịch sử. Ngày cũ: `make rerun-day DATE=YYYY-MM-DD` (B0 → B1 → B2), hoặc từng job `make batch JOB=compact\|daily\|anomaly DATE=...`; xem `make batch-status` |

B0 chạy đầu mỗi chu kỳ: ngày đã qua có bản ghi trễ thì B1 tính lại; ngày B2 đã xong mà một ngày UTC đã
khép chạm tới nó bị ghi lại thì B2 chạy lại một lần (ADR-0013, bổ sung). `BATCH_ALERT_WEBHOOK_URL` bật
webhook khi job lỗi. Retention chạy hằng ngày dưới khóa batch: `BRONZE_RETENTION_DAYS=365`,
`SILVER_RETENTION_DAYS=0` (giữ vĩnh viễn; khác 0 thì ≥ 30),
`RETENTION_RUN_AFTER=03:00`; chạy tay bằng `make batch JOB=retention`. B3 mới học/đánh giá model,
chưa có serving forecast. DLQ và `iot.irrigation.events` chưa có producer; xem đề xuất chờ A00 tại
[forecast-dlq-irrigation-events](../agents/proposals/forecast-dlq-irrigation-events.md).

```bash
make up MODE=pipeline
docker compose --profile pipeline exec mosquitto mosquitto_sub -v -t 'greenhouse/#'
docker compose --profile pipeline exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list
docker compose --profile pipeline exec kafka /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server localhost:9092 --topic iot.sensor.raw --max-messages 3
docker compose --profile pipeline exec mqtt_bridge python -m mqtt_bridge.verify --duration 60
docker compose --profile pipeline exec redis redis-cli hgetall gh:gh01:z:z1:latest:temperature
docker compose --profile pipeline exec namenode hdfs dfs -du -h /iot/bronze/sensor_readings   # dung lượng theo ngày
make verify-bronze                                          # bronze ↔ Kafka theo offset, số file, byte/dòng
make verify-archive                                         # Q6 ↔ Kafka; nhãn ground truth ↔ bản tin trong bronze
# Backfill (ADR-0011): topic backfill.<run_id>.* và /iot/backfills/<run_id>, không đụng dữ liệu live. Nhỏ trước:
make backfill RUN_ID=bf-1d-small START=2026-11-16 DAYS=1 GREENHOUSES=1 ZONES=2   # ~40 s
make backfill RUN_ID=bf-14d START=2026-11-17 DAYS=14       # 3 × 4, ~20 triệu bản: sinh ~12 phút + nạp ~12 phút
make backfill-b2 RUN_ID=bf-14d                              # B2 mọi ngày của lượt + báo cáo gộp
make b3 RUN_ID=bf-14d                                       # B3 (ADR-0012): dự báo độ ẩm đất 30 phút, ~3 phút
docker compose --profile pipeline exec namenode hdfs dfs -ls /iot/backfills/bf-14d/models/soil_moisture   # version
docker compose --profile pipeline exec namenode hdfs dfs -cat /iot/backfills/bf-14d/_manifest.json
# Dashboard: http://localhost:${WEB_PUBLISH_PORT:-5173}/bigdata (đăng nhập; điều khiển bơm cần role admin/manager)
#   bảng cảnh báo (đang mở / 24 giờ qua), lịch sử 24 giờ–7 ngày và so sánh zone đọc aggregates 1 phút,
#   thống kê 7, 30 hoặc 90 ngày của cảm biến đang chọn, khối "Sức khỏe pipeline" cuối trang
# API đọc Big Data (qua gateway: /api/v1/core-operations/bigdata/..., cần token):
curl localhost:8001/api/bigdata/zones                       # 12 zone, last_seen, is_stale
curl localhost:8001/api/bigdata/zones/gh02/z3/latest        # 9 cảm biến zone + water_level nhà kính
curl "localhost:8001/api/bigdata/readings?gh=gh01&zone=z1&sensor_type=temperature&from=2026-12-05T00:00:00Z&to=2026-12-05T06:00:00Z&limit=500"
#   trang sau: thêm &cursor=<next_cursor>, giữ nguyên các tham số khác; khoảng tối đa 7 ngày
curl "localhost:8001/api/bigdata/aggregates?gh=gh01&sensor_type=humidity&zone=z2&from=2026-12-05T00:00:00Z&to=2026-12-05T06:00:00Z"
#   cửa sổ 1 phút đã chốt (Q3, trễ ~3 phút), tối đa 31 ngày
curl "localhost:8001/api/bigdata/alerts?gh=gh01&status=active"   # mặc định 7 ngày gần nhất; lọc severity/rule/status
curl "localhost:8001/api/bigdata/daily-stats?gh=gh01&sensor_type=temperature&zone=z1&days=7"   # ngày theo giờ Asia/Ho_Chi_Minh
curl localhost:8001/api/bigdata/pipeline/metrics        # status ok | stale (> 30 s) | unavailable
# Điều khiển bơm qua pipeline (core → Kafka → bridge → MQTT → thiết bị → kết quả về Redis):
curl -X POST localhost:8001/api/bigdata/zones/gh01/z1/pump/on -H 'Content-Type: application/json' \
     -H 'Idempotency-Key: demo-1' -d '{"duration_s":20}'     # gửi lại cùng key → 200, cùng lệnh
curl localhost:8001/api/bigdata/commands/<command_id>   # pending → applied | rejected | expired | failed
curl localhost:8001/api/bigdata/zones/gh01/z1/pump      # trạng thái bơm + actor đang giữ quyền (user > schedule > auto)
make test-bigdata
make test-spark
```

Image simulator, bridge và Spark lấy `sensor_catalog.json` qua `additional_contexts` của Compose, nên
cần BuildKit (mặc định trên Docker hiện tại); builder legacy `DOCKER_BUILDKIT=0` không build được ba
service này. Cassandra cần khoảng 1,5 GB RAM (`mem_limit: 2g`); Spark chạy 4 query cần khoảng 2,5 GB (`mem_limit: 3g`).

`make build`/`make up` đặt `BUILDX_NO_DEFAULT_ATTESTATIONS=1`: thiếu biến này, mỗi lần build có digest mới và compose
tạo lại mọi container dù không đổi gì (simulator restart sinh cảnh báo `device_silent` giả). Khi gọi thẳng
`docker compose up --build`, đặt biến này trước.

Không có bind mount source trên `/app` trong cấu hình chạy chính. Khi sửa code,
chạy lại `make up` để build image. Chạy frontend bằng `npm run dev` khi cần HMR.

### Theo dõi tưới và xuất báo cáo

- Mở `/` hoặc `/bigdata` và chọn chỉ số trên bản đồ nhiệt. Màu thể hiện dải giá trị quan sát được.
  Ô xám thiếu số đo hợp lệ mới. Danh sách ưu tiên xếp các zone dưới ngưỡng ẩm đất từ thấp đến cao.
  Nút **Toàn màn hình** mở chế độ trình chiếu. Nhấn Esc để thoát.
- Chọn một zone để xem xu hướng, số đo và gợi ý tưới. Xu hướng so sánh trung bình nhóm mẫu cuối
  với nhóm mẫu đầu, mỗi nhóm chiếm khoảng 10% số điểm. Gợi ý dùng ngưỡng của catalog, mực bồn,
  lưu lượng, trạng thái bơm và cảnh báo thiết bị. Gợi ý không tự gửi lệnh bật bơm.
- Mở `/alerts` để lọc theo nhà kính, zone, loại sự cố và mức độ. Mục **Đang mở** tính các sự cố
  bắt đầu trong 7 ngày qua. Chuông thông báo lưu tối đa 2.000 mã đã đọc cho từng tài khoản trong
  trình duyệt. Đánh dấu đã đọc không đóng cảnh báo.
- Vào `/reports`, chọn zone, cảm biến và 7, 30 hoặc 90 ngày. **Xuất CSV** tải bảng theo ngày
  dạng UTF-8 có BOM. **In / Lưu PDF** mở hộp thoại in của trình duyệt với biểu đồ và bảng đầy đủ.
  Số tạm hôm nay được so với cả ngày hôm qua theo giờ nhà kính. Thống kê ngày cần job B1.
- Độ ổn định là tỷ lệ mẫu trong ngưỡng bình thường, tính theo số mẫu từng ngày. Lượng nước ước tính
  bằng lưu lượng trung bình (L/phút) × số mẫu × chu kỳ đo (giây) / 60, cộng theo ngày có dữ liệu.
  Khoảng thiếu có thể làm tổng thấp hơn thực tế. Tương quan Pearson chỉ dùng các phút có đủ cặp
  số đo trong 24 giờ gần nhất, cần ít nhất ba cặp và hai chuỗi có biến thiên.

### Mô phỏng sự cố từ trang chi tiết zone

Tính năng mặc định tắt. Chỉ bật trên pipeline demo cô lập dùng dữ liệu cục bộ vì các sự cố
đi vào lịch sử và cảnh báo. Đặt `SIM_FAULT_UI=true` và `SIM_FAULT_COMMANDS=true` trong cấu hình
Compose trước khi khởi động lại pipeline. Core cần thư viện `paho-mqtt` trong image mới.

Đăng nhập qua gateway bằng tài khoản admin hoặc manager, mở `/zones/gh01/z1` hoặc một zone có
số đo mới từ simulator, rồi chọn **Mô phỏng sự cố**. Có thể chọn số đo đột biến ở mẫu kế tiếp,
mất tín hiệu cả zone 45 giây hoặc giữ nguyên giá trị cảm biến 12 phút. Kịch bản mất tín hiệu
dùng số đo nhiệt độ để xác minh nguồn. Sau khi xác nhận, MQTT phản hồi đã nhận lệnh.
Kiểm tra số đo và cảnh báo để xác minh kết quả thực tế. Đặt lại `SIM_FAULT_UI=false` và
tạo lại container core khi kết thúc demo.

### Thông báo & bot Telegram hai chiều

Tính năng mặc định tắt (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_USER_MAP`,
`TELEGRAM_AUTH_SECRET` để trống trong `.env.example`). Thiếu cấu hình không làm lỗi startup của
`data_processor`; không commit token hay secret thật vào repo.

1. Điền biến môi trường trong `.env` (hoặc Infisical), chỉ dùng giá trị thật ở môi trường chạy:
   - `TELEGRAM_BOT_TOKEN`: chỉ `data_processor` đọc.
   - `TELEGRAM_CHAT_ID`: ID chat vận hành (ví dụ nhóm riêng).
   - `TELEGRAM_USER_MAP`: JSON object ánh xạ ID Telegram dạng chuỗi sang ID tài khoản ứng dụng.
   - `TELEGRAM_AUTH_SECRET`: khóa nội bộ dùng chung giữa `data_processor` và `user_auth_service`.
   - `TELEGRAM_BOT_USERNAME` (tùy chọn): lọc lệnh `@ten_bot` trong nhóm.
   - `data_processor` gọi auth qua địa chỉ nội bộ Compose `http://user_auth_service:3001` và dùng
     cùng chính sách ghi `CORE_WRITE_ROLES` (mặc định `admin,manager`).
2. Vào `/config-device` bằng tài khoản `admin` hoặc `manager` để xem trạng thái sẵn sàng, bật/tắt
   thông báo, chọn bộ lọc mức độ (`warning`/`critical`), luật cảnh báo (6 luật theo schema chuẩn),
   báo phục hồi, lưu cấu hình và bấm **Gửi thử kết nối** (hoạt động cả khi thông báo tự động đang
   tắt, có giới hạn tần suất 30 giây). Danh sách lọc rỗng nghĩa là không gửi cảnh báo tương ứng;
   khi tắt sẽ ngừng cả gửi cảnh báo chủ động lẫn nhận lệnh bot.
3. Tài khoản `user` chỉ được xem trạng thái và cấu hình; gateway và giao diện chặn đổi cấu hình
   hoặc gửi thử.
4. Kiểm thử cô lập (không dùng token thật, không gửi tin thật, không điều khiển thiết bị thật):
   ```bash
   python3 -m unittest discover -s tests/contracts -v
   python3 -m unittest discover -s tests/unit -p 'test_telegram_settings*.py' -v
   python3 -m unittest discover -s tests/unit -p 'test_telegram_runtime*.py' -v
   cd apps/web && npm test && npm run lint && npm run build
   make config PIPELINE=1
   ```
   Sau khi ghép đủ cả 3 nhánh (`feat/telegram-alerts`, `feat/telegram-bot`, `feat/telegram-settings`)
   trên nhánh/worktree tích hợp, chạy lại thêm `test_telegram_client*.py`, `test_telegram_alerts*.py`,
   `test_telegram_bot*.py`, `test_telegram_access*.py`, `test_telegram_queries*.py`, `make test-all`
   và kiểm thử luồng xuyên suốt từ sự kiện cảnh báo tới phản hồi mô phỏng thiết bị.

### Đo tài nguyên một stack riêng

Dùng Compose project riêng để không lẫn container và volume của stack chính. Dừng simulator cho pha idle,
bật lại cho pha demo, và không khởi động `spark_batch` nếu chưa đo riêng batch. Script chỉ đọc metadata,
`docker stats`, kích thước writable layer và dung lượng trống của host; không đọc environment hay secret.

```bash
python3 scripts/measure_resources.py --project resource-20261207-204125-dev-small \
  --label idle-no-simulator --duration 60 --interval 5
python3 scripts/measure_resources.py --project resource-20261207-204125-dev-small \
  --label demo-1x1 --duration 60 --interval 5
```

Evidence `artifacts/resources/20261207-204125-dev-small/` (10 mẫu mỗi pha, toàn app + pipeline, cấu hình
1×1, không chạy scheduler batch):

| Pha | RAM đỉnh cộng các container | CPU trung bình | CPU đỉnh |
| --- | ---: | ---: | ---: |
| Idle, không simulator | 4.869.207.354 byte (≈4,54 GiB) | 64,929% (≈0,65 lõi) | 216,12% |
| Demo 1×1, 60 giây | 5.379.488.475 byte (≈5,01 GiB) | 220,73% (≈2,21 lõi) | 470,36% |

Sau demo, `hdfs dfs -du /iot` ghi 118.197 byte; các report còn lưu writable layer từng container và disk
trống trên host. Memory limit trong Compose đã được áp dụng và stack không OOM trong hai cửa sổ đo này,
nhưng chưa chốt budget vận hành dài hạn. Đây không phải số đo full demo 3×4, cũng không phải benchmark
E1–E5; cần một lượt full riêng trước khi đóng A01-07/A07-06.

Lệnh tương đương khi thiếu Make:

```bash
bash scripts/bootstrap.sh
docker compose --profile bigdata config -q
docker compose --profile bigdata up -d --build --wait --wait-timeout 180
python3 scripts/smoke_stack.py
docker compose --profile bigdata logs -f --tail=100
docker compose --profile '*' down
```

AI dùng `--profile bigdata --profile ai`. Nếu môi trường thiếu plugin buildx,
cài plugin hoặc dùng `DOCKER_BUILDKIT=0 COMPOSE_BAKE=false make up` với builder
legacy còn được Docker Engine hỗ trợ.

## Smoke test độc lập

```bash
make smoke
# Khi các image đã có cho đúng commit:
python3 scripts/smoke_stack.py --no-build
```

Script sinh project `greenhouse-smoke-<run-id>`, env/secret test riêng và cổng
host ngẫu nhiên. Không dùng database, credentials hay port của stack chính.
Nó build image; chờ sáu service healthy; kiểm tra web/SPA, đăng ký/đăng nhập,
auth/me, core health và rewrite /system/info qua gateway; từ chối anonymous,
token hỏng và refresh token gọi core. Sau đó ghi một giá trị cấu hình, kiểm
tra Redis AOF/everysec, tạo lại container Redis rồi core và đọc lại giá trị.
Cuối cùng kiểm tra log không chứa mật khẩu/token test.

Report nhỏ ở `artifacts/smoke/<run-id>/report.json` (ignored). Script dừng/xóa
container và network test, giữ volumes để có thể kiểm tra. `--keep-running`
giữ container khi cần debug; script không thực hiện thao tác xóa volume.

Đây là smoke HTTP/runtime, chưa thay cho browser E2E, kiểm thử đồng thời,
chịu lỗi Kafka/Spark hoặc nghiệm thu G1/G3. Chưa kiểm chứng bật bơm/ACK.

Crash test downlink dùng project/volume riêng và kiểm tra ranh giới at-least-once sau PUBACK nhưng
trước Kafka commit:

```bash
python3 scripts/fault_downlink.py
# hoặc make fault-downlink khi image mqtt_bridge/simulator đã build từ đúng source
```

Report nằm ở `artifacts/fault/<run-id>/report.json`. Script giữ volume, dừng/xóa container và network;
không chạy `down -v`. Nghiệm thu dựa trên hai lần nhận cùng command ID, kết quả thiết bị giống nhau và
consumer group hết lag sau restart; không suy ra exactly-once transport.

## Dữ liệu và rollback

Project chính vẫn tên `da_cnpm_242`. Giữ nguyên các key volume:
`redis_data`, `mongodb_data`, `data_processor_logs`, `postgres_data`,
`ai_service_data`. Không khai báo `container_name` cố định để project test
không đụng container chính. Redis bật AOF, fsync mỗi giây; điều này không cam
kết không mất dữ liệu khi mất điện trong khoảng chưa fsync.

Trước khi chuyển image của stack có dữ liệu cũ, lưu image ID/version đang dùng
và backup. Bản cũ dùng tag Redis/MongoDB trôi; không gắn volume được tạo bởi
version mới hơn vào version cũ hơn nếu chưa xác nhận tương thích. Đợt này chỉ
chạy volume test mới, không migrate dữ liệu người dùng.

```bash
mkdir -p artifacts/backups
docker compose --profile bigdata exec -T redis redis-cli --rdb /data/manual-backup.rdb
docker compose --profile bigdata cp redis:/data/manual-backup.rdb artifacts/backups/redis.rdb
docker compose --profile bigdata exec -T mongodb sh -c 'mongodump --username "$MONGO_INITDB_ROOT_USERNAME" --password "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin --archive --gzip' > artifacts/backups/mongodb.archive.gz
make down
```

Backup MongoDB lấy bằng công cụ database, không copy nóng file volume. Giữ
backup ngoài Git. Rollback code/image về bản đã ghi nhận và dùng đúng version
tương thích với volume/backup; không đổi project name hoặc xóa volume để sửa lỗi.

### Backup/restore Redis document store của core

Cấu hình, lịch tưới và lịch sử của `data_processor` nằm trong cây `core:document_store:v1`.
Lệnh dưới đây chỉ sao lưu/khôi phục đúng cây này, không `FLUSHDB` và không đụng các key cache/command khác:

```bash
mkdir -p artifacts/backups
docker compose --profile bigdata exec data_processor \
  python -m src.infrastructure.database.redis_document_store_backup backup /tmp/core-document.json
docker compose cp data_processor:/tmp/core-document.json artifacts/backups/core-document.json

# Restore mặc định từ chối nếu cây document hiện đang có dữ liệu (chỉ dùng --force khi chủ đích thay toàn bộ):
docker compose cp artifacts/backups/core-document.json data_processor:/tmp/core-document.json
docker compose --profile bigdata exec data_processor \
  python -m src.infrastructure.database.redis_document_store_backup restore /tmp/core-document.json
```

File backup có checksum SHA-256 và quyền `0600` khi tạo trực tiếp trên host; giữ ngoài Git.
