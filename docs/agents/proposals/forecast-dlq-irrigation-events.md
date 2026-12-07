# Đề xuất contract: forecast serving, sensor DLQ và irrigation events

Trạng thái: **PROPOSED — chờ A00 duyệt**. Tài liệu này không thay đổi `packages/contracts/**`; chưa được dùng làm căn cứ để triển khai API hay ghi topic.

Phạm vi đề xuất: phần forecast còn lại của A01-05/A04-06, DLQ phục vụ A07-03, và nguồn ghi cho topic đã tồn tại `iot.irrigation.events`.

## 1. Forecast độ ẩm đất

### 1.1. Model được phục vụ

B3 đã ghi `models/soil_moisture/{version}/{persistence,linear_regression,random_forest,gbt}` và `report.json`, nhưng chưa chọn một pipeline phục vụ và chưa có cách phân biệt model ghi dở với model đầy đủ.

Đề xuất B3 ghi thêm manifest `models/soil_moisture/latest.json` **sau khi** mọi pipeline, predictions và report đã ghi xong. Serving chỉ nạp version trong manifest này, không chọn tên thư mục lớn nhất. Nếu manifest/pipeline/report thiếu hoặc checksum không khớp, giữ model đang chạy; nếu chưa có model nào thì trạng thái là `no_forecast`.

Ví dụ manifest:

```json
{
  "schema_version": 1,
  "model": "soil_moisture",
  "model_version": "20261206-a1b2c3d4e5",
  "algorithm": "gbt",
  "model_path": "hdfs://namenode:8020/iot/models/soil_moisture/20261206-a1b2c3d4e5/gbt",
  "report_path": "hdfs://namenode:8020/iot/models/soil_moisture/20261206-a1b2c3d4e5/report.json",
  "report_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "data_version": "4ef0c1a2f0d8275d0a6223c2ae3f24c6c61cbe98d859ce95c6e1a7d4f3b20011",
  "horizon_minutes": 30,
  "published_at": "2026-12-07T02:04:31.250Z"
}
```

`data_version` lấy nguyên `dataset.sha256` trong report B3. A00 cần chốt thuật toán chọn pipeline (ví dụ RMSE validation thấp nhất, persistence vẫn là baseline) và quy tắc cập nhật manifest nguyên tử trên HDFS. Không tự coi GBT thắng trên một backfill là lựa chọn vĩnh viễn.

### 1.2. CQL

Bảng hiện có có khóa `((greenhouse_id, zone_id), forecast_time)`, nên hai horizon phát cùng lúc sẽ ghi đè nhau; response cũng chưa đủ `data_version`, `horizon` và thởi điểm serving. Đề xuất sửa schema trước khi có writer production:

```sql
CREATE TABLE IF NOT EXISTS iot.soil_moisture_forecast (
  greenhouse_id text,
  zone_id text,
  forecast_time timestamp,       -- cuối bin 5 phút làm đầu vào
  target_time timestamp,         -- forecast_time + horizon
  horizon_minutes int,
  predicted double,
  model_version text,
  model_algorithm text,
  data_version text,             -- dataset.sha256 của model
  served_at timestamp,           -- giờ job ghi kết quả, UTC
  PRIMARY KEY ((greenhouse_id, zone_id), forecast_time, target_time)
) WITH CLUSTERING ORDER BY (forecast_time DESC, target_time ASC)
  AND default_time_to_live = 604800;
```

Nếu A00 chỉ muốn đúng một horizon 30 phút, có thể giữ khóa cũ nhưng vẫn cần các cột metadata và phải ghi rõ ràng giới hạn một horizon trong contract. Serving chạy lại cùng `(forecast_time, target_time, model_version)` phải upsert cùng giá trị; không suy ra dự báo từ dữ liệu test hay trả persistence như một model ML.

Job serving đọc bin 5 phút đã đủ dữ liệu, nạp manifest mới giữa các chu kỳ và ghi forecast định kỳ. Dữ liệu đầu vào thiếu/stale thì không ghi hàng mới. API không được tạo số thay thế.

### 1.3. `GET /api/bigdata/forecast/{gh}/{zone}`

Có forecast:

```json
{
  "status": "ok",
  "greenhouse_id": "gh01",
  "zone_id": "z1",
  "forecast_time": "2026-12-07T10:00:00.000Z",
  "target_time": "2026-12-07T10:30:00.000Z",
  "horizon_minutes": 30,
  "sensor_type": "soil_moisture",
  "unit": "%",
  "predicted": 41.275,
  "model_version": "20261206-a1b2c3d4e5",
  "model_algorithm": "gbt",
  "data_version": "4ef0c1a2f0d8275d0a6223c2ae3f24c6c61cbe98d859ce95c6e1a7d4f3b20011",
  "served_at": "2026-12-07T10:00:04.118Z",
  "data_origin": "simulator"
}
```

Không có forecast hợp lệ: HTTP 200 với `status: "no_forecast"`, `forecast: null`, `greenhouse_id`, `zone_id`, `server_time`; có thể kèm `reason` là `model_unavailable`, `insufficient_input` hoặc `input_stale` nếu serving biết chắc. Không trả `predicted: 0`, không lấy dự báo cũ làm dự báo hiện tại. Forecast quá hạn do serving ngừng phải có `status: "stale"` và vẫn kèm timestamp. Gh/zone sai trả 400/404 theo convention hiện có; Cassandra/model store lỗi trả 503, không đổi thành `no_forecast`.

Nghiệm thu đề xuất: tắt serving thì UI hiện no-forecast/stale; bật serving với model thật thì giá trị Cassandra và API khớp; đổi `latest.json` thì response đổi cả `model_version`; chạy lại một chu kỳ không tạo thêm hàng logic; `/bigdata` hiển thị model/data version, target time, horizon và stale rõ ràng.

## 2. Kafka `iot.sensor.deadletter`

### 2.1. Producer và ranh giới

Đề xuất một bước DLQ trong Spark dùng chung kết quả validate của `parse_readings`: mọi bản `quality=invalid` được ghi DLQ một lần logic, còn Q1 vẫn lưu nguyên mọi Kafka record. Không gửi lỗi Cassandra/Redis/HDFS tạm thởi vào DLQ rồi bỏ offset; lỗi đích ghi phải làm batch thất bại để replay.

Key Kafka: `device_id` nếu suy ra được, nếu không dùng key envelope/topic gốc. Value theo schema mới `sensor_dead_letter.v1`, `additionalProperties: false`.

### 2.2. Schema đề xuất

Các trường bắt buộc:

- `schema_version`: hằng `1`.
- `dead_letter_id`: SHA-256 của `sensor_dead_letter.v1`, source topic/partition/offset và processor name; ổn định khi retry.
- `dead_lettered_at`: ISO-8601 UTC, giờ ghi DLQ.
- `source`: `topic`, `partition`, `offset`, `kafka_timestamp`, `key_base64` (null nếu không có key).
- `original`: `encoding` (`base64`), `value_base64` là nguyên value Kafka nguồn, `value_bytes`, `value_sha256`. Lưu nguyên envelope, không chỉ phần payload đã parse.
- `failure`: `stage` (`envelope`, `payload`, `catalog`, `temporal`), `code` dùng cùng `error_reason` của transform, `message` ngắn không chứa stack trace.
- `event`: `message_id`, `device_id`, `event_time`, `ingest_time`, đều nullable vì bản hỏng có thể không parse được.
- `processor`: `application`, `query`, `code_version`.

Ví dụ value (base64 rút gọn chỉ để minh họa; fixture thật phải là chuỗi đầy đủ):

```json
{
  "schema_version": 1,
  "dead_letter_id": "5f0e2e425c1a620a51b85e9abae4e80a9c833eb53f257c8bca65b7d697a3c1f36d",
  "dead_lettered_at": "2026-12-07T10:05:00.125Z",
  "source": {
    "topic": "iot.sensor.raw",
    "partition": 2,
    "offset": 1042,
    "kafka_timestamp": "2026-12-07T10:04:58.900Z",
    "key_base64": "Z2gwMS16MS10ZW1wZXJhdHVyZQ=="
  },
  "original": {
    "encoding": "base64",
    "value_base64": "eyJlbnZlbG9wZV92ZXJzaW9uIjoxLC4uLn0=",
    "value_bytes": 612,
    "value_sha256": "a5e28fd8d5f2f4142c185c4ec65a185f97a31a1a00426a0e3d9aa398f1d21c8c9b71"
  },
  "failure": {
    "stage": "payload",
    "code": "invalid_schema",
    "message": "Thiếu trường value"
  },
  "event": {
    "message_id": "e2e-invalid-0007",
    "device_id": "gh01-z1-temperature",
    "event_time": "2026-12-07T10:04:58.000Z",
    "ingest_time": "2026-12-07T10:04:58.900Z"
  },
  "processor": {
    "application": "stream_processor",
    "query": "q_invalid_deadletter",
    "code_version": "git-commit-sha"
  }
}
```

Delivery là at-least-once; consumer dedup theo `dead_letter_id`. Nếu ghi DLQ lỗi thì micro-batch phải lỗi, không commit như thể đã xử lý. Contract test cần fixture malformed không có event metadata, invalid UTF-8/base64, duplicate cùng source offset và đối chiếu SHA-256 nguyên value.

## 3. Kafka `iot.irrigation.events`

### 3.1. Nguồn ghi

Đề xuất một projector duy nhất đọc ba topic hiện có `iot.actuator.commands`, `iot.actuator.results`, `iot.actuator.state`, rồi phát sự kiện chuẩn hóa vào `iot.irrigation.events`. Không để nhiều API worker trực tiếp tạo các event giống nhau. Q6 vẫn archive ba topic gốc; topic mới dành cho consumer nghiệp vụ cần một stream thống nhất, không thay thế nguồn gốc.

Key `{gh}-{zone}`. Event ID suy ra từ source topic/partition/offset nên projector restart hay scale vẫn tạo cùng ID. Một projector group dùng manual offset/commit sau khi Kafka đích ACK; không hứa exactly-once transport.

### 3.2. `irrigation_event.v1`

Trường bắt buộc: `schema_version=1`, `event_id`, `event_type`, `event_time`, `observed_at`, `greenhouse_id`, `zone_id`, `actor` (nullable), `command_id` (nullable), `correlation_id` (nullable), `source`, `details`.

- `event_type`: `command.issued`, `command.finished`, `pump.state_changed`.
- `source`: `topic`, `partition`, `offset`; cho phép truy về Q6/bronze.
- `command.issued.details`: `action`, `duration_s`, `issued_at`, `expires_at`.
- `command.finished.details`: `result`, `reason`, `boot_id`, `seq`.
- `pump.state_changed.details`: `state`, `boot_id`, `seq`.
- `observed_at` là giờ projector xử lý; `event_time` lấy từ bản gốc. `actor` của result/state có thể null; projector tra `cmd:{command_id}` chỉ để bổ sung nếu contract cho phép, không bắt buộc để tránh phụ thuộc TTL Redis.

Ví dụ:

```json
{
  "schema_version": 1,
  "event_id": "6a37efcb2c3de3153ddad196b36b26d2f886a19059a2e25a3175d1024f7ce923a4d4",
  "event_type": "command.finished",
  "event_time": "2026-12-07T10:10:01.025Z",
  "observed_at": "2026-12-07T10:10:01.140Z",
  "greenhouse_id": "gh01",
  "zone_id": "z1",
  "actor": "user",
  "command_id": "2c2476e2-f8ce-4b0f-b77e-4b8a6a778b55",
  "correlation_id": "ui-20261207-171000",
  "source": {"topic": "iot.actuator.results", "partition": 1, "offset": 903},
  "details": {"result": "applied", "reason": null, "boot_id": "boot-42", "seq": 18}
}
```

Cần conditional schema bắt buộc đúng `details` theo `event_type`, fixture cho cả ba loại, test restart/projector duplicate và test result/state thiếu command gốc. Không nhét lịch tưới hay alert vào enum này nếu chưa có producer và semantics riêng.

## 4. Việc A00 cần quyết trước khi mở implementation

1. Chốt khóa/CQL forecast, quy tắc chọn model và định dạng manifest active.
2. Chốt mã HTTP/schema `no_forecast` và `stale`, rồi version hóa OpenAPI trước khi web làm.
3. Chốt tên schema, producer và failure codes của DLQ; thêm fixtures/contract tests trước E2E A07-03.
4. Chốt projector là service nào, offset policy và conditional schemas của `iot.irrigation.events`.
5. Ghi rõ delivery/dedup trong ADR; không tuyên bố exactly-once từ producer idempotence đơn thuần.
