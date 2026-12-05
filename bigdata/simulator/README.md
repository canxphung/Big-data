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

## Cấu hình (biến môi trường)

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `MQTT_HOST` / `MQTT_PORT` | `localhost` / `1883` | Broker |
| `MQTT_USERNAME` / `MQTT_PASSWORD` / `MQTT_TLS` | trống / trống / `false` | Cho broker cloud (R4) |
| `SIM_GREENHOUSES` / `SIM_ZONES_PER_GREENHOUSE` | theo catalog (3 / 4) | Quy mô; 3 × 4 = 111 luồng, ≈ 16,7 msg/s |
| `SIM_SEED` | `42` | Cùng seed → cùng diễn biến vật lý |
| `SIM_PRIMARY_ZONES` | `gh01/z1` | Zone nhận lệnh bơm từ core; zone khác tự tưới (bật < 30 %, tắt > 60 %) |
| `SIM_TZ_OFFSET_HOURS` | theo catalog | Ghi đè độ lệch giờ cho chu kỳ ngày/đêm; mặc định lấy từ `topology.timezone` |
| `SIM_TANK_AUTO_REFILL` | `true` | Tắt để demo cảnh báo hết nước |
| `SENSOR_CATALOG_PATH` | tự tìm | Đường dẫn `sensor_catalog.json` |
| `SIM_STATE_FILE` | trống (compose: `/data/simulator-state.json`) | File lưu bền trạng thái lệnh bơm; trống thì chống trùng chỉ trong bộ nhớ |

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

## Test

```bash
make test-bigdata   # python3 -m unittest discover -s bigdata/tests -v
```

## Chưa làm

- Chèn lỗi spike/stuck/dropout/duplicate/late/malformed/pump_fault và ground truth (A02-03).
- Profile medium/load và backfill (A02-06).
- Trạng thái vật lý (độ ẩm đất, bồn) khởi tạo lại mỗi lần restart.
