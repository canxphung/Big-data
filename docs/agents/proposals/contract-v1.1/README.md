# Đề xuất contract v1.1 — gửi A00

- Ngày: 2026-12-05. Base: `bf33da2` + workspace (bridge `bigdata/ingestion` chưa commit).
- Trạng thái: **đã duyệt toàn bộ (A00, 2026-12-05)**, ghi thành [ADR-0002](../../../adr/0002-contract-v1.1.md). Câu hỏi
  mở chốt theo đề xuất: sửa thẳng `pump_state.v1`; lệnh không có phản hồi ghi `failed` / `no_result`; đổi tên thành
  `ingest_channel`.
- Bản nháp đã chuyển vào `packages/contracts` (schema, `fixtures/raw_envelopes.json`, `fixtures/pump_messages.json`) và
  được `tests/contracts` kiểm. Tài liệu này giữ lại làm hồ sơ lý do; định nghĩa đúng là bản trong contract.

Mục 1–3 chặn việc tiếp theo: A03 (Spark Q1/Q2/Q5 đọc `iot.sensor.raw`), A02-05 (downlink, trạng thái bơm), A04-07 (command/ACK ở core). Mục 4–7 là dọn lệch, làm cùng lúc cho rẻ.

| # | Đề xuất | Chặn | Breaking? |
| --- | --- | --- | --- |
| 1 | Chốt `raw_envelope.v1` cho Kafka record | A03 | Không, chỉ chính thức hóa thứ đang chạy |
| 2 | Tách `source` thành `ingest_channel` (envelope) và `source` (payload) | A03, A04 | Đổi tên 1 field envelope; chưa có consumer |
| 3 | Tách trạng thái bơm (`on/off`) khỏi kết quả lệnh | A02-05, A04-07 | Thu hẹp enum `pump_state.v1`; chưa có consumer |
| 4 | Ghi rõ cách biểu diễn `water_level` ở từng lớp | A03 Q2, A04-06 | Không |
| 5 | Tài liệu thiết kế trỏ về contract thay vì chép lại | A03 | Không (chỉ tài liệu) |
| 6 | Một bản CQL duy nhất | A01 | Không |
| 7 | Sửa nhỏ: `actor`, timestamp, `status`, `message_id` | — | Không với producer hiện có |

---

## 1. Chốt `raw_envelope.v1`

**Hiện trạng.** `iot.sensor.raw` đã có hơn 25.000 record dạng envelope do bridge ghi (đề xuất của A02 trong [bigdata/ingestion/README.md](../../../../bigdata/ingestion/README.md)). `packages/contracts` không có schema, fixture hay test cho nó, trong khi Q1/Q2/Q5 đều phải parse record này. ADR-0001 vẫn ghi "ACK MQTT↔Kafka chưa chốt", còn task board đã ghi A02-04 DONE kèm bằng chứng.

**Đề xuất.**
- Thêm [raw_envelope.v1.schema.json](../../../../packages/contracts/schemas/raw_envelope.v1.schema.json) vào `packages/contracts/schemas/` và [raw_envelopes.json](../../../../packages/contracts/fixtures/raw_envelopes.json) vào `packages/contracts/fixtures/`. File fixture có 20 mục: 10 valid sinh bằng chính `build_envelope` của bridge (gồm `water_level`, JSON hỏng, NaN, không phải UTF-8, payload quá lớn, topic lạ), 10 invalid.
- Các quy tắc schema không diễn đạt được, ghi vào ADR:
  - Kafka record key = trường `key`.
  - Spark parse `payload` bằng `from_json` khi `payload_encoding = "text"` và `parse_error = null`. Mọi record khác vẫn vào bronze, kèm `error_reason = parse_error`.
  - Mọi producer ghi vào `iot.sensor.raw` đều dùng envelope này, kể cả replay/backfill ghi thẳng Kafka. Khi đó `ingest_channel ≠ mqtt` và các trường `mqtt_*` = `null`.
  - Topic actuator (mục 3) dùng cùng envelope, key `{gh}-{zone}` suy từ topic, `key_source = "topic"`.
- ADR ghi quyết định ACK: PUBACK MQTT chỉ gửi sau khi Kafka xác nhận (`acks=all`, idempotent), nên uplink là at-least-once và Spark loại trùng theo `message_id`.

**Ví dụ** (bản tin bình thường, rút gọn payload):

```json
{
  "envelope_version": 1,
  "ingest_time": "2026-12-03T08:00:05.410Z",
  "ingest_channel": "mqtt",
  "bridge_id": "bridge-uplink-1",
  "mqtt_topic": "greenhouse/gh01/z2/sensor/soil_moisture",
  "mqtt_qos": 1, "mqtt_retain": false, "mqtt_dup": false,
  "key": "gh01-z2-soil_moisture",
  "key_source": "payload",
  "parse_error": null,
  "payload_encoding": "text",
  "payload_bytes": 312,
  "payload_truncated": false,
  "payload": "{\"schema_version\":1,\"message_id\":\"7b0c2f3e-…\",\"device_id\":\"gh01-z2-soil_moisture\",…}"
}
```

**Bằng chứng.** 3.000 record thật lấy từ Kafka (2026-12-05): 0 envelope sai schema nháp (sau khi đổi tên ở mục 2), 0 payload sai `sensor_event.v1`. Output hiện tại của `build_envelope` cho 6 trường hợp biên cũng hợp lệ.

**Tác động.** A00: thêm schema, fixture và test. A02: thêm test trong `bigdata/tests` để kiểm output của `build_envelope` theo schema, tránh bridge lệch contract. A03: dùng schema này cho `from_json`.

## 2. Tách nghĩa của `source`

**Hiện trạng.** Có 3 bộ giá trị cho cùng một tên:

| Nơi | `source` nghĩa là | Giá trị |
| --- | --- | --- |
| Tài liệu thiết kế mục 5 | bridge thêm vào payload | `simulator`, `replay`, `wokwi`, `adafruit` |
| `redis_keys.json` | nguồn dữ liệu | `simulator`, `device` |
| Kafka thực tế | payload: thiết bị tự khai; envelope: kênh nhận | payload `simulator`, envelope `mqtt` (100 % record khác nhau) |

Bảng Cassandra `sensor_readings` không có cột `source`, nên lịch sử không phân biệt được dữ liệu giả lập với thiết bị thật.

**Đề xuất.**
- Envelope: đổi `source` thành `ingest_channel`, giá trị `mqtt | replay | backfill`. Đổi lúc này rẻ nhất vì chưa có consumer. Trong code bridge chỉ phải đổi tên key JSON trong `envelope.py`, cập nhật README và test; biến môi trường `BRIDGE_SOURCE` giữ nguyên tên, nên không phải đụng tới compose hay `.env.example`. Record cũ hết hạn sau 7 ngày retention; trong lúc chuyển, Spark coi `ingest_channel` thiếu là `mqtt`.
- Payload (`sensor_event.v1`): `source` vẫn tùy chọn, nhưng thành enum `simulator | replay | wokwi | device`; thiếu thì hiểu là `device`. Bỏ `adafruit`, vì đường legacy không đi qua pipeline.
- Redis latest và Cassandra lưu `source` của payload sau khi điền mặc định. Thêm cột `source text` vào `iot.sensor_readings`. Cassandra chưa triển khai nên chưa cần migrate.

**Phương án thay thế:** giữ tên `source` ở envelope và chỉ ghi rõ nghĩa trong schema. Không phải sửa bridge, nhưng hai field cùng tên ở hai lớp vẫn dễ đọc nhầm khi viết Spark.

## 3. Tách trạng thái bơm khỏi kết quả lệnh

**Hiện trạng.** `pump_state.v1` dùng chung trường `state` cho trạng thái vật lý (`on/off`) và kết quả lệnh (`rejected/expired/failed`). Simulator gửi `rejected/expired` trên cùng topic `…/actuator/pump/state`, không retained. Hậu quả:
- Trên `iot.actuator.state` (compacted, key `{gh}-{zone}`) và Redis `gh:{gh}:z:{zone}:actuator:pump:state`, một bản tin `rejected` đè mất trạng thái on/off thật.
- Core (`BigDataAdafruitAdapter.get_actuator_state`) chỉ hiểu `on/off`, nên gặp `rejected` thì trả `None` (không biết).
- Lý do từ chối chỉ nằm trong log của simulator, dưới dạng câu tiếng Việt. Redis `cmd:{id}.rejection_reason` không có nguồn dữ liệu.

**Đề xuất.**
- `pump_state.v1`: `state` chỉ còn `on | off`. Xem [pump_state.v1.schema.json](../../../../packages/contracts/schemas/pump_state.v1.schema.json).
- Schema mới `pump_command_result.v1` ([schema](../../../../packages/contracts/schemas/pump_command_result.v1.schema.json)):
  - MQTT `greenhouse/{gh}/{zone}/actuator/pump/result`, QoS 1, không retained.
  - Mỗi `command_id` có đúng một kết quả `applied | rejected | expired | failed`. Nhận lại cùng `command_id` thì gửi lại kết quả cũ, không chạy lại lệnh.
  - `reason` bắt buộc khi `rejected`/`failed`, là mã cố định: `missing_field`, `local_controller`, `scope_mismatch`, `invalid_action`, `invalid_timestamp`, `invalid_duration`, `actuator_fault`. Mã từ chối khớp với các nhánh kiểm tra trong `_command_problem` của simulator.
  - `seq` dùng chung bộ đếm với `pump_state`.
- Kafka: thêm topic `iot.actuator.results` (3 partition, key `{gh}-{zone}`, retention 7 ngày). `iot.actuator.state` giữ compacted và từ nay chỉ chứa `on/off`.
- Redis: `…:actuator:pump:state.state` chỉ có `on | off`. `cmd:{id}.status` cập nhật theo result; `rejection_reason` lấy từ `reason`.

| Tình huống | Simulator hiện nay | Theo đề xuất |
| --- | --- | --- |
| Lệnh hợp lệ | state `on`/`off` (retained, kèm `command_id`) | result `applied`, rồi state mới (retained) |
| Lệnh sai | state `rejected` (không retained) | result `rejected` + `reason` |
| Lệnh hết hạn | state `expired` (không retained) | result `expired` |
| Gửi lại cùng `command_id` | state hiện tại | gửi lại result cũ |
| Hết `duration_s`, tự tắt | state `off` (retained) | không đổi |

**Phiên bản.** Đề xuất sửa thẳng `pump_state.v1`, vì chưa có consumer: bridge chưa forward state, core chưa đọc từ Kafka. Ghi việc này trong ADR. Nếu A00 muốn chặt hơn thì ra `pump_state.v2`.

**Tác động.** A02: simulator gửi result (đã có sẵn `seen_commands`, chỉ cần lưu thêm kết quả), bridge forward state/result. A01: thêm topic trong `infra/kafka/create-topics.sh`. A04: cập nhật `cmd:{id}` theo result.

## 4. `water_level` ở từng lớp

Các lớp đang dùng cách biểu diễn khác nhau, và quy tắc nằm rải rác (ADR, catalog, một comment CQL). Đề xuất gom thành một bảng trong ADR:

| Lớp | Biểu diễn | Hiện trạng |
| --- | --- | --- |
| Payload `sensor_event.v1` | `scope="greenhouse"`, `zone_id=null` | Có trong schema |
| MQTT topic | `greenhouse/{gh}/_greenhouse/sensor/water_level` | Có trong catalog `topology.greenhouse_scope_key` |
| Kafka key | `{gh}-water_level` | Bridge đã làm |
| Redis | `gh:{gh}:water_level:latest` (không có zone) | Có trong `redis_keys.json` |
| Cassandra | `zone_id = '_greenhouse'` ở **mọi** bảng | Chỉ có comment trên `sensor_readings`. `sensor_agg_1m` và `sensor_daily_stats` có `zone_id` là clustering column (không được null) nhưng chưa có quy tắc |
| API `/bigdata/*` | Response `zone_id: null`, không bao giờ trả `_greenhouse` ra ngoài. Với cảm biến scope greenhouse, `zone` không bắt buộc; có truyền thì bỏ qua | OpenAPI `/bigdata/readings` đang bắt buộc `zone` và chưa có quy tắc |

Cách "bỏ qua `zone`" trùng với cách `latest_key()` trong `services/core-operations/src/adapters/bigdata/redis_latest_repository.py` đang làm.

## 5. Tài liệu thiết kế trỏ về contract

[bigdata-design.md](../../../design/bigdata-design.md) chép lại định nghĩa, và các bản chép đã cũ:

| Mục | Đang ghi | Contract |
| --- | --- | --- |
| 5, schema cảm biến | Không có `scope`, `boot_id`, `dataset_id`; bridge thêm `ingest_time`/`source` vào payload | Có 3 field đó; `ingest_time` nằm ở envelope |
| 5, bridge | `clean_session=false`, "thêm `ingest_time` và `source`" | MQTT v5 `clean_start=False` + session expiry; payload giữ nguyên trong envelope |
| 7, Cassandra | PK `sensor_readings (…, event_time, device_id)` | `(…, event_time, message_id)`: ghi lặp an toàn, hai sự kiện cùng ms không đè nhau |
| 7, Redis | `iot:latest:{gh}:{zone}` (field = sensor_type), TTL 10 phút; `iot:zones`; `iot:actuator:…` | `gh:{gh}:z:{zone}:latest:{type}`, key lưu lâu, độ mới tính theo từng sensor (kế hoạch mục 5.5); `gh:{gh}:active_zones`; `gh:{gh}:z:{zone}:actuator:pump:state` |
| Phụ lục, đường dẫn | `bigdata/cassandra/schema.cql` | `packages/contracts/cql/schema.cql` |

**Đề xuất.** Thay các khối CQL, bảng Redis và JSON schema trong tài liệu thiết kế bằng link tới `packages/contracts`. Giữ lại phần lý do (query-first, kích thước partition, compaction). Thêm một câu ở đầu tài liệu: "Định nghĩa chính xác nằm ở `packages/contracts`; khi lệch, contract đúng."

## 6. Một bản CQL

`packages/contracts/cql/schema.cql` và `bigdata/storage/cassandra/schema.cql` hiện giống hệt nhau. Không code nào đọc bản `bigdata/storage` (test contract chỉ đọc bản trong contracts), và không có test chống lệch. Đề xuất:
- Bản trong `packages/contracts` là nguồn chuẩn. `cassandra-init` của A01 copy file này lúc build, giống cách đang làm với catalog.
- Xóa bản trong `bigdata/storage`. Nếu A01 cần giữ chỗ đó cho migration sau này thì thêm test so khớp.
- Cùng lượt sửa này thêm cột `source` (mục 2) và comment `_greenhouse` cho các bảng ở mục 4.

## 7. Sửa nhỏ

- `pump_command.v1.actor`: đổi từ `string` thành enum `user | schedule | auto`, cho khớp `cmd:{id}.actor` trong `redis_keys.json`.
- `pump_command.v1.issued_at`/`expires_at`: thêm pattern bắt buộc timezone như `event_time`. Simulator đã từ chối timestamp không có timezone, nên contract nên nói rõ.
- `redis_keys.json`, key `water_level`: `status` thêm `unknown` cho giống key cấp zone.
- `redis_keys.json`, `message_id`: đổi "UUID v4" thành "string, ổn định qua retry" cho khớp `sensor_event.v1`, vì thiết bị thật có thể không sinh UUID.
- `sensor_catalog.json`: `active_hours_local` của ánh sáng không nói giờ địa phương là múi giờ nào. Spark Q5 tạm dùng env
  `GREENHOUSE_TZ` (mặc định `Asia/Ho_Chi_Minh`), simulator dùng `SIM_TZ_OFFSET_HOURS`. Đề xuất thêm
  `topology.timezone` (IANA) vào catalog để mọi nơi đọc chung một giá trị.

---

## Việc A00 cần làm nếu duyệt

- [ ] Chép 3 schema và 2 file fixture vào `packages/contracts/{schemas,fixtures}/`; xóa phần `"note"` nếu muốn fixture gọn.
- [ ] Sửa `sensor_event.v1` (`source`), `pump_command.v1` (`actor`, timestamp), `redis_keys.json`, `cql/schema.cql`, OpenAPI `/bigdata/readings`.
- [ ] Thêm test vào `tests/contracts/test_contracts.py` (ở dưới).
- [ ] Viết ADR-0002, hoặc bổ sung ADR-0001: envelope, ACK, `source`, kết quả lệnh, bảng `water_level`.
- [ ] Sửa mục 5 và 7 của tài liệu thiết kế.
- [ ] Task board: A01 (topic `iot.actuator.results`, `cassandra-init` dùng CQL contract), A02 (đổi tên field envelope, test schema, forward actuator, simulator gửi result), A03 (parse theo envelope), A04 (`cmd` status, ánh xạ `_greenhouse` ở Cassandra, `zone` tùy chọn ở API).

Test đề xuất, cùng kiểu `FixtureTest` hiện có:

```python
class EnvelopeAndPumpFixtureTest(unittest.TestCase):
    def _check(self, schema_name, fixtures, field):
        try:
            import jsonschema
        except ImportError:
            self.skipTest('jsonschema not installed')
        schema = json.loads((ROOT / 'schemas' / schema_name).read_text(encoding='utf-8'))
        validator = jsonschema.Draft202012Validator(schema)
        for f in fixtures:
            errors = list(validator.iter_errors(f[field]))
            self.assertEqual(not errors, f['expect'] == 'valid', f['id'])

    def test_raw_envelope_fixtures(self):
        fixtures = json.loads((ROOT / 'fixtures' / 'raw_envelopes.json').read_text(encoding='utf-8'))
        self._check('raw_envelope.v1.schema.json', fixtures, 'envelope')

    def test_pump_feedback_fixtures(self):
        feedback = json.loads((ROOT / 'fixtures' / 'pump_feedback.json').read_text(encoding='utf-8'))
        for schema_id, fixtures in feedback.items():
            self._check(f'{schema_id}.schema.json', fixtures, 'event')
```

## Câu hỏi để A00 quyết định

1. Sửa thẳng `pump_state.v1` hay ra `v2`? Đề xuất: sửa v1, vì chưa có consumer.
2. Lệnh quá `expires_at` mà core chưa nhận được result: ghi `failed` + `reason = "no_result"` (chỉ core ghi, thiết bị không gửi mã này), hay thêm trạng thái riêng `timeout`? Đề xuất: `failed` / `no_result`, để không phải mở rộng enum status.
3. Đổi tên `source` → `ingest_channel`, hay giữ tên cũ và chỉ ghi rõ nghĩa? Đề xuất: đổi tên (mục 2).

## Kiểm tra

Sau khi duyệt, `check_drafts.py` được thay bằng test trong repo: `make test-contracts` (fixture theo schema),
`make test-bigdata` (output của bridge và simulator theo schema).

Kết quả lúc đề xuất (2026-12-05): `raw_envelopes.json` 20/20 đúng kỳ vọng; `pump_state.v1` 4/4; `pump_command_result.v1` 10/10; `build_envelope` hiện tại 6/6 hợp lệ; 3.000 record Kafka thật có 0 envelope sai, 0 payload sai. Mỗi fixture invalid đều bị loại đúng vì lý do nó được viết ra để thử (thiếu field, sai timezone, thiếu sha256, v.v.).
