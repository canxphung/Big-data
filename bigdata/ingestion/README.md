# Bridge MQTT ↔ Kafka

Uplink: bản tin cảm biến `greenhouse/+/+/sensor/+` → Kafka `iot.sensor.raw`; trạng thái bơm
`…/actuator/pump/state` → `iot.actuator.state` (compacted); kết quả lệnh `…/actuator/pump/result` →
`iot.actuator.results`; ground truth của simulator `sim/ground_truth` → `iot.sim.ground_truth` (ADR-0008).
Bridge không validate nghiệp vụ: mọi payload, kể cả JSON hỏng, được bọc nguyên byte trong một
envelope rồi ghi Kafka; Spark chịu trách nhiệm kiểm tra schema, khoảng giá trị, trùng, trễ.
Thiết kế gốc: [bigdata-design.md mục 5](../../docs/design/bigdata-design.md), kế hoạch mục 5.3–5.4.

## Chạy

```bash
make up MODE=pipeline                     # mosquitto, kafka, kafka_init, mqtt_bridge, simulator
docker compose --profile pipeline logs -f mqtt_bridge
docker compose --profile pipeline exec mqtt_bridge python -m mqtt_bridge.verify --duration 60
```

Ngoài Docker (cần Python 3.10+ và `pip install -r requirements.txt`):

```bash
cd bigdata/ingestion
MQTT_HOST=localhost KAFKA_BOOTSTRAP_SERVERS=localhost:9094 python -m mqtt_bridge
```

Bridge thoát mã 2 nếu topic Kafka chưa tồn tại (`kafka_init` tạo topic), mã 1 nếu gặp lỗi không
phục hồi được. Trong cả hai trường hợp nó không ACK tin nào chưa vào Kafka.

## Cấu hình (biến môi trường)

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `MQTT_HOST` / `MQTT_PORT` | `localhost` / `1883` | Broker |
| `MQTT_USERNAME` / `MQTT_PASSWORD` / `MQTT_TLS` | trống / trống / `false` | Cho broker cloud (R4) |
| `BRIDGE_CLIENT_ID` | `bridge-uplink-1` | Phải cố định: broker giữ session theo ID này |
| `BRIDGE_MQTT_TOPIC` | `greenhouse/+/+/sensor/+` | Topic subscribe (QoS 1) |
| `BRIDGE_SHARE_GROUP` | trống | Đặt tên nhóm để dùng `$share/<nhóm>/...`; mặc định tắt (xem Giới hạn) |
| `BRIDGE_RECEIVE_MAXIMUM` | `1000` | Số tin chưa ACK tối đa broker gửi tới bridge (backpressure) |
| `BRIDGE_SESSION_EXPIRY_S` | `604800` | Broker giữ session bao lâu khi bridge offline |
| `KAFKA_BOOTSTRAP_SERVERS` | `localhost:9094` | `kafka:9092` trong Docker |
| `BRIDGE_KAFKA_TOPIC` | `iot.sensor.raw` | Topic đích của bản tin cảm biến |
| `BRIDGE_ACTUATOR_UPLINK` | `true` | Subscribe thêm `greenhouse/+/+/actuator/pump/{state,result}` (QoS 1) |
| `BRIDGE_KAFKA_STATE_TOPIC`, `BRIDGE_KAFKA_RESULT_TOPIC` | `iot.actuator.state`, `iot.actuator.results` | Topic đích của state/result |
| `BRIDGE_GROUND_TRUTH_UPLINK` | `true` | Subscribe thêm `sim/ground_truth` (QoS 1) → `iot.sim.ground_truth`; key là topic (topic 1 partition, giữ thứ tự) |
| `BRIDGE_DOWNLINK` | `true` | Chuyển lệnh bơm Kafka → MQTT |
| `BRIDGE_KAFKA_COMMAND_TOPIC`, `BRIDGE_DOWNLINK_GROUP` | `iot.actuator.commands`, `bridge-downlink` | Nguồn lệnh và consumer group |
| `KAFKA_SECURITY_PROTOCOL` / `KAFKA_SASL_*` | trống | Cho Kafka cloud (`SASL_SSL`, `PLAIN`, user, password) |
| `BRIDGE_SOURCE` | `mqtt` | Giá trị `ingest_channel` trong envelope (`mqtt`, `replay`, `backfill`) |
| `BRIDGE_MAX_PAYLOAD_BYTES` | `65536` | Lớn hơn thì chỉ giữ 1 KiB đầu + sha256 |
| `BRIDGE_METRICS_PORT` | `9108` | `/metrics`, `/healthz`; `0` để tắt |
| `BRIDGE_STATS_INTERVAL_S` | `30` | Chu kỳ log thống kê |
| `SENSOR_CATALOG_PATH` | tự tìm | Lấy `greenhouse_scope_key` để suy key từ topic |

## Envelope v1

Contract: [raw_envelope.v1.schema.json](../../packages/contracts/schemas/raw_envelope.v1.schema.json),
fixture `packages/contracts/fixtures/raw_envelopes.json`, quyết định ở ADR-0002. Test bridge kiểm mọi
nhánh của `build_envelope` theo schema đó.

Mỗi Kafka record có value là JSON dưới đây. Key: `device_id` với bản tin cảm biến; `{gh}-{zone}` suy từ
topic với state/result của bơm (`key_source = "topic"`), để compaction giữ trạng thái mới nhất mỗi
zone. State là retained: mỗi lần subscribe lại broker gửi lại bản retained (`mqtt_retain = true`);
consumer bỏ bản cũ theo `(event_time, seq)`.

```json
{
  "envelope_version": 1,
  "ingest_time": "2026-12-03T08:00:05.410Z",
  "ingest_channel": "mqtt",
  "bridge_id": "bridge-uplink-1",
  "mqtt_topic": "greenhouse/gh01/z2/sensor/soil_moisture",
  "mqtt_qos": 1,
  "mqtt_retain": false,
  "mqtt_dup": false,
  "key": "gh01-z2-soil_moisture",
  "key_source": "payload",
  "parse_error": null,
  "payload_encoding": "text",
  "payload_bytes": 312,
  "payload_truncated": false,
  "payload": "{\"schema_version\":1,\"message_id\":\"...\",\"device_id\":\"gh01-z2-soil_moisture\",...}"
}
```

| Trường | Ý nghĩa |
| --- | --- |
| `ingest_time` | Giờ bridge nhận (UTC, ms). Không dùng giá trị thiết bị gửi |
| `ingest_channel` | Kênh đưa bản tin vào Kafka (`mqtt`). Khác `source` trong payload, là nguồn do thiết bị tự khai (`simulator`, …) |
| `key`, `key_source` | `payload`: `device_id` hợp lệ trong payload. `topic`: payload hỏng, suy từ topic (`{gh}-{zone}-{type}`, scope nhà kính là `{gh}-{type}`). `mqtt_topic`: topic lạ, dùng nguyên topic |
| `parse_error` | `null`, `invalid_json` (kể cả NaN/Infinity), `not_object`, `invalid_utf8`, `payload_too_large`. Chỉ là thông tin tối thiểu, không phải kết quả validate |
| `payload_encoding`, `payload` | `text`: đúng chuỗi UTF-8 đã nhận. `base64`: payload không phải UTF-8 hoặc bị cắt |
| `payload_truncated`, `payload_sha256` | Payload vượt `BRIDGE_MAX_PAYLOAD_BYTES`: giữ 1 KiB đầu và sha256 của bản gốc |

Spark lấy payload bằng `from_json(payload)` khi `payload_encoding = "text"`. Bronze ghi kèm Kafka
topic/partition/offset. Hàm `mqtt_bridge.envelope.decode_payload` trả lại đúng byte gốc.

Lý do dùng chuỗi `payload` thay vì nhúng object JSON: giữ nguyên từng byte (thứ tự key, khoảng
trắng, `41.30`), và JSON hỏng vẫn đi được cùng một đường.

## Downlink lệnh bơm

Core ghi `pump_command.v1` nguyên văn (không envelope) vào `iot.actuator.commands`, key `{gh}-{zone}`.
Bridge publish lên `greenhouse/{gh}/{zone}/cmd/pump` (QoS 1, không retained) và **chỉ commit offset
sau khi broker PUBACK**. Không có PUBACK sau 15 giây thì gửi lại; crash giữa PUBACK và commit cũng
gây gửi lại. Thiết bị chống trùng theo `command_id`, nên gửi lại không làm bơm chạy hai lần.
Lệnh xử lý tuần tự, nên thứ tự lệnh trong một zone được giữ. Group chưa có committed offset bắt đầu
từ `earliest` để crash trước commit đầu tiên không làm mất lệnh; lệnh hết hạn vẫn được thiết bị trả
`expired`, không được áp dụng. Poll Kafka có timeout dương giới hạn 100 ms để consumer hoàn tất rebalance
và nhận lệnh trên Kafka thật.

Lệnh không dựng được topic (không phải JSON, thiếu `command_id`, ID sai mẫu `ghNN`/`zN`, hay chứa `+`,
`#`, `/`) bị bỏ qua và đếm ở `bridge_downlink_commands_invalid`. Lệnh đã hết hạn vẫn được chuyển, để
thiết bị trả `expired` thay vì core phải chờ tới `no_result`. Metrics:
`bridge_downlink_commands_{forwarded,invalid,republished,pending}`.

## Bảo đảm giao nhận

Uplink là **at-least-once**, theo cách "ACK MQTT sau khi Kafka xác nhận" ở kế hoạch mục 5.4:

1. Bridge kết nối MQTT v5 với `clean_start=False` và `SessionExpiryInterval`, nên broker giữ
   subscription và tin QoS 1 chưa ACK khi bridge tắt hoặc crash.
2. `manual_ack=True`: bridge chỉ gửi PUBACK sau khi Kafka xác nhận record (`acks=all`,
   idempotent producer), và gửi đúng thứ tự nhận.
3. `message.timeout.ms=0`: producer không bao giờ tự bỏ tin. Kafka ngừng thì tin nằm chờ trong
   producer, broker không nhận được ACK nên ngừng gửi khi đạt `BRIDGE_RECEIVE_MAXIMUM` và xếp phần
   còn lại vào hàng đợi session.
4. Tin nhận ở kết nối MQTT cũ không bao giờ được ACK trên kết nối mới (packet id có thể bị dùng
   lại). Broker gửi lại chúng, nên Kafka có thể có bản trùng; Spark loại trùng theo
   `(device_id, boot_id, message_id)`.
5. Lỗi vĩnh viễn (topic không tồn tại, không có quyền, lỗi fatal của idempotent producer, broker
   từ chối subscribe) làm bridge dừng với mã 1 thay vì bỏ qua tin.

Crash ở bất kỳ điểm nào cũng chỉ gây trùng, không mất: trước khi Kafka xác nhận thì tin chưa
được ACK; sau khi Kafka xác nhận mà chưa kịp ACK thì broker gửi lại một bản trùng.

### Giới hạn (bảo đảm chỉ đúng trong các điều kiện này)

- **Hàng đợi broker có giới hạn.** Mosquitto đang đặt `max_queued_messages 10000` cho mỗi client
  ([mosquitto.conf](../../infra/mosquitto/mosquitto.conf)). Khi Kafka hoặc bridge ngừng, broker giữ
  được khoảng 1.000 tin đang chờ ACK + 10.000 tin trong hàng đợi. Ở profile demo (16,7 msg/s) là
  khoảng 11 phút; ở profile load (~6.900 msg/s) chỉ khoảng 1,6 giây. Quá giới hạn broker sẽ bỏ tin;
  bridge công bố bộ đếm `$SYS/broker/publish/messages/dropped` của broker ở `/metrics`.
- **Session phải còn.** Broker mất volume `mosquitto_data` hoặc session hết hạn thì tin đang giữ
  mất theo. Bridge log `ERROR` và tăng `bridge_mqtt_session_lost_total` khi nối lại mà không còn
  session.
- **Tin gửi trước lần subscribe đầu tiên** của một client ID mới không được giữ. Compose cho
  simulator chờ bridge healthy để tránh trường hợp này.
- **Kafka RF=1** ở local: mất ổ đĩa broker Kafka là mất dữ liệu đã ACK.
- **Shared subscription** chưa bật mặc định: chưa kiểm chứng broker giữ tin cho nhóm `$share` khi
  mọi bridge cùng offline (kế hoạch mục 5.4).

## Metrics và health

`GET :9108/healthz` trả `200` khi đang kết nối MQTT và chưa gặp lỗi fatal. Kafka ngừng không làm
bridge "unhealthy", vì restart không giúp gì; xem `kafka_up`, `pending`, `oldest_pending_s`.

`GET :9108/metrics` (định dạng Prometheus) gồm: `bridge_mqtt_messages_received_total`,
`bridge_kafka_messages_delivered_total`, `bridge_mqtt_acks_sent_total`, `bridge_pending_messages`,
`bridge_oldest_pending_seconds`, `bridge_delivery_latency_seconds_sum/count`, `bridge_parse_errors_total{reason}`,
`bridge_mqtt_stale_unacked_total`, `bridge_mqtt_session_lost_total`, `bridge_kafka_up`,
`bridge_broker_dropped_messages`. Log `stats ...` mỗi 30 giây có cùng số liệu.

## Đối chiếu MQTT ↔ Kafka

`python -m mqtt_bridge.verify --duration N` mở một subscriber MQTT độc lập, ghi định danh mọi tin
(`message_id`, hoặc sha256 nếu payload hỏng) trong N giây, rồi đọc Kafka từ watermark lúc bắt đầu và
báo số tin thiếu, số bản trùng và độ trễ `ingest_time − event_time`. Thoát 0 khi không thiếu tin.
Trong lúc chạy có thể tắt bridge hoặc Kafka để kiểm tra; chạy bằng container riêng để không bị
dừng theo bridge:

```bash
docker compose --profile pipeline run --rm --no-deps --entrypoint python mqtt_bridge \
  -m mqtt_bridge.verify --duration 150 --idle-timeout 90
```

## Backfill

`python -m mqtt_bridge.backfill` (service `backfill`, profile `backfill`, cùng image bridge, có thêm gói
`greenhouse_sim`) sinh lịch sử bằng simulator theo giờ mô phỏng rồi ghi thẳng Kafka, bỏ qua MQTT, với cùng envelope
(`build_envelope`, `ingest_channel = backfill`, `bridge_id = backfill-{run_id}`):

| Topic | Nội dung |
| --- | --- |
| `backfill.{run_id}.sensor.raw` | Bản tin cảm biến (3 partition, key `device_id`) |
| `backfill.{run_id}.sim.ground_truth` | Nhãn lỗi |
| `backfill.{run_id}.manifest` | Một bản, ghi sau khi Kafka xác nhận mọi bản tin: spec, seed, số bản, silver kỳ vọng mỗi ngày, offset |

Topic đã có dữ liệu thì dừng (không trộn hai lần sinh). Lỗi giao bất kỳ thì thoát 1, không có manifest, job nạp từ
chối lượt đó. Trạng thái bơm không ghi (đếm trong manifest). Q1–Q6 không đọc các topic này.

```bash
make backfill RUN_ID=bf-1d-small START=2026-11-16 DAYS=1 GREENHOUSES=1 ZONES=2
```

## Test

```bash
make test-bigdata   # không cần broker, paho hay confluent-kafka
```

## Chưa làm

- Đo throughput dài hạn ở profile medium/load (A02-06). Mới đo burst: 50.000 tin QoS 1 được giao
  vào Kafka trong 6,3 giây (~7.900 msg/s, một tiến trình bridge, WSL2), bên gửi là điểm nghẽn.
- Báo cáo crash đầy đủ gồm cả downlink (A02-07).
