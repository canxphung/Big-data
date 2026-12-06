# ADR-0008: Chèn lỗi trong simulator và ground truth

- Trạng thái: chấp nhận (2026-12-06, A02-03). Contract mới: `packages/contracts/schemas/ground_truth.v1.schema.json`
  và fixture `fixtures/ground_truth.json`.
- Phạm vi: `bigdata/simulator/greenhouse_sim/faults.py`, `simulation.py`, `model.py`; bridge
  (`sim/ground_truth` → Kafka `iot.sim.ground_truth`); service `simulator`, `mqtt_bridge`.

## Bối cảnh

Kế hoạch (A02-03) cần chèn spike, stuck, dropout, duplicate, late, malformed và pump_fault, bằng seed hoặc bằng lệnh.
Ground truth phải ghi thời điểm đầu/cuối, thiết bị, luật, loại lỗi, event ID và run ID, để đánh giá được cảnh báo và
phát hiện bất thường. Trước ADR này dữ liệu luôn sạch: B0 không có gì để loại, luật `leak` chưa từng chạy trên stack
thật (ADR-0004), và không có nhãn đúng để đo cảnh báo.

## Quyết định

1. **Lỗi áp ở lớp thiết bị, sau mô hình vật lý.** Mô hình vẫn tính giá trị thật; `faults.py` sửa bản tin gửi đi
   (giá trị, thời điểm gửi, byte) hoặc chặn gửi.
   - RNG riêng `{seed}:faults`, nên bật lỗi theo bản ghi không làm lệch mô hình (có test). Cùng seed và cùng chuỗi
     thời gian cho cùng lỗi.
   - Chỉ hai lỗi chạm vào mô hình, vì chúng là sự cố vật lý: `pump_fault` (ống tắc: bơm chạy, không ra nước, không
     tưới) và `leak` (rò 1,2 L/min khi bơm tắt, rút bồn).
2. **Tám loại lỗi**, tỷ lệ mặc định theo thiết kế mục 4:

   | Lỗi | Cách chèn | Mặc định | Pipeline nên thấy (`expected`) |
   | --- | --- | --- | --- |
   | spike | ±5σ biến thiên tự nhiên; 10% vượt hẳn khoảng hợp lệ | 0,1% bản | `zscore`; bản vượt khoảng: `out_of_range` |
   | duplicate | gửi lại nguyên byte sau 0–10 s | 0,5% bản | `dedup` |
   | late | giữ bản tin 30–300 s, event_time giữ nguyên | 1% bản | `late_within_watermark` / `late_beyond_watermark` (ngưỡng 120 s của Q3) |
   | malformed | JSON cắt đôi, thiếu `value`, hoặc sai đơn vị | 0,05% bản | `invalid:invalid_json` / `invalid_schema` / `unit_mismatch` |
   | stuck | đóng băng giá trị một cảm biến biến thiên liên tục | 15 phút, 1 lần/ngày/zone | `stuck_sensor` |
   | dropout | cả node (zone hoặc bồn nước) im lặng | 2–5 phút, 1 lần/ngày/node | `device_silent` cho thiết bị có `stale_after_s` < thời lượng |
   | pump_fault | bơm chạy, lưu lượng 0 | chỉ bằng lệnh | `pump_no_flow` |
   | leak | lưu lượng 1,2 L/min khi bơm tắt | chỉ bằng lệnh | `leak` |

   - Stuck mặc định 15 phút thay vì 10 phút của thiết kế: luật `stuck_sensor` cần cả cửa sổ 10 phút toàn giá trị giống
     nhau. Lỗi ngắn hơn thì `expected` để trống, để không bị tính là bỏ sót.
   - Dropout vẫn tăng `seq` cho các mẫu bị chặn (thiết bị đo được nhưng không gửi được), nên phía sau thấy được lỗ
     hổng `seq`. Ground truth ghi số mẫu bị chặn (`suppressed`).
3. **`pump_fault` ở zone tự điều khiển cho bơm chạy khô:** chính vi điều khiển của zone bật bơm (gửi `pump_state`
   on), bộ điều khiển cục bộ tạm dừng, hết lỗi thì tắt lại. Ở zone do core điều khiển (`gh01/z1`), simulator không tự
   bật bơm (ADR-0003); lỗi chỉ lộ ra khi core bật bơm.
4. **Lệnh MQTT `sim/fault/inject`** (QoS 1, PUBACK sau khi xử lý, như lệnh bơm).
   - Lỗi theo bản ghi gắn vào bản tin kế tiếp của thiết bị; lỗi kéo dài bắt đầu ngay.
   - Lệnh sai chỉ ghi log. Lỗi khi áp lệnh bị bắt lại, không làm dừng simulator.
   - Tắt bằng `SIM_FAULT_COMMANDS=false`.
5. **Ground truth `ground_truth.v1`** gửi qua MQTT `sim/ground_truth` từ một kết nối riêng (`sim/control`); bridge
   ghi vào Kafka `iot.sim.ground_truth` (giữ 30 ngày) với cùng envelope và bảo đảm at-least-once như dữ liệu cảm biến.
   - Lỗi theo bản ghi: một bản `instant` mang `message_id` bị tác động. Bản late/duplicate phát lúc bản tin bị giữ
     thật sự được gửi (ADR-0009), nên simulator dừng giữa chừng thì không còn nhãn cho bản tin không bao giờ tới.
   - Lỗi kéo dài: bản `start` và bản `end` cùng `fault_id`. Bản `end` có danh sách `message_id` (stuck) hoặc số mẫu bị
     chặn (dropout).
   - `run_id` mặc định là `boot_id` (`SIM_RUN_ID` ghi đè).
   - `fault_id` sinh từ RNG riêng theo `boot_id`, nên khác nhau giữa các lượt chạy (ADR-0010). Bản đầu lấy từ RNG chèn
     lỗi nên mọi lượt cùng seed lặp lại cùng dãy `fault_id`; ground truth ghi trước bản sửa phải định danh bằng
     (`boot_id`, `fault_id`).
6. **Bật mặc định ở compose local** (`SIM_FAULTS=on`) để dashboard, B0 và cảnh báo có lỗi thật để xử lý;
   `SIM_FAULTS=off` cho dữ liệu sạch. Code mặc định tắt (chạy tay, test).

## Bằng chứng (stack thật, 2026-12-06)

- **Kết nối:** simulator mở 16 kết nối MQTT (thêm `sim/control`); bridge subscribe `sim/ground_truth`. Ground truth
  vào Kafka `iot.sim.ground_truth` ngay từ những lỗi ngẫu nhiên đầu tiên.
- **Lỗi chèn bằng lệnh, đối chiếu với sự kiện `opened` trên Kafka `iot.alerts`:**

  | Lỗi | Nơi | Q4 | Thời điểm phát hiện | Đóng khi hết lỗi |
  | --- | --- | --- | --- | --- |
  | pump_fault 300 s | gh02/z3 (tự điều khiển, bơm bị bật chạy khô) | `pump_no_flow` critical | sau 39 s | có |
  | leak 300 s | gh02/z2 | `leak` warning, lần đầu chạy trên stack thật | sau 29 s | có |
  | stuck 15 phút | gh03/z1 humidity | `stuck_sensor` | sau 605 s (cửa sổ 10 phút) | có |
  | dropout 180 s | gh03/z2, rồi gh03/z3 | `device_silent` 9/9 cảm biến | theo `stale_after_s` | có |
  | spike vượt khoảng | gh01/z4 temperature | `out_of_range` | ngay bản đó | có |

- **Khoảng im lặng thật:** lượt dropout đầu cho thấy soil_ph và soil_ec (chu kỳ 60 s, ngưỡng 180 s) cũng bị báo
  im lặng dù lỗi chỉ dài 180 s. Lý do: khoảng im lặng thật tính từ bản gửi cuối trước lỗi tới bản đầu tiên sau lỗi.
  Ground truth giờ tính khoảng này theo lịch gửi của từng thiết bị (`silence_gap_s`). Lượt sau kỳ vọng 9/9 và được
  9/9.
- **Không báo nhầm:** mọi cảnh báo của các luật lỗi trong các lượt thử đều khớp một lỗi trong ground truth, trừ hai
  trường hợp:
  - các `device_silent` do chính lần deploy lại simulator (dừng 15–20 s, im lặng thật);
  - soil_ph và soil_ec của lượt dropout đầu, trước khi sửa cách tính khoảng im lặng.

  Cảnh báo `threshold` độ ẩm quanh 80% là điều kiện tự nhiên của mô hình, không thuộc ground truth.
- **Lỗi ngẫu nhiên trong 20 phút đầu:** 234 bản ghi ground truth (phần lớn là late và duplicate).
  - B0 bỏ 36 bản trùng và 15 bản invalid của ngày 06/12 (trước khi bật lỗi: 1 và 6).
  - Q3 bỏ 5 bản đến trễ quá watermark trong một phút.
  - Bronze có `invalid_json` (vào `_unknown`), `unit_mismatch` và `out_of_range`.
- **Test:** 18 test mới:
  - từng loại lỗi;
  - lệnh sai bị bỏ qua;
  - cùng seed cho cùng lỗi;
  - lỗi theo bản ghi không làm lệch mô hình;
  - mọi bản ghi ground truth khớp schema.

## Hệ quả

- Spike trong khoảng hợp lệ do B2 phát hiện theo ngày (`zscore_local`, ADR-0010), chưa có tầng realtime.
- Bản malformed nằm trong bronze với `error_reason`, chưa có topic `iot.sensor.deadletter` riêng như thiết kế.
- Ground truth được Q6 lưu vào `bronze/ground_truth` (ADR-0009).
- Simulator restart giữa chừng một lỗi kéo dài thì không có bản `end`. Khi đánh giá, coi lỗi đó kết thúc lúc
  `boot_id` đổi.
