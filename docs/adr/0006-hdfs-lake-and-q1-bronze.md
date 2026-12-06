# ADR-0006: Data lake HDFS và Q1 bronze

- Trạng thái: chấp nhận (2026-12-06, A01-03, A01-04, A03-02). Contract mới: `packages/contracts/lake.json` 1.0.0.
- Phạm vi: `infra/hadoop/`, service `namenode`, `datanode`, `hdfs_init`, `spark_bronze`;
  `bigdata/spark/streaming/bronze_stream.py`, `verify_q1.py`, `common/transforms.py` (`bronze_rows`).

## Bối cảnh

Kế hoạch (mục 5.3, A03-02) cần bronze giữ **mọi Kafka record đọc được**: JSON hỏng, invalid, trùng, trễ, kèm
topic/partition/offset, payload gốc và `error_reason`. Bronze phải nằm trước mọi bước lọc và loại trùng, ghi bằng
file sink gốc của Spark với checkpoint riêng, và có số đo file/dung lượng thật. Thiết kế gốc chọn HDFS 3.4, Parquet
partition theo `date`, `sensor_type`. Trước ADR này chưa có HDFS, nên chưa có tầng nào giữ được bản ghi hỏng hay
lịch sử quá 7 ngày (retention của Kafka) và 30 ngày (TTL của Cassandra).

## Quyết định

1. **HDFS 3.4.2 một namenode + một datanode** trong profile `pipeline`.
   - Image chính thức `apache/hadoop:3.4.2`, chỉ thêm `core-site.xml`, `hdfs-site.xml` và entrypoint. Image nặng
     (~3,5 GB, CentOS 7, Java 8), nhưng tự đóng image từ tarball thì phải tải ~500 MB mỗi lần build và tự lo
     checksum. Đổi sau được mà không sửa code, vì Spark chỉ biết `LAKE_URI`.
   - Dữ liệu nằm trên named volume `hdfs_namenode`, `hdfs_datanode` (mount tại `/data`, nơi image khai báo VOLUME).
     Namenode chỉ format khi chưa có `current/VERSION` và không bao giờ format lại. `clusterId` cố định, nên datanode
     vẫn khớp nếu namenode phải format trên volume mới.
   - `dfs.replication = 1`. Client HDFS tự chọn số bản sao khi tạo file, nên Spark cũng đặt
     `spark.hadoop.dfs.replication` (`LAKE_REPLICATION`). Không đặt thì mọi block bị báo thiếu bản sao.
   - Bật kiểm tra quyền; lake thuộc user `spark` (user của image Spark). Heap 384 MB / 256 MB, giới hạn container
     768 MB cho mỗi service (datanode đo được ~440 MB lúc ghi, gồm bộ nhớ native và page cache). UI namenode chỉ bind `127.0.0.1:9870`.
2. **`hdfs_init` idempotent.** Chờ namenode rời safe mode và có ít nhất một datanode sống, rồi tạo các thư mục của
   `layout` trong `lake.json` dưới `/iot`. Chỉ `chown` chính các thư mục gốc, không `-R`, nên vẫn nhanh khi lake đã
   lớn. Cuối cùng ghi thử một block bằng user `spark`, để kiểm tra cả quyền lẫn đường tới datanode. Lỗi nào cũng thoát
   mã ≠ 0, và `spark_bronze` không khởi động.
3. **Q1 là một ứng dụng Spark riêng (`spark_bronze`),** không thêm vào `spark_streaming`:
   - `spark_streaming` đã dùng 2,9/3 GB và gần hết nhịp 5 s cho 4 query (ADR-0004).
   - Lake hỏng hay chậm không làm dừng phần phục vụ (Q2–Q5); Q1 restart cũng không kéo các query kia theo.
   - Cấu hình: `local[2]`, driver 1 GB, giới hạn container 1,5 GB, trigger 60 s.
4. **Schema bronze trong `packages/contracts/lake.json`.** Mỗi record ra đúng một dòng, định danh bằng
   `(kafka_topic, kafka_partition, kafka_offset)`.
   - `raw_value` là nguyên byte value của record (envelope chứa payload gốc). Nhờ đó bronze không mất thông tin, kể
     cả khi envelope hỏng, và không phải liệt kê lại từng field của envelope.
   - Các cột parse sẵn (envelope, payload, `quality`, `status`, `error_reason`) dùng cùng hàm kiểm tra với Q2–Q5
     (`_validate`), nên phân loại khớp với các tầng sau.
5. **Partition xác định, không phụ thuộc giờ chạy:**
   - `date`: ngày UTC của `event_time` khi đọc được, có timezone và không phải `future_event`; ngược lại ngày của
     `ingest_time`; envelope hỏng thì ngày của Kafka timestamp. Đây là cách kế hoạch mô tả: bản không parse được
     nằm theo ngày nhận.
   - `sensor_type`: loại có trong catalog, ngược lại `_unknown`, nên dữ liệu lạ không sinh partition mới.
   - Bản tới trễ nằm đúng ngày của nó, nên B0/B1 đọc một ngày là đủ, không cần quét các ngày nhận sau.
6. **`future_event` so với `ingest_time` thay vì giờ chạy, ở mọi tầng.** Trước đây Q2–Q5 so với
   `current_timestamp()`, nên cùng một record đọc bù sau vài giờ có thể đổi từ invalid sang valid. Bridge gắn
   `ingest_time`, nên đó là mốc tin được. Với dữ liệu thời gian thực, hai cách chỉ lệch nhau vài giây.
7. **File sink gốc, checkpoint cùng lake** (`{LAKE_URI}/checkpoints/q1_bronze`):
   - File chỉ được tính là đã ghi khi có trong `_spark_metadata`: batch chạy lại sau sự cố không sinh dòng trùng, và
     người đọc dùng `spark.read.parquet` không thấy file của batch lỗi.
   - Checkpoint và `_spark_metadata` nằm cùng một hệ thống file nên mất hay còn cùng nhau. Nếu chỉ mất checkpoint,
     batch ID bắt đầu lại từ 0 và file sink sẽ bỏ qua các batch "đã có", tức mất dữ liệu mà không báo.
   - Lần đầu đọc từ `earliest` để lấy lại lịch sử còn trong Kafka. `failOnDataLoss = true`: offset đã hết retention
     thì dừng, không bỏ qua.
   - Gom theo `(date, sensor_type)` trước khi ghi: mỗi batch một file cho mỗi partition. Không gom thì mỗi task
     Kafka (6 partition) sinh một file cho mỗi partition dữ liệu.
8. **Checkpoint của Q2–Q5 giữ trên volume `spark_checkpoints`.** Chuyển sang lake phải migrate checkpoint đang chạy
   mà không có lợi ích rõ ràng, vì output của chúng là Cassandra/Redis, không phải lake.

## Bằng chứng (stack thật, 2026-12-06)

- **HDFS:** namenode và datanode healthy. `hdfs_init` tạo 6 thư mục thuộc `spark` và ghi thử block; chạy lại mất
  12,7 s, không đổi gì. `hdfs fsck /iot`: HEALTHY, 231 block, 0 block thiếu bản sao, 0 thiếu, 0 hỏng.
- **Đọc bù:** Kafka còn đủ từ offset 0, tổng 1.125.756 record (04–06/12). Q1 ghi hết trong 6 batch, khoảng
  200.000 record mỗi batch, 5–12 s mỗi batch, tổng khoảng 5 phút. Sau đó mỗi batch khoảng 1.000 record, mất 2,1–4,9 s
  trong nhịp 60 s.
- **`verify_q1.py`:** so cả 1.125.756 offset với Kafka: 0 thiếu, 0 thừa, 0 khác byte/key; 0 offset trùng, 0 lỗ
  hổng ở cả 6 partition.
- **Dung lượng:** 183 MB cho 1.125.756 dòng, tức 163 byte/dòng kể cả `raw_value`. Segment Kafka của topic khoảng
  302 MiB, tức khoảng 280 byte/record. Batch đọc bù cho file trung bình 2,2 MB.
- **Bản ghi hỏng:** bơm qua MQTT 7 bản có đánh dấu. Cả 7 đều nằm trong bronze, đúng partition:
  - `invalid_json`, `invalid_utf8` (payload base64) và `unknown_sensor_type` vào `_unknown`.
  - `unit_mismatch` vào `temperature`.
  - `future_event` (năm 2099) và `naive_timestamp` có `event_time = null` và nằm theo ngày nhận.
  - Một tin thật gửi lại y hệt nằm ở 2 offset, cùng `message_id`.
  - Tầng sau không bị ảnh hưởng: Cassandra có đúng 1 dòng cho `message_id` đó, Q2 đếm 6 invalid và không ghi bản nào,
    Q4 không mở cảnh báo nào.
- **Sự cố:**
  - Tạo lại container (SIGTERM): Q1 đọc tiếp từ checkpoint, offset nối liền.
  - `kill -9` driver giữa pha ghi file (07:58:03): container khởi động lại và chạy lại batch 19 đúng một lần. Lần ghi
    dở để lại 3 file không có trong `_spark_metadata`. Đối chiếu sau đó: 0 offset trùng, 0 lỗ hổng, 300.000 offset
    cuối khớp từng byte.
  - Tạo lại datanode giữa hai batch: batch sau ghi bình thường (4,9 s).
  - Restart namenode (19 s, gồm safe mode): batch sau ghi bình thường, Spark không phải restart.
- **Tài nguyên:** `spark_bronze` khoảng 0,8 GB lúc chạy đều, 1,34 GB lúc đọc bù; namenode 320 MB; datanode 440 MB.
  Tạo lại `spark_streaming` để nạp code mới không mở cảnh báo giả nào.

## Hệ quả

- File nhỏ: khoảng 10 file mỗi phút ở nhịp 60 s, NameNode giữ thêm khoảng 30 nghìn đối tượng mỗi ngày. B0
  ([ADR-0007](0007-b0-silver-and-b1-source.md)) gộp vào silver nên batch không đọc file nhỏ; bản thân bronze vẫn giữ
  chúng.
- Retention 1 năm của bronze chưa có job thực thi.
- Batch chết giữa lúc ghi để lại file mồ côi (3 file sau lần thử trên). Spark không đọc chúng, nhưng công cụ đọc
  thẳng thư mục sẽ đếm trùng, và chúng chiếm chỗ. B0 xóa file như vậy khi đủ cũ (ADR-0007).
- RF = 1: mất ổ của datanode là mất lake, giống Kafka RF = 1 (kế hoạch mục 5.3).
- Metrics của Q1 chưa có trên `pipeline:metrics:latest` và dashboard; xem bằng log `spark_bronze`, Spark UI cổng
  4041, hoặc `verify_q1.py`.
- Từ máy host chỉ xem được thư mục qua UI 9870. Tải file qua WebHDFS không được, vì namenode trả địa chỉ nội bộ của
  datanode.
- B1 đọc silver từ ADR-0007 (trước đó đọc Cassandra, ADR-0005).
