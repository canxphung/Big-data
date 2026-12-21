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
| `SIM_PRIMARY_ZONES` | `gh01/z1` | Zone chỉ chạy theo lệnh của core, không tự tưới. Zone khác tự tưới (bật < 30 %, tắt > 60 %) và vẫn nhận lệnh tay |
| `SIM_MANUAL_OFF_HOLD_S` | `900` | Zone tự tưới: sau lệnh tắt của người dùng, bộ tự tưới nghỉ chừng này giây; để bằng `PUMP_MANUAL_HOLD_S` của core |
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
| Xuống | `greenhouse/{gh}/{zone}/cmd/pump` | `pump_command.v1`, mọi zone |

Mỗi zone (và bồn nước mỗi nhà kính) là một kết nối MQTT riêng, như một vi điều khiển.

**Zone tự tưới nhận lệnh tay.** Như bộ điều khiển tưới thật: có lệnh thì làm theo lệnh, hết lệnh thì tự tưới
tiếp theo ngưỡng độ ẩm. Lệnh bật giữ bơm chạy đúng `duration_s`, kể cả khi đất đã quá 60 %. Lệnh tắt của người dùng
(`actor` = `user`) tạm dừng bộ tự tưới `SIM_MANUAL_OFF_HOLD_S` giây, để bơm không bật lại ngay khi đất còn khô. Lệnh
tắt của lịch hoặc tưới tự động trả quyền ngay, giống cách core giữ quyền (ADR-0003). Thời gian còn giữ được lưu cùng
trạng thái lệnh, nên vẫn còn sau restart. Zone trong `SIM_PRIMARY_ZONES` không tự tưới: bơm chỉ chạy khi core ra lệnh.
`boot_id` đổi mỗi lần khởi động; `seq` tăng liên tục trong `(device_id, boot_id)`.

Topic `state` chỉ mang trạng thái vật lý của bơm (`on`/`off`, retained). Kết quả xử lý lệnh đi
trên topic `result`: `applied` (rồi state mới), `rejected` kèm mã `reason` (`missing_field`,
`local_controller`, `scope_mismatch`, `invalid_action`, `invalid_timestamp`, `invalid_duration`),
hoặc `expired`. `local_controller` chỉ còn gặp khi tắt nhận lệnh ở zone tự tưới (backfill). Nhận lại cùng `command_id` thì gửi lại nguyên văn kết quả cũ, không chạy lại lệnh.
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

## Replay Intel Berkeley Lab (dữ liệu cảm biến thật)

`greenhouse_sim/intel_lab.py` phát lại bộ dữ liệu
[Intel Berkeley Research Lab](https://db.csail.mit.edu/labdata/labdata.html) (54 mote, 28/2–3/4/2004, 2,3 triệu dòng
nhiệt độ/độ ẩm/ánh sáng) qua MQTT như thiết bị thật: đúng `sensor_event.v1`, `source: "replay"`,
`dataset_id: "intel-lab-2004"`. Bridge, Kafka, Spark, core xử lý như mọi nguồn khác. Khi công bố kết quả dùng bộ này,
ghi nguồn theo trang MIT.

```bash
make intel-lab-data          # tải data.txt.gz (34 MB) vào .cache/datasets/intel_lab, kiểm sha256; đã có thì bỏ qua
make replay-intel-lab        # cần stack pipeline đang chạy; mặc định 12 mote → gh11–gh13 × z1–z4, ×6
make replay-intel-lab SPEED=20 MOTES=all FROM=2004-03-01 TO_TIME=2004-03-08
make replay-intel-lab-stop
docker compose --profile replay logs -f replay_intel_lab   # mốc replay, tiến độ mỗi phút

# Xem nhanh không cần broker
cd bigdata/simulator
python3 -m greenhouse_sim.intel_lab --file ../../.cache/datasets/intel_lab/data.txt.gz --dry-run --speed 600 --duration 5
```

Biến môi trường của service `replay_intel_lab`: `REPLAY_SPEED`, `REPLAY_MOTES` (danh sách, `all`, hoặc trống),
`REPLAY_GREENHOUSE_START` (mặc định 11), `REPLAY_FROM`/`REPLAY_TO` (giờ lab), `REPLAY_FILE`.

Chính sách (chi tiết trong docstring của module):

- Mỗi mote là một zone, bắt đầu từ gh11 để không trộn với simulator gh01–gh03. Chỉ có temperature, humidity, light;
  voltage không có trong catalog nên không gửi. Zone replay không có bơm: lệnh bơm từ web tới các zone này không có ack.
- Phát theo timestamp toàn cục: epoch của mote bị đếm lại từ đầu (khoảng 29/3) nên thứ tự trong file không dùng được;
  `seq` do replay tự đếm.
- `event_time` = giờ thật lúc phát, `wall_start + (t_gốc − t_đầu) / speed`; tra ngược giờ gốc từ dòng log
  `mốc replay`. Chậm hơn lịch quá 30 s (`--max-lag`) thì dời mốc tới hiện tại, không xả dồn bản tin trễ.
- Giá trị gửi nguyên văn, không làm sạch. Chỉ bỏ dòng không đọc được, mote ngoài 1–54 và NaN.

Pipeline sẽ thấy gì (12 mote mặc định, ×6: khoảng 138 giờ chạy, 4,3 bản tin/s, đo trên file thật):

- 15,9 % nhiệt độ > 80 °C và 11,5 % độ ẩm ngoài 0–100 % (mote yếu pin) → `quality = invalid`, `out_of_range`: không
  vào Cassandra/aggregate, có alert `out_of_range`.
- Độ ẩm phòng lab thường dưới 40 % (44 % bản ghi) và ánh sáng dưới 50 lux (25 %) → alert `threshold`. Luật ánh sáng xét
  giờ địa phương của `event_time` (giờ thật), không phải giờ lab, nên đêm của lab có thể rơi vào 07:00–17:00.
- Dữ liệu gốc mất gói: 5,8 % khoảng cách giữa hai bản ghi liên tiếp của một mote vượt 90 s giờ lab, tức vượt
  `stale_after_s` = 15 s ở ×6, ước khoảng 300 lần/giờ `device_silent` trên 12 mote. Tăng `SPEED` sẽ thưa hơn (×20:
  0,6 %, khoảng 106 lần/giờ). Dưới ×3 thì khoảng thường lệ 31 s cũng vượt 15 s.
- Web hiện gh11–gh13 (core lấy danh sách zone từ Redis `gh:*:active_zones`); các cảm biến khác của zone trống.

## Replay Autonomous Greenhouse Challenge 2019 (nhà kính thật)

`greenhouse_sim/agc2019.py` phát lại bộ
[Autonomous Greenhouse Challenge, Second Edition (2019)](https://doi.org/10.4121/uuid:88d22c60-21b3-4ea8-90db-20249a5be2a7)
của Wageningen University & Research (4TU.ResearchData, giấy phép CC0): cà chua trồng trên rockwool trong 6 khoang nhà
kính thật ở Hà Lan, 16/12/2019–30/5/2020, 5 phút/dòng. Gồm 5 khoang do đội AI điều khiển và 1 khoang Reference do
người trồng chuyên nghiệp điều khiển. Bản tin đúng `sensor_event.v1`, `source: "replay"`, `dataset_id: "agc-2019"`.
Khi công bố kết quả, trích: Hemming, S. và cộng sự (2020), 4TU.ResearchData, DOI trên.

```bash
make agc-data                # tải .7z (8,4 MB) vào .cache/datasets/agc2019, kiểm sha256, giải nén 12 CSV (≈ 98 MB)
make replay-agc              # cần stack pipeline đang chạy; 6 khoang → gh21/z1–z4 + gh22/z1–z2, ×60
make replay-agc SPEED=600 COMPARTMENTS=Reference,AICU FROM=2020-03-01 TO_TIME=2020-04-01
make replay-agc-stop
docker compose --profile replay logs -f replay_agc   # mốc replay, tiến độ mỗi phút

# Xem nhanh không cần broker
cd bigdata/simulator
python3 -m greenhouse_sim.agc2019 --dir ../../.cache/datasets/agc2019 --dry-run --speed 6000 --duration 5
```

Giải nén `.7z` cần `bsdtar` (gói `libarchive-tools`) hoặc `7z` (`p7zip-full`) trên máy chạy `make`. Biến môi trường
của service `replay_agc` là `AGC_SPEED`, `AGC_COMPARTMENTS`, `AGC_GREENHOUSE_START` (mặc định 21), `AGC_FROM`/`AGC_TO`.
Tên khác với `REPLAY_*` để chạy song song Intel Lab mà không lẫn cấu hình.

Ánh xạ 8/10 cảm biến (đơn vị theo `ReadMe.pdf` đi kèm bộ dữ liệu):

| sensor_type | Cột gốc | Ghi chú |
|---|---|---|
| temperature, humidity, co2 | `Tair`, `Rhair`, `CO2air` | Đo trực tiếp, cùng đơn vị |
| light | `Tot_PAR` × 54 | µmol/m²/s → lux theo hệ số ánh sáng mặt trời. `Tot_PAR` gồm cả đèn HPS/LED nên đây là **ước lượng** |
| soil_ph | `pH_drain_PC` | pH nước thoát của giá thể, gần nhất với pH vùng rễ |
| soil_moisture, soil_ec, soil_temperature | `WC_slab1`, `EC_slab1`, `t_slab1` | Cảm biến Grodan số 1 trong tấm rockwool; có dữ liệu tới 26/5 |
| water_level, water_flow | — | Không có: bộ dữ liệu chỉ có lít tưới cộng dồn theo ngày |

Chính sách giống Intel Lab: mỗi khoang là một zone, zone replay không có bơm, giá trị gửi nguyên văn, chỉ bỏ ô NaN.
Thời gian trong file là số ngày kiểu Excel, không ghi múi giờ, nhịp 5 phút đều suốt mùa; replay làm tròn tới giây.

Pipeline sẽ thấy gì (cả 6 khoang, ×60: khoảng 66 giờ chạy, 9,4 bản tin/s, 2.251.035 bản tin, đo trên file thật):

- Dữ liệu sạch hơn Intel Lab nhiều: chỉ 5 giá trị ngoài `valid_range` (Reference có CO2air −499 ppm và Rhair −22,2 %)
  → `out_of_range`. Ô trống: 0,15 % ở khí hậu, 4,8 % ở Grodan.
- **Ngưỡng catalog đặt cho trồng trên đất, không hợp rockwool.** EC giá thể AGC có trung vị 5,0 dS/m (99 % trong
  3,7–7,5) nên 93,5 % giá trị là `critical` (catalog: trên 4,0). Độ ẩm không khí 23 % `critical` (trên 90 %, nhà
  kính Hà Lan mùa đông), độ ẩm giá thể 9 % trên 90 %. Alert `threshold` của các zone này phản ánh chênh lệch ngưỡng,
  không phải sự cố. Khoang Digilog có 25 lần EC và độ ẩm giá thể về đúng 0 (nằm trong `valid_range`, ra `critical`).
- Ánh sáng ban ngày 5.000–58.000 lux, vượt `normal_max` 10.000 → `warning`. Luật ánh sáng xét giờ thật của
  `event_time`; ở ×60 một ngày dữ liệu chỉ dài 24 phút, nên đêm của dữ liệu (0 lux) có thể rơi vào 07:00–17:00.
- `stuck_sensor`: ở ×60 cửa sổ 10 phút ứng với 10 giờ dữ liệu. pH nước thoát chỉ đổi khi có nước thoát (lúc tưới),
  nên có khoảng 570 đoạn đứng giá trị trên 6 zone; EC giá thể khoảng 230, ánh sáng (đèn bật cố định) 18. Tăng `SPEED`
  thì cửa sổ dài hơn tính theo dữ liệu và ít đoạn hơn. Riêng lúc mới chạy, cửa sổ còn trống nên chỉ cần 10 bản bằng
  nhau: chạy thật trên stack (2026-12-11), pH của cả 6 zone báo stuck trong 2 phút đầu (đêm 16/12, không tưới).
- `device_silent`: các đoạn trống trong file vượt `stale_after_s` × 60 khoảng 36–93 lần mỗi loại cảm biến trên 6 zone.
  Sau 26/5 các cảm biến giá thể ngừng hẳn.
- Web hiện gh21, gh22.

## Test

```bash
make test-bigdata   # python3 -m unittest discover -s bigdata/tests -v
make test-spark     # gồm test_spark_intel_lab.py: bản tin replay qua bronze và parse
make test-unit      # gồm test_fetch_intel_lab.py, test_fetch_agc2019.py: tải dữ liệu, kiểm sha256, giải nén
```

`make test-bigdata` gồm `test_agc2019_replay.py`: ghép hai file CSV, đổi đơn vị, ánh xạ zone, kiểm schema bản tin.

## Chưa làm

- Chạy benchmark medium/load trên stack thật.
- Replay Intel Lab và AGC 2019 mới chạy dry-run trên file thật, chưa chạy trên stack thật.
- Trạng thái vật lý (độ ẩm đất, bồn) khởi tạo lại mỗi lần restart.
