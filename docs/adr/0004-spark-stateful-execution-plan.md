# ADR-0004: Execution plan Spark stateful (Q3 aggregate, Q4 alerts)

- Trạng thái: chấp nhận (2026-12-05, A03-01/A03-04/A03-05). Đóng mục "execution plan Spark stateful (A03-01)" còn chờ ở ADR-0001.
- Phạm vi: Spark 3.5.7 (image `infra/spark`), các query trong `bigdata/spark/streaming/stream_processor.py`.

## Bối cảnh

Spark 3.5 không cho nối nhiều phép stateful ở update/complete mode. Thiết kế gốc dự định loại trùng (`dropDuplicatesWithinWatermark`) rồi gộp cửa sổ ở update mode, nên không chạy được như vậy (kế hoạch mục 5.5).

## Quyết định

1. **Q3 dùng append mode, chỉ ghi cửa sổ đã chốt.** Chuỗi xử lý: bản valid → `withWatermark(event_ts, 2 phút)` → `dropDuplicatesWithinWatermark(message_id)` → cửa sổ tumbling 1 phút → `iot.sensor_agg_1m` với `is_final = true`.
   - Spike trên Spark 3.5.7: dùng rate source có bản trùng, plan gồm hai toán tử `dedupeWithinWatermark` và `stateStoreSave`. Cửa sổ được chốt và đếm mỗi `message_id` một lần.
   - Độ trễ khoảng 1 phút (cửa sổ) + watermark + một batch.
   - Không ghi giá trị tạm thời (provisional): một query update chạy song song có thể ghi đè dòng đã chốt bằng số chưa đủ khi hai query lệch tiến độ. Giá trị của phút đang chạy lấy từ raw (Q2) hoặc latest (Q5).
   - Bản ghi tới sau watermark bị bỏ ở speed layer; Spark đếm vào `numRowsDroppedByWatermark`, log mỗi phút. Batch job tính lại từ lịch sử.
   - Chạy lại batch chỉ upsert đúng giá trị đã tính, không cộng dồn: append mode, state lưu trong checkpoint, khóa Cassandra theo cửa sổ.
2. **Q4 dùng `applyInPandasWithState` theo thiết bị** `(greenhouse, zone, sensor)`, với `GroupStateTimeout.ProcessingTimeTimeout`.
   - Luật nằm trong `alert_rules.py` (Python thuần, test không cần Spark). Trạng thái là một chuỗi JSON.
   - Timeout đặt lại bằng `stale_after_s` mỗi khi có dữ liệu. Spark chạy micro-batch không dữ liệu để xử lý timeout, nên phát hiện được `device_silent` cả khi mọi thiết bị ngừng gửi.
   - Chống nháy: `threshold` chỉ đổi mức sau 3 bản ghi liên tiếp. `alert_id` là hash của (thiết bị, rule, lúc bắt đầu); chỉ phát khi mở, đổi mức hoặc phục hồi.
3. **Trạng thái bơm cho luật bơm.** Đọc `iot.actuator.state` làm một stream thứ hai (từ `earliest`), union với bản ghi cảm biến, gán vào thiết bị `water_flow` cùng zone. Thiết kế gốc dự định join trong `foreachBatch`; cách này thay vì vậy giữ dòng thời gian bơm trong state, nên lấy được trạng thái bơm **tại event_time** của từng bản ghi lưu lượng.
   - Luật đánh giá cửa sổ kết thúc trước bản ghi lưu lượng mới nhất 10 giây (2 chu kỳ trigger), vì hai topic có thể rơi vào hai micro-batch liên tiếp.
   - Chờ bơm ổn định `pump_on_no_flow_after_s` (30 giây, lấy từ catalog), cần ít nhất 5 mẫu.
4. **Bản ghi cảm biến của Q4 bắt đầu từ `latest`**: cảnh báo là thời gian thực, không phát lại quá khứ. Q2/Q3 bắt đầu từ `earliest`.
5. **Đầu ra Q4**: Kafka `iot.alerts` theo schema `alert.v1` (`packages/contracts/schemas/alert.v1.schema.json`, mới), và Cassandra `iot.alerts`, mỗi episode một dòng ở trạng thái mới nhất. Trong một batch, transition cuối của mỗi `alert_id` thắng.
6. **Tài nguyên**: 4 query (Q2, Q3, Q4, Q5) trong một ứng dụng, `local[4]`, driver 1,5 GB, giới hạn container 3 GB.

## Bằng chứng (stack thật, 2026-12-05)

- **Q3**:
  - Đọc bù toàn bộ lịch sử trong Kafka, sau đó chốt 111 cửa sổ mỗi phút.
  - 11 cửa sổ mẫu (thời gian thực, gần đây, hôm trước) khớp raw Q2 về count, avg, min, max.
  - Không bỏ bản ghi nào vì trễ.
- **Q4**:
  - Lúc khởi động mở 12 cảnh báo threshold (độ ẩm trên 80 %), cả 12 khớp schema.
  - Dừng simulator 45 giây: mở 75 `device_silent` qua các batch không dữ liệu. Bật lại: đóng 80, gồm 5 cảm biến chu kỳ chậm chạm timeout lúc đang restart.
  - Bơm báo ON mà lưu lượng bằng 0: `pump_no_flow` critical sau 54 giây theo đồng hồ thật. Báo OFF: đóng sau 56 giây.
- Batch Q5 khoảng 3,4–4,1 giây trong trigger 5 giây; RAM Spark khoảng 2,4 GB.

## Hệ quả

- Chưa có aggregate tạm thời; API `aggregates` cần ghi rõ dữ liệu chỉ tới phút đã chốt.
- `leak` mới được unit test, chưa thử trên stack thật, vì simulator chưa chèn lỗi rò (A02-03).
- Thêm query hay tăng tải thì nên tách Spark ra cluster (master/worker) hoặc nhiều ứng dụng: 4 query đã dùng gần hết nhịp 5 giây.
