# ADR-0002: Contract v1.1 — envelope Kafka, phản hồi lệnh bơm, `source`, scope nhà kính

- Trạng thái: chấp nhận (A00, 2026-12-05). Đề xuất và bằng chứng: [docs/agents/proposals/contract-v1.1](../agents/proposals/contract-v1.1/README.md).
- Bổ sung ADR-0001; đóng mục "ACK MQTT↔Kafka (A02-04)" còn chờ ở đó.

## Quyết định

1. **Envelope Kafka `raw_envelope.v1`** (`schemas/raw_envelope.v1.schema.json`, `fixtures/raw_envelopes.json`).
   - Mọi producer ghi `iot.sensor.raw` đều dùng envelope này, kể cả replay/backfill ghi thẳng Kafka. Khi đó `ingest_channel ≠ mqtt` và các trường `mqtt_*` = null.
   - Kafka record key = trường `key`.
   - Consumer parse `payload` khi `payload_encoding = "text"` và `parse_error = null`. Mọi record khác vẫn vào bronze với `error_reason = parse_error`.
   - Topic actuator dùng cùng envelope, key `{gh}-{zone}` suy từ topic, `key_source = "topic"`.
2. **ACK MQTT↔Kafka**: PUBACK chỉ gửi sau khi Kafka xác nhận (`acks=all`, idempotent producer). Uplink là at-least-once; consumer loại trùng theo `message_id`. Bằng chứng ở task board A02-04.
3. **Hai nghĩa của "nguồn"**:
   - `ingest_channel` (envelope) là kênh đưa vào Kafka: `mqtt | replay | backfill`.
   - `source` (payload `sensor_event.v1`, tùy chọn) là nguồn do thiết bị khai: `simulator | replay | wokwi | device`; thiếu thì hiểu là `device`.
   - Redis latest và Cassandra lưu `source` của payload; Cassandra `sensor_readings` có thêm cột `source`.
4. **Trạng thái bơm tách khỏi kết quả lệnh.**
   - `pump_state.v1` chỉ còn `on | off`, retained, trên `…/actuator/pump/state` → Kafka `iot.actuator.state` (compacted) → Redis `…:actuator:pump:state`.
   - Lệnh đi trên Kafka `iot.actuator.commands` dưới dạng `pump_command.v1` nguyên văn (không envelope, vì do core tạo chứ không phải thiết bị), key `{gh}-{zone}`. *(Làm rõ khi triển khai A04-07, 2026-12-05.)*
   - Kết quả lệnh dùng schema mới `pump_command_result.v1`, đi trên `…/actuator/pump/result`, QoS 1, không retained → Kafka `iot.actuator.results` (3 partition, giữ 7 ngày, key `{gh}-{zone}`).
   - Mỗi `command_id` có đúng một kết quả `applied | rejected | expired | failed`; nhận trùng thì gửi lại nguyên văn kết quả cũ.
   - `reason` là mã cố định, bắt buộc khi `rejected`/`failed`.
   - `seq` dùng chung với state trong một boot.
   - Sửa thẳng v1 thay vì ra v2, vì chưa có consumer nào đọc `pump_state` từ Kafka hay Redis.
5. **Lệnh không có phản hồi**: quá `expires_at` mà core chưa nhận kết quả thì core ghi `cmd:{id}.status = failed`, `rejection_reason = no_result`. Thiết bị không gửi mã này. Không thêm trạng thái mới.
6. **Scope nhà kính (`water_level`) ở từng lớp**:

   | Lớp | Biểu diễn |
   | --- | --- |
   | Payload | `scope = "greenhouse"`, `zone_id = null` |
   | MQTT topic | `greenhouse/{gh}/_greenhouse/sensor/water_level` (`topology.greenhouse_scope_key`) |
   | Kafka key | `{gh}-water_level` |
   | Redis | `gh:{gh}:water_level:latest` (không có zone) |
   | Cassandra | `zone_id = '_greenhouse'` ở mọi bảng (zone_id nằm trong khóa, không được null) |
   | API `/bigdata/*` | Response `zone_id = null`. Tham số `zone` không bắt buộc với cảm biến scope greenhouse; có truyền thì bỏ qua |

7. **Múi giờ nhà kính** nằm trong catalog: `topology.timezone` (IANA, hiện là `Asia/Ho_Chi_Minh`), `catalog_version` 1.1.0. `active_hours_local` của ánh sáng tính theo múi giờ này. Simulator và Spark đọc từ catalog; `SIM_TZ_OFFSET_HOURS` và `GREENHOUSE_TZ` chỉ để ghi đè.
8. **Một bản CQL**: `packages/contracts/cql/schema.cql` là nguồn chuẩn duy nhất; `cassandra-init` copy file này lúc build. `bigdata/storage/cassandra/` chỉ chứa migration.
9. **Sửa nhỏ**:
   - `pump_command.v1`: `actor` là enum `user | schedule | auto`; `issued_at`/`expires_at` bắt buộc có timezone.
   - Redis latest: `water_level` thêm status `unknown`; `message_id` là "string ổn định qua retry", không bắt buộc UUID; `event_time` dùng định dạng cố định `yyyy-MM-ddTHH:mm:ss.SSSZ`.
10. **Tài liệu thiết kế không chép lại định nghĩa.** Mục 5 và 7 của `docs/design/bigdata-design.md` trỏ về `packages/contracts`; khi lệch, contract đúng.

## Phiên bản

`catalog_version` 1.1.0, `redis_keys.json` 1.1.0, OpenAPI 1.1.0, CQL v1.1.0. Schema JSON giữ số v1 (thay đổi trên v1 ghi ở mục 4 và 9).

## Hệ quả

- Bridge chưa forward topic actuator (A02-05); topic `iot.actuator.results` đã được tạo sẵn.
- Core cập nhật `cmd:{id}` theo result và ghi `no_result` khi quá hạn (A04-07).
- Spark Q2 ghi Cassandra với `source` và `_greenhouse` (A03-03, chờ storage của A01).
