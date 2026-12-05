# Spark streaming

Đọc Kafka `iot.sensor.raw` và ghi giá trị mới nhất của từng cảm biến vào Redis (Q5 serving). Core
đọc Redis qua `RedisLatestRepository`, nên `/api/sensors/snapshot` có số liệu thật.
Thiết kế gốc: [docs/design/bigdata-design.md](../../docs/design/bigdata-design.md) mục 6.

| Thư mục | Nội dung |
| --- | --- |
| `common/catalog.py` | Đọc `packages/contracts/sensor_catalog.json` thành bảng để broadcast join (không cần Spark) |
| `common/schemas.py` | Schema Spark của `raw_envelope.v1` và `sensor_event.v1` |
| `common/transforms.py` | `parse_readings`: kiểm tra, tính status, chuẩn hóa thời gian; `latest_per_key` |
| `streaming/redis_latest.py` | Ghi Redis theo `redis_keys.json` bằng Lua có điều kiện (không cần Spark) |
| `streaming/stream_processor.py` | Entrypoint `spark-submit`, query `q5_serving` |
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

## Bảo đảm

- Checkpoint offset Kafka ở volume `spark_checkpoints` (`/checkpoints/q5_serving`). Restart đọc tiếp
  từ checkpoint; batch chạy lại hay bản tin trễ không làm latest lùi thời gian (đã thử restart
  container: batch đánh số tiếp, giá trị không lùi).
- `Q5_STARTING_OFFSETS=latest` chỉ có tác dụng ở lần chạy đầu (chưa có checkpoint): bỏ qua backlog,
  vì serving chỉ cần bản mới nhất. `failOnDataLoss=false` cùng lý do.
- Redis lỗi thì batch lỗi, query dừng, container khởi động lại và chạy lại batch đó.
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

- Q1 bronze (HDFS), Q2 Cassandra, Q3 aggregate, Q4 alert, Q6 archive: chờ storage (A01). Q1/Q2 dùng
  lại `parse_readings`; loại trùng theo `message_id` (`dropDuplicatesWithinWatermark`) đặt ở đó, Q5
  không cần vì Lua đã bỏ bản cũ.
- Status `water_flow` theo trạng thái bơm: chờ bridge forward `iot.actuator.state`.
- Metrics pipeline vào `pipeline:metrics:latest` (A03-07).
- Chạy Spark cluster (master/worker) thay cho `local[2]` trong một container.
