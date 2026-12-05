# Spark streaming

Đọc Kafka `iot.sensor.raw` bằng hai query độc lập trong cùng một ứng dụng:

- **Q5 serving**: giá trị mới nhất của từng cảm biến vào Redis. Core đọc Redis qua
  `RedisLatestRepository`, nên `/api/sensors/snapshot` có số liệu thật.
- **Q2 raw**: mọi bản ghi hợp lệ vào Cassandra `iot.sensor_readings` (lịch sử 30 ngày, nguồn cho API
  readings và batch).
Thiết kế gốc: [docs/design/bigdata-design.md](../../docs/design/bigdata-design.md) mục 6.

| Thư mục | Nội dung |
| --- | --- |
| `common/catalog.py` | Đọc `packages/contracts/sensor_catalog.json` thành bảng để broadcast join (không cần Spark) |
| `common/schemas.py` | Schema Spark của `raw_envelope.v1` và `sensor_event.v1` |
| `common/transforms.py` | `parse_readings`: kiểm tra, tính status, chuẩn hóa thời gian; `latest_per_key` (Q5); `cassandra_rows` (Q2) |
| `streaming/redis_latest.py` | Ghi Redis theo `redis_keys.json` bằng Lua có điều kiện (không cần Spark) |
| `streaming/stream_processor.py` | Entrypoint `spark-submit`, query `q5_serving` và `q2_raw_cassandra` |
| `streaming/verify_q2.py` | Đối chiếu Kafka ↔ Cassandra: bản valid nào thiếu, `message_id` nào có nhiều dòng |
| [infra/spark](../../infra/spark/) | Image `spark:3.5.7-python3` + connector Kafka (sha256 ghim trong `connectors.txt`) |

## Chạy

```bash
make up MODE=pipeline                 # simulator → MQTT → bridge → Kafka → Spark → Redis
make up MODE=bigdata PIPELINE=1       # thêm web/gateway/auth/core
docker compose --profile pipeline logs -f spark_streaming
docker compose --profile pipeline exec redis redis-cli hgetall gh:gh01:z:z1:latest:temperature
```

Spark UI: `http://localhost:${SPARK_UI_PUBLISH_PORT:-4040}` (tab Structured Streaming).

## Xử lý mỗi micro-batch (5 s)

1. Parse envelope; chỉ parse payload khi `payload_encoding = text`.
2. Kiểm tra theo thứ tự, gắn lỗi đầu tiên vào `error_reason`, `quality = invalid`:
   `invalid_envelope`, lỗi parse của bridge (`invalid_json`, …), `invalid_schema` (thiếu field
   hoặc sai kiểu), `unsupported_schema_version`, `unknown_sensor_type`, `scope_mismatch`,
   `unit_mismatch`, `out_of_range`, `naive_timestamp`, `invalid_timestamp`, `future_event` (event_time
   vượt hiện tại quá `MAX_FUTURE_S`, mặc định 60 s).
3. Status theo catalog (critical → warning → normal). Ánh sáng ngoài khung 07:00–17:00 giờ
   nhà kính (`topology.timezone` của catalog) là `normal`. `water_flow` là `unknown`, vì quy tắc của nó cần trạng thái bơm cùng
   thời điểm, mà luồng này chưa có.
4. `max_by` lấy bản valid mới nhất mỗi (gh, zone, sensor) theo `(event_time, seq, message_id)`.
5. Ghi Redis: mỗi key một lệnh Lua, chỉ ghi khi `event_time` mới hơn, hoặc bằng nhau mà `seq` lớn hơn
   (quy tắc của contract). Thêm zone vào `gh:{gh}:active_zones`. Key không có TTL; độ mới do client
   tính theo `stale_after_s` của catalog.

Bản ghi invalid không vào Redis; số lượng theo `error_reason` có trong log mỗi batch.

## Q2: Cassandra `iot.sensor_readings`

Cùng `parse_readings`, rồi `cassandra_rows` lấy bản valid và ghi bằng Spark Cassandra Connector
(append = upsert). Khóa `((greenhouse_id, zone_id, sensor_type, day), event_time, message_id)` có
`message_id`, nên batch chạy lại hay bản tin trùng (at-least-once) chỉ ghi đè đúng dòng cũ với cùng giá
trị: không cần state dedup trong Spark. Cảm biến scope nhà kính lưu `zone_id = '_greenhouse'`, `day`
là ngày UTC của `event_time`, `source` lấy từ payload (ADR-0002).

```bash
docker compose --profile pipeline exec cassandra cqlsh -e \
  "SELECT event_time, value, status FROM iot.sensor_readings WHERE greenhouse_id='gh01' AND zone_id='z1'
   AND sensor_type='temperature' AND day='2026-12-05' LIMIT 5"
# Đối chiếu Kafka ↔ Cassandra (container riêng, thoát 0 khi thiếu = 0 và trùng = 0):
docker compose --profile pipeline run --rm --no-deps spark_streaming \
  /opt/spark/bin/spark-submit --master 'local[2]' /opt/app/streaming/verify_q2.py --window-min 60
```

Đã đo trên stack thật (2026-12-05): lần chạy đầu từ `earliest` ghi 217.997 bản ghi (đọc bù khoảng
16.000 dòng/s, batch 50.000); `verify_q2` trên 48 giờ: thiếu 0, trùng 0. Ghi lại toàn bộ 219.830 dòng
từ Kafka lần nữa (giả lập replay) chỉ làm bảng tăng đúng bằng dữ liệu mới đến trong lúc chạy; đối
chiếu lại vẫn thiếu 0, trùng 0. Restart container: Q2 đọc tiếp từ checkpoint (batch 27 → 28).

## Bảo đảm

- Checkpoint offset Kafka ở volume `spark_checkpoints` (`/checkpoints/q5_serving`,
  `/checkpoints/q2_raw_cassandra`), mỗi query một thư mục. Restart đọc tiếp từ checkpoint; batch chạy
  lại hay bản tin trễ không làm latest lùi thời gian và không tạo dòng Cassandra trùng.
- `Q2_STARTING_OFFSETS=earliest` (lần chạy đầu) lấy lại lịch sử còn trong Kafka (7 ngày). Q2 dùng
  `failOnDataLoss=true`: offset đã hết retention nghĩa là mất lịch sử thật, nên query dừng để người vận
  hành biết; đặt `Q2_FAIL_ON_DATA_LOSS=false` nếu chấp nhận khoảng trống đó.
- Một query lỗi thì cả tiến trình thoát mã ≠ 0 và container khởi động lại; hai query đọc tiếp từ
  checkpoint riêng.
- `Q5_STARTING_OFFSETS=latest` chỉ có tác dụng ở lần chạy đầu (chưa có checkpoint): bỏ qua backlog,
  vì serving chỉ cần bản mới nhất. `failOnDataLoss=false` cùng lý do.
- Redis hoặc Cassandra lỗi thì batch lỗi, query dừng, container khởi động lại và chạy lại batch đó.
- Healthcheck dựa trên file heartbeat, file này được chạm mỗi 10 s khi query còn chạy. Kafka ngừng
  thì query vẫn chạy và chờ, nên container vẫn healthy; xem log hoặc Spark UI.

## Cấu hình

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `KAFKA_BOOTSTRAP_SERVERS`, `KAFKA_SENSOR_TOPIC` | `kafka:9092`, `iot.sensor.raw` | Nguồn |
| `REDIS_HOST`/`PORT`/`DB`/`PASSWORD` | `redis`/`6379`/`0`/trống | Đích, cùng DB với core |
| `GREENHOUSE_TZ` | theo catalog | Ghi đè múi giờ khung hoạt động của ánh sáng; mặc định `topology.timezone` |
| `Q5_STARTING_OFFSETS` | `latest` | Lần chạy đầu: `latest` hoặc `earliest` |
| `TRIGGER_INTERVAL`, `MAX_OFFSETS_PER_TRIGGER` | `5 seconds`, `200000` | Micro-batch |
| `MAX_FUTURE_S` | `60` | Ngưỡng `future_event` |
| `CHECKPOINT_DIR` | `/checkpoints` | Thư mục checkpoint |
| `Q5_ENABLED`, `Q2_ENABLED` | `true` | Bật/tắt từng query |
| `CASSANDRA_HOST`/`PORT`, `CASSANDRA_KEYSPACE`, `CASSANDRA_READINGS_TABLE` | `cassandra`/`9042`, `iot`, `sensor_readings` | Đích của Q2 |
| `Q2_STARTING_OFFSETS` | `earliest` | Lần chạy đầu của Q2 |
| `Q2_MAX_OFFSETS_PER_TRIGGER` | `50000` | Kích thước batch tối đa khi đọc bù |
| `Q2_FAIL_ON_DATA_LOSS` | `true` | Dừng khi offset đã hết retention |

## Test

```bash
make test-bigdata   # phần không cần Spark; test Spark và Lua tự bỏ qua
make test-spark     # build image, chạy test transform Spark bên trong image
# Lua với Redis thật, dùng container tạm (test chạy FLUSHDB trên DB đó):
docker run --rm -d -p 127.0.0.1:16379:6379 --name redis-test redis:7.2.4
REDIS_TEST_URL=redis://127.0.0.1:16379/15 python3 -m unittest bigdata/tests/test_redis_latest.py -v
docker rm -f redis-test
```

## Chưa làm

- Q1 bronze (HDFS, chờ A01), Q3 aggregate 1 phút (cần dedup theo `message_id` trước khi đếm), Q4 alert,
  Q6 archive. Q1 dùng lại `parse_readings` và giữ cả bản invalid kèm `error_reason`.
- Status `water_flow` theo trạng thái bơm: chờ bridge forward `iot.actuator.state`.
- Metrics pipeline vào `pipeline:metrics:latest` (A03-07).
- Chạy Spark cluster (master/worker) thay cho `local[2]` trong một container.
