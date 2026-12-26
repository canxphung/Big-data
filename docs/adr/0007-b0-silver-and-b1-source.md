# ADR-0007: B0 bronze → silver, B1 đọc silver

- Trạng thái: chấp nhận (2026-12-06, A06-02, A06-03). Contract: `lake.json` 1.1.0 (thêm `silver/sensor_readings`),
  OpenAPI 1.5.1 (chỉ đổi mô tả nguồn của `daily-stats`).
- Phạm vi: `bigdata/spark/batch/compact_and_clean.py`, `batch/daily_stats.py`, `batch/scheduler.py`,
  `common/lake.py`, service `spark_batch`.

## Bối cảnh

Kế hoạch (A06-02) cần B0 loại trùng toàn phần, chỉ giữ bản hợp lệ, gộp file. Bản ghi tới trễ phải được đưa vào bằng
cách xử lý lại một số ngày gần nhất (số ngày cấu hình được). B0 chỉ được ghi đè đúng ngày đang xử lý, và chạy lại
không được nhân kết quả.

Bronze (ADR-0006) có đủ dữ liệu nhưng không hợp để batch đọc trực tiếp: lẫn bản invalid và bản trùng, khoảng 10 file
nhỏ mỗi phút, và mỗi dòng mang cả `raw_value`. B1 đang đọc Cassandra, nơi chỉ giữ 30 ngày (ADR-0005).

## Quyết định

1. **Silver `silver/sensor_readings`**, partition `date` (ngày UTC, cùng partition với bronze) và `greenhouse_id`.
   Schema nằm trong `lake.json`.
   - Chỉ chứa bản `quality = valid`. Bản invalid ở lại bronze kèm `error_reason`.
   - Mỗi `message_id` một dòng: giữ lần nhận đầu tiên theo `(kafka_timestamp, kafka_partition, kafka_offset)`.
     `copies` ghi số dòng bronze của message_id đó. Mỗi dòng giữ cả topic/partition/offset của bản được chọn, nên
     truy ngược được về Kafka.
   - Bản valid luôn có event_time dùng được, nên mọi bản sao của một message_id nằm cùng một partition `date` của
     bronze. Vì vậy loại trùng trong một ngày cũng là loại trùng toàn phần.
   - Cảm biến scope nhà kính lưu `zone_id = '_greenhouse'` như Cassandra, nên B1 nối với topology không cần xử lý null.
   - Cùng message_id mà nội dung khác (thiết bị dùng lại ID) vẫn chỉ giữ một dòng. Số ca này được đếm vào manifest
     (`conflicting_message_ids`), không bị bỏ qua lặng lẽ.
2. **Ghi đè động theo partition:** chỉ thay các `(date, greenhouse_id)` của ngày đang xử lý; mỗi partition một file,
   sắp theo zone, cảm biến, event_time.
3. **Xử lý lại có giới hạn và bỏ qua ngày không đổi.**
   - Mỗi lần chạy xét `B0_LOOKBACK_DAYS` ngày UTC gần nhất (mặc định 2, tức 3 ngày).
   - Bronze chỉ thêm file khi có bản ghi mới, kể cả bản tới trễ, và tên file có UUID nên không bao giờ lặp. Chữ ký của
     một ngày là số file cộng sha256 của danh sách tên file (theo `_spark_metadata`).
   - Chữ ký trùng với manifest lần trước thì bỏ qua ngày đó. Nhờ vậy lặp lại mỗi 15 phút vẫn rẻ.
   - Ngày cũ hơn khoảng lookback chạy tay: `make batch JOB=compact DATE=... [FORCE=1]`.
4. **Manifest mỗi ngày** ở `silver/_manifests/sensor_readings/date=D.json`, ghi ra file tạm rồi đổi tên. Nội dung:
   số dòng bronze, invalid theo lý do, số bản trùng đã bỏ, số message_id trùng khác nội dung, số dòng/file/byte
   silver, chữ ký bronze, phiên bản contract.
5. **B0 dọn file mồ côi của bronze:** file Parquet không có trong `_spark_metadata` và cũ hơn `B0_ORPHAN_MIN_AGE_S`
   (mặc định 1 giờ). Batch Q1 chỉ mất vài giây, và một batch chạy lại luôn ghi file tên mới, nên file đủ cũ mà ngoài
   metadata không bao giờ được commit nữa.
6. **B1 đọc silver theo mặc định** (`DAILY_STATS_SOURCE`, `--source`).
   - Đọc các ngày UTC phủ ngày địa phương, chỉ các thư mục cần thiết nhờ partition `date`/`greenhouse_id`.
   - Bảng đích và API không đổi.
   - `--source cassandra` được giữ để đối chiếu hai nguồn.
7. **Scheduler B0 → B1.**
   - B0 lỗi thì B1 không chạy ở chu kỳ đó.
   - B0 báo những ngày UTC vừa ghi lại. B1 tính lại các ngày địa phương đã qua chạm tới những ngày đó (trong khoảng
     lookback). Các ngày này nằm trong hàng chờ tới khi B1 thành công.
   - Đây chưa phải DAG có khóa của A06-07: chưa có khóa liên tiến trình, chưa có B2.

## Bằng chứng (stack thật, 2026-12-06)

- **Lần chạy đầu** (04–06/12 UTC):
  - 90.158 / 568.665 / 506.010 dòng silver.
  - Mỗi ngày 3 file (một file mỗi nhà kính), 4,8 / 31,1 / 27,6 MB, khoảng 55 byte/dòng (bronze 163).
  - Ngày 06/12 bỏ 1 bản trùng và 6 bản invalid (các bản bơm thử của ADR-0006), xóa 3 file mồ côi của phép thử
    `kill -9`.
- **B1 hai nguồn cho cùng kết quả:** ngày 05/12 từ Cassandra và từ silver cùng 111 dòng, 402.993 bản. Mọi trường
  (count, avg, p95, min, max, tỷ lệ trong ngưỡng, first/last) trùng khớp ở cả 111 dòng; gh01/z1/temperature vẫn 4.819.
- **Scheduler, chu kỳ đầu:** B0 bỏ qua 04 và 05/12 (bronze không đổi), ghi lại 06/12, mất 31 s. B1 chốt 05/12 và tính
  tạm 06/12, mất 19 s.
- **Bản tới trễ:** gửi lại y hệt một tin thật có event_time 05/12 20:56Z.
  - Bronze 05/12 có thêm file thứ 41. B0 thấy chữ ký đổi và ghi lại ngày 05/12.
  - Silver vẫn 568.665 dòng: bản trùng bị bỏ, dòng giữ lại có `copies = 2` và offset của bản gốc.
  - Toàn silver không có message_id nào lặp; Cassandra vẫn 1 dòng cho message_id đó.
- **Chạy lại:** ngày không đổi được bỏ qua; `--force` cho đúng số dòng cũ (test Spark).
- **Tài nguyên:** đỉnh bộ nhớ của `spark_batch` là 1,41 GB (gồm page cache); giới hạn nâng lên 2 GB.

## Hệ quả

- Bronze vẫn giữ file nhỏ (khoảng 14 nghìn file mỗi ngày); silver chỉ giải quyết phía đọc của batch. Muốn giảm tải
  NameNode phải dùng retention của file sink cùng một job lưu trữ bronze theo ngày (chưa làm).
- Silver chưa có job xóa (thiết kế: giữ vĩnh viễn).
- Ngày bị ghi lại thì đọc lại cả bronze của ngày đó (10–20 s ở tải demo), không xử lý tăng dần theo file.
- Ghi đè động chỉ thay partition có trong kết quả mới. Bronze chỉ tăng nên không còn partition cũ thừa; nếu catalog
  đổi làm một nhà kính mất hết bản valid của một ngày, partition cũ của nó phải xóa tay.

## Bổ sung (2026-12-26): định danh bản tin và thiết bị khai sai mã

`lake.json` 1.6.0. Thay phần "mỗi `message_id` một dòng" ở quyết định 1.

1. **Khóa loại trùng là `(device_id, boot_id, message_id)`** (`EVENT_IDENTITY` trong `common/transforms.py`), dùng
   chung cho B0, B1 và Q3.
   - Contract chỉ yêu cầu `message_id` là chuỗi ổn định qua retry. Thiết bị đánh số 1, 2, 3 thì hai thiết bị, kể cả
     ở hai nhà kính khác nhau, trùng `message_id`, và khóa cũ bỏ mất một bản thật.
   - Bản gửi lại phải giữ nguyên cả ba trường. Simulator và replay đang làm đúng như vậy.
2. **Lý do lỗi mới `identity_mismatch`:** `device_id` không phải `{gh}-{zone}-{sensor}` (scope nhà kính:
   `{gh}-{sensor}`) của chính payload, hoặc bản tin tới từ topic khác với các trường đó. Bản này là `invalid`: ở lại
   bronze, không vào silver, Cassandra, Redis, và không vào Q4 (nếu vào sẽ che mất `device_silent` của thiết bị thật).
   Replay/backfill ghi thẳng Kafka không có `mqtt_topic` thì chỉ kiểm tra `device_id`.
3. **Checkpoint Q3 cũ dùng tiếp được.** Khóa state vẫn là một cột chuỗi (`event_key`, JSON của ba trường). Bản tin tới
   trước lúc nâng cấp và được gửi lại sau đó, trong vòng 2 phút, bị Q3 đếm hai lần; B0/B1 không bị.
4. **Không cần tính lại silver cũ** nếu manifest ghi `conflicting_message_ids = 0`. Ngày khác 0 thì
   `make batch JOB=compact DATE=... FORCE=1` rồi `JOB=daily`.

Còn lại, chưa giải quyết:

- Chưa có chủ sở hữu. Hai người cùng cấu hình `gh01/z1` và gửi đúng topic của nó vẫn bị trộn vào nhau: cần tài khoản
  và ACL theo thiết bị ở MQTT broker (`mosquitto.conf` đang `allow_anonymous true`) và ánh xạ user với nhà kính.
- Khóa của `iot.sensor_readings` không có `boot_id`: cùng luồng, cùng `event_time` (ms) và cùng `message_id` ở hai lần
  khởi động vẫn đè nhau trong Cassandra. Đổi khóa phải tạo lại bảng.
