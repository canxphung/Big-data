# Simulator thiết bị nhà kính

Đóng vai các thiết bị cảm biến/bơm khi chưa có phần cứng. Simulator gửi MQTT đúng
giao thức và schema mà thiết bị thật sẽ gửi, nên phía sau (bridge, Kafka, Spark, core)
không cần phân biệt dữ liệu thật hay giả lập; mỗi bản ghi mang `source: "simulator"`.
Thiết kế gốc: [docs/design/bigdata-design.md](../../docs/design/bigdata-design.md) mục 4.

## Chạy

```bash
# Trong Docker cùng Mosquitto + Kafka (từ root repo)
make up MODE=pipeline              # chỉ pipeline
make up MODE=bigdata PIPELINE=1    # pipeline + web/gateway/auth/core

# Xem nhanh không cần broker (cần Python 3.10+, không cần paho)
cd bigdata/simulator
python3 -m greenhouse_sim --dry-run -d 20 --greenhouses 1 --zones 1
```

Xem dữ liệu trên broker:

```bash
docker compose --profile pipeline exec mosquitto mosquitto_sub -v -t 'greenhouse/#'
```

## Profile realtime và cấu hình nhỏ

`SIM_PROFILE` chọn topology và hệ số tần suất phát; biến topology/tần suất đặt riêng sẽ ghi đè preset.

| Profile | Topology | `SIM_TIME_SCALE` | Tốc độ danh nghĩa |
| --- | --- | --- | --- |
| `dev` | 1 nhà kính × 1 zone | 1 | ≈1,5 msg/s |
| `demo` | 3 × 4 theo catalog | 1 | ≈16,7 msg/s |
| `medium` | 10 × 8 | 5 | ≈551,7 msg/s |
| `load` | 50 × 10 | 10 | ≈6.895 msg/s |

`SIM_TIME_SCALE` chỉ rút ngắn chu kỳ lấy mẫu/phát; mô hình vật lý vẫn tiến theo giờ thật và `event_time` là thời điểm lấy mẫu thực, không phải giờ chạy nhanh về tương lai. Các số trên là tốc độ danh nghĩa từ chu kỳ catalog, không phải capacity đã nghiệm thu. `make up MODE=bigdata PIPELINE=1 DEV_SMALL=1` dùng `infra/compose/dev-small.yaml` để chạy toàn app với topology 1×1; không dùng số đo của cấu hình này làm kết quả full demo.

Nếu `.env` đã đặt `SIM_GREENHOUSES`, `SIM_ZONES_PER_GREENHOUSE` hoặc `SIM_TIME_SCALE`, đặt cả ba biến đó bằng chuỗi rỗng ở đầu lệnh để preset quyết định đủ topology và tần suất:

```bash
SIM_GREENHOUSES= SIM_ZONES_PER_GREENHOUSE= SIM_TIME_SCALE= SIM_PROFILE=medium make up MODE=pipeline
SIM_GREENHOUSES= SIM_ZONES_PER_GREENHOUSE= SIM_TIME_SCALE= SIM_PROFILE=load make up MODE=pipeline
```

Chỉ chạy medium/load trong một lượt benchmark riêng, không chạy cùng batch.

## Cấu hình (biến môi trường)

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `MQTT_HOST` / `MQTT_PORT` | `localhost` / `1883` | Broker |
| `MQTT_USERNAME` / `MQTT_PASSWORD` / `MQTT_TLS` | trống / trống / `false` | Cho broker cloud (R4) |
| `SIM_PROFILE` | `demo` | `dev` / `demo` / `medium` / `load` theo bảng trên |
| `SIM_GREENHOUSES` / `SIM_ZONES_PER_GREENHOUSE` | theo profile | Ghi đè topology của profile |
| `SIM_TIME_SCALE` | theo profile | Hệ số tần suất phát > 0; không tăng tốc giờ mô phỏng realtime |
| `SIM_SEED` | `42` | Cùng seed → cùng diễn biến vật lý |
| `SIM_PRIMARY_ZONES` | `gh01/z1` | Zone nhận lệnh bơm từ core; zone khác tự tưới (bật < 30 %, tắt > 60 %) |
| `SIM_TZ_OFFSET_HOURS` | theo catalog | Ghi đè độ lệch giờ cho chu kỳ ngày/đêm; mặc định lấy từ `topology.timezone` |
| `SIM_TANK_AUTO_REFILL` | `true` | Tắt để demo cảnh báo hết nước |
| `SENSOR_CATALOG_PATH` | tự tìm | Đường dẫn `sensor_catalog.json` |
| `SIM_STATE_FILE` | trống (compose: `/data/simulator-state.json`) | File lưu bền trạng thái lệnh bơm; trống thì chống trùng chỉ trong bộ nhớ |
| `SIM_FAULTS` | `off` (compose: `on`) | Chèn lỗi ngẫu nhiên theo tỷ lệ bên dưới |
| `SIM_FAULT_COMMANDS` | `true` | Nhận lệnh chèn lỗi qua MQTT `sim/fault/inject` |
| `SIM_RUN_ID` | `boot_id` | `run_id` trong ground truth |
| `SIM_FAULT_SPIKE_RATE`, `_DUPLICATE_RATE`, `_LATE_RATE`, `_MALFORMED_RATE` | `0.001`, `0.005`, `0.01`, `0.0005` | Tỷ lệ trên mỗi bản tin |
| `SIM_FAULT_STUCK_PER_DAY`, `_DROPOUT_PER_DAY`, `_PUMP_FAULT_PER_DAY`, `_LEAK_PER_DAY` | `1`, `1`, `0`, `0` | Số lần mỗi ngày cho mỗi zone (dropout: mỗi node) |

## Giao thức

| Hướng | Topic | Ghi chú |
| --- | --- | --- |
| Lên | `greenhouse/{gh}/{zone}/sensor/{sensor_type}` | `sensor_event.v1`, QoS 1 |
| Lên | `greenhouse/{gh}/_greenhouse/sensor/water_level` | scope nhà kính, `zone_id = null` |
| Lên | `greenhouse/{gh}/{zone}/status` | `online`/`offline`, retained, Last Will |
| Lên | `greenhouse/{gh}/{zone}/actuator/pump/state` | `pump_state.v1`, chỉ `on`/`off`, retained |
| Lên | `greenhouse/{gh}/{zone}/actuator/pump/result` | `pump_command_result.v1`, không retained, một kết quả mỗi `command_id` |
| Xuống | `greenhouse/{gh}/{zone}/cmd/pump` | `pump_command.v1`, chỉ zone trong `SIM_PRIMARY_ZONES` |

Mỗi zone (và bồn nước mỗi nhà kính) là một kết nối MQTT riêng, như một vi điều khiển.
`boot_id` đổi mỗi lần khởi động; `seq` tăng liên tục trong `(device_id, boot_id)`.

Topic `state` chỉ mang trạng thái vật lý của bơm (`on`/`off`, retained). Kết quả xử lý lệnh đi
trên topic `result`: `applied` (rồi state mới), `rejected` kèm mã `reason` (`missing_field`,
`local_controller`, `scope_mismatch`, `invalid_action`, `invalid_timestamp`, `invalid_duration`),
hoặc `expired`. Nhận lại cùng `command_id` thì gửi lại nguyên văn kết quả cũ, không chạy lại lệnh.
`seq` dùng chung cho state và result.

**Bền qua restart.** Với `SIM_STATE_FILE`, simulator lưu các `command_id` đã xử lý (kèm nguyên văn kết
quả), lệnh gần nhất và `off_at` của bơm, ghi atomic có fsync (giống flash của vi điều khiển). Với mỗi
lệnh: xử lý → lưu → publish kết quả → PUBACK thủ công. Chết ở bất kỳ bước nào thì broker gửi lại lệnh
(session bền, chưa ACK); bản đã lưu khiến lệnh gửi lại chỉ nhận lại kết quả cũ, không chạy lại, không
khởi động lại timer. Lưu lỗi thì tiến trình dừng: không phản hồi điều chưa lưu được. Chính sách timer:
bơm đang chạy theo lệnh lúc tắt máy được bật lại tới đúng `off_at` cũ (không kéo dài), đã quá `off_at`
thì để tắt. File hỏng được đổi tên `.corrupt` và simulator chạy với trạng thái rỗng (log ERROR). Contract: `pump_state.v1`, `pump_command_result.v1` trong
[packages/contracts/schemas](../../packages/contracts/schemas/), quyết định ở ADR-0002.

Thử lệnh bơm bằng tay:

```bash
docker compose --profile pipeline exec mosquitto mosquitto_pub -q 1 -t greenhouse/gh01/z1/cmd/pump -m \
  '{"command_id":"demo-1","greenhouse_id":"gh01","zone_id":"z1","action":"on","duration_s":60,
    "issued_at":"2026-01-01T00:00:00Z","expires_at":"2099-01-01T00:00:00Z","actor":"user","correlation_id":"demo"}'
```

## Chèn lỗi và ground truth

Quyết định: [ADR-0008](../../docs/adr/0008-simulator-fault-injection.md). Lỗi áp lên bản tin sau mô hình vật lý, với RNG
riêng theo seed (bật lỗi theo bản ghi không làm lệch mô hình); chỉ `pump_fault` và `leak` đổi mô hình.

| Lỗi | Cách chèn | Pipeline nên thấy |
| --- | --- | --- |
| `spike` | ±5σ biến thiên tự nhiên; 10% vượt hẳn khoảng hợp lệ | z-score (B2); bản vượt khoảng: cảnh báo `out_of_range` |
| `duplicate` | gửi lại nguyên byte sau 0–10 s | loại trùng theo `message_id` (Q3 trong watermark, B0) |
| `late` | giữ bản tin 30–300 s, event_time giữ nguyên | ≤ 120 s vẫn vào aggregate; trễ hơn chỉ bronze/silver có |
| `malformed` | JSON cắt đôi, thiếu `value`, hoặc sai đơn vị | invalid trong bronze (`invalid_json`, `invalid_schema`, `unit_mismatch`) |
| `stuck` | đóng băng giá trị (mặc định 15 phút) | `stuck_sensor` (cần cửa sổ 10 phút đứng yên) |
| `dropout` | cả node im lặng 2–5 phút | `device_silent` cho thiết bị có `stale_after_s` nhỏ hơn thời lượng |
| `pump_fault` | bơm chạy, lưu lượng 0 (zone tự điều khiển: bơm được bật chạy khô) | `pump_no_flow` |
| `leak` | 1,2 L/min khi bơm tắt | `leak` |

Mỗi lỗi sinh một bản ghi `ground_truth.v1` trên MQTT `sim/ground_truth`; bridge ghi vào Kafka `iot.sim.ground_truth`.
Lỗi theo bản ghi có một bản `instant` mang `message_id` (late/duplicate: phát lúc bản tin thật sự được gửi); lỗi kéo
dài có bản `start` và `end` cùng `fault_id`. `fault_id` khác nhau giữa các lượt chạy (RNG riêng theo `boot_id`,
ADR-0010). Q6 lưu ground truth vào `/iot/bronze/ground_truth` (ADR-0009); B2 dùng nó để chấm phát hiện bất thường và
cảnh báo (ADR-0010).

Chèn bằng lệnh (lỗi theo bản ghi gắn vào bản tin kế tiếp của thiết bị; lỗi kéo dài bắt đầu ngay):

```bash
pub() { docker compose --profile pipeline exec -T mosquitto mosquitto_pub -q 1 -t sim/fault/inject -m "$1"; }
pub '{"fault":"pump_fault","greenhouse_id":"gh02","zone_id":"z3","duration_s":300}'
pub '{"fault":"leak","greenhouse_id":"gh02","zone_id":"z2","duration_s":300}'
pub '{"fault":"stuck","greenhouse_id":"gh03","zone_id":"z1","sensor_type":"humidity"}'      # 15 phút
pub '{"fault":"dropout","greenhouse_id":"gh03","zone_id":"z2","duration_s":180}'            # bỏ zone_id: node bồn nước
pub '{"fault":"spike","greenhouse_id":"gh01","zone_id":"z4","sensor_type":"temperature","extreme":true}'
pub '{"fault":"malformed","greenhouse_id":"gh01","zone_id":"z4","sensor_type":"co2","variant":"truncated"}'
pub '{"fault":"late","greenhouse_id":"gh01","sensor_type":"water_level","delay_s":150}'
docker compose --profile pipeline exec kafka /opt/kafka/bin/kafka-console-consumer.sh \
  --bootstrap-server localhost:9092 --topic iot.sim.ground_truth --from-beginning --max-messages 5
```

Tham số: `fault`, `greenhouse_id`, `zone_id`, `sensor_type` (lỗi theo bản ghi và stuck), `duration_s` (1–3600),
`delay_s` (duplicate, late), `variant` (`truncated`, `missing_field`, `wrong_unit`), `extreme` (spike). Lệnh sai chỉ
ghi log; cùng loại lỗi đang chạy trên cùng đối tượng thì lệnh mới bị bỏ.

## Mô hình

Mỗi zone có một trạng thái vi khí hậu chung; các cảm biến đọc từ đó và cộng nhiễu đo riêng.
Ánh sáng theo hình sin trong ngày nhân độ che mây (random walk). Nhiệt độ bám theo ánh sáng
(τ = 15 phút), độ ẩm không khí ngược chiều nhiệt độ. Độ ẩm đất giảm theo bốc thoát hơi ban
ngày và tăng 1,5 %/phút khi bơm chạy. Nhiệt độ đất trễ khoảng 1 giờ. CO₂ cao ban đêm, giảm
theo ánh sáng. pH trôi quanh 6,3, EC tăng khi bón phân và giảm khi tưới. Lưu lượng ≈ 8 L/min
khi bơm chạy, bồn giảm theo tổng lưu lượng và tự nạp khi còn 10 %. Hệ số nằm đầu
[greenhouse_sim/model.py](greenhouse_sim/model.py).

Nếu tiến trình bị trễ lâu (máy ngủ), simulator chỉ phát bù 60 giây cuối thay vì xả dồn
dữ liệu quá khứ.

## Backfill (lịch sử theo giờ mô phỏng)

`greenhouse_sim/backfill.py` chạy chính `Simulation` (mô hình, thiết bị, chèn lỗi theo seed) từ 00:00 giờ địa phương
của một ngày qua N ngày, nhanh hết mức CPU (khoảng 28 nghìn bản/s) thay vì theo giờ thật:

- Không zone nào nhận lệnh từ core, không nhận lệnh chèn lỗi: lịch sử không phát lệnh điều khiển thật.
- `boot_id` = `dataset_id` = `backfill-{run_id}`. Cùng spec (run_id, ngày, số ngày, topology, seed, cấu hình lỗi)
  cho cùng bản tin và cùng `message_id`.
- Chính sách timestamp: `event_time` nằm trong khoảng lịch sử mô phỏng của manifest, còn `ingest_time` trong envelope là giờ thật lúc ghi Kafka. Hai giá trị không được thay cho nhau; dữ liệu backfill chỉ vào topic/thư mục riêng, không làm mới Redis live hay mở alert.
- Khi kết thúc lượt: bản tin late/duplicate còn giữ được gửi kèm nhãn, lỗi kéo dài có bản `end`.
- `BackfillTally` đếm số dòng silver kỳ vọng mỗi ngày UTC cho manifest.

Ghi Kafka ở `mqtt_bridge/backfill.py` (image bridge), nạp lake ở `bigdata/spark/batch/backfill_ingest.py`:

```bash
make backfill RUN_ID=bf-1d-small START=2026-11-16 DAYS=1 GREENHOUSES=1 ZONES=2   # nhỏ trước
make backfill RUN_ID=bf-14d START=2026-11-17 DAYS=14                             # 3 × 4, ~20 triệu bản
make backfill-b2 RUN_ID=bf-14d                                                   # B2 + precision/recall gộp
```

Chi tiết và số đo: [ADR-0011](../../docs/adr/0011-backfill.md).

## Test

```bash
make test-bigdata   # python3 -m unittest discover -s bigdata/tests -v
```

## Chưa làm

- Chạy benchmark medium/load trên stack thật; CLI replay dataset ngoài (Intel Lab).
- Trạng thái vật lý (độ ẩm đất, bồn) khởi tạo lại mỗi lần restart.
