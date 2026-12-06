# ADR-0009: Q6 archive ground truth và lịch sử tưới vào bronze

- Trạng thái: chấp nhận (2026-12-06, A03-06). Contract: `lake.json` 1.2.0 (thêm `bronze/ground_truth`,
  `bronze/irrigation_events`).
- Phạm vi: `bigdata/spark/streaming/bronze_stream.py` (query `q6_ground_truth`, `q6_irrigation_events`),
  `common/transforms.py` (`ground_truth_rows`, `irrigation_rows`), `streaming/verify_q6.py`; simulator (giờ phát nhãn
  late/duplicate).

## Bối cảnh

Kế hoạch (A03-06) cần archive nhãn ground truth, lịch sử tưới và các lần đổi trạng thái bơm. Bản parse lỗi phải giữ
lại ở dạng gốc, để nhãn đánh giá không mất vì lỗi schema. Kế hoạch mục 5.5 cũng nói rõ topic compacted
`iot.actuator.state` không thay được lịch sử: Kafka chỉ giữ trạng thái mới nhất mỗi zone. Ground truth (ADR-0008) giữ
30 ngày trên Kafka, lệnh bơm 1 ngày, kết quả lệnh 7 ngày.

## Quyết định

1. **Hai dataset, hai query, mỗi query một checkpoint trên lake.** Cùng ứng dụng `spark_bronze` với Q1: cùng lake,
   cùng cách ghi file, và tách khỏi phần phục vụ.
   - `bronze/ground_truth`, partition `date` (ngày UTC của `start`).
   - `bronze/irrigation_events`, partition `date` và `kind`.
2. **Lịch sử tưới gồm ba nguồn** (`kind`):
   - `command`: `pump_command.v1` do core ghi thẳng vào Kafka, không có envelope.
   - `result`: kết quả lệnh.
   - `state`: mọi lần đổi trạng thái bơm, kể cả của bộ điều khiển cục bộ.

   Nhà kính/zone của `state` và `result` lấy từ MQTT topic, vì payload không có. Ba nguồn parse chung một schema hợp.
   Topic `iot.irrigation.events` của thiết kế chưa có ai ghi và chưa có contract, nên chưa archive; khi core ghi kèm
   contract thì thêm nguồn thứ tư.
3. **Mỗi record một dòng, kể cả hỏng.**
   - `raw_value` giữ nguyên byte.
   - `quality`/`error_reason` báo envelope hỏng, lỗi parse của bridge, hoặc thiếu field/sai enum.
   - Nhãn ground truth parse lỗi vẫn còn và đọc lại được. `details` (object khác nhau theo loại lỗi) lưu dạng chuỗi
     JSON nguyên văn.
   - `start`/`end` đổi tên thành `start_time`/`end_time`, vì `end` là từ khóa SQL.
4. **`failOnDataLoss` khác nhau theo dataset.**
   - Ground truth: bật, vì offset hết retention là mất nhãn thật.
   - Lịch sử tưới: tắt, vì topic compacted có lỗ offset hợp lệ.
   - Cả hai đọc từ `earliest`, nên phần còn trong Kafka lúc Q6 khởi động được lấy lại.
5. **Trigger 5 phút** (`Q6_TRIGGER_INTERVAL`): lượng nhỏ (vài trăm bản mỗi giờ), nên trigger dài cho ít file hơn
   (khoảng 288 file mỗi ngày mỗi dataset) mà vẫn đủ mới cho batch.
6. **Nhãn late/duplicate phát lúc bản tin thật sự được gửi** (sửa simulator, ADR-0008).
   - Trước đây nhãn phát lúc tạo bản tin, trong khi bản tin còn được giữ thêm 30–300 s.
   - Simulator khởi động lại giữa chừng thì bản tin mất mà nhãn vẫn còn, tức nhãn nói sai.
   - Giờ nhãn và bản tin cùng mất hoặc cùng còn.
7. **`verify_q6.py`** kiểm hai thứ:
   - Offset của cả hai dataset so với Kafka: trùng, thiếu, thừa, khác byte. Với topic compacted thì không tính lỗ hổng.
   - Từng nhãn instant so với bản tin cảm biến trong bronze: spike đúng giá trị đã gửi, duplicate ≥ 2 bản, late trễ
     đủ `delay_s`, malformed invalid đúng lý do.

## Bằng chứng (stack thật, 2026-12-06)

- **Batch đầu:** 859 bản ground truth (toàn bộ đang có trong Kafka) và 596 sự kiện tưới (6 result, 590 state). 5
  lệnh bơm cũ đã bị Kafka xóa theo hạn giữ 1 ngày trước khi Q6 chạy. Mỗi batch sau mất 0,8–7 s.
- **`verify_q6.py`** cho lượt simulator `45412e2d`:
  - Ground truth: 1.109 offset khớp từng byte với Kafka, 0 trùng, 0 lỗ hổng.
  - Lịch sử tưới: 608 offset khớp.
  - Nhãn so với bản tin cảm biến trong bronze: late 81/81 (trễ đủ `delay_s`), duplicate 49/49 (≥ 2 bản), malformed
    8/8 (invalid đúng lý do), spike 5/5 (đúng giá trị đã gửi).
- **Lỗi ground truth tìm ra nhờ đối chiếu:** trước khi sửa simulator, 23 nhãn late không có bản tin. Tất cả có giờ gửi
  sau lúc simulator khởi động lại (09:11:36): bản tin đang giữ trong bộ nhớ mất, nhãn đã phát thì còn. Sau khi sửa
  (quyết định 6) thì không còn nhãn nào như vậy.
- **Lỗi kéo dài không có `end`:** 1 lỗi stuck bị cắt ngang khi deploy lại simulator, đúng trường hợp ADR-0008 đã
  ghi.
- **Đường lệnh:** một lệnh thử `off` có đánh dấu `test-q6`, gửi tới zone tự điều khiển gh02/z1 (không zone nào nhận,
  không tác động thiết bị). Lệnh vào bronze với `kind = command`, `quality = valid`, không envelope, đủ field.
- **Lịch sử trạng thái:** 12 zone, mỗi zone 49–57 bản. Phần lớn là trạng thái `off` retained mà simulator gửi mỗi lần
  khởi động, cộng các lần bật/tắt thật (gh02/z3 có thêm on/off của pump_fault).

## Hệ quả

- Bản `iot.actuator.state` đã bị compact trước khi Q6 chạy thì không lấy lại được; từ lúc Q6 chạy thì đủ.
- Lệnh bơm chỉ giữ 1 ngày trên Kafka: Q6 dừng quá 1 ngày thì mất lệnh trong khoảng đó mà không báo (do
  `failOnDataLoss` tắt).
- Đo precision/recall của cảnh báo theo ground truth (A06-04) giờ có thể đọc từ lake thay vì Kafka.
