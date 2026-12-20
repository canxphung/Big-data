# ADR-0014: Chế độ cloud: lake trên Cloudflare R2, Kafka/Cassandra/Redis/MongoDB dạng dịch vụ

- Trạng thái: chấp nhận (2026-12-21, A08-01, A08-02, A08-03). Contract không đổi. **Đã kiểm kết nối chỉ đọc bốn dịch vụ;
  chưa chạy cả stack cloud, chưa kiểm MongoDB cloud.**
- Phạm vi:
  - `infra/compose/cloud-{lake,kafka,cassandra,redis,mongo}.yaml`, biến `CLOUD` và `make cloud-check` trong Makefile;
  - `bigdata/spark/common/{lake,kafka_conf,redis_conf,cassandra_conf}.py`, `batch/lake_probe.py`;
  - cầu nối MQTT (`KAFKA_COMPRESSION`, kiểm cấu hình SASL), core (`kafka_security.py`, Redis TLS);
  - `infra/kafka/check_topics.py`, `infra/cassandra/apply_schema.py`, `infra/spark/connectors.txt`.

## Bối cảnh

Chủ repo muốn chuyển các kho dữ liệu lên cloud, chọn Cloudflare cho phần HDFS và giao phần còn lại cho người làm quyết
định. Bản local phải giữ nguyên làm mặc định để phát triển, demo không cần mạng và chạy lại số đo.
Lựa chọn Cassandra hiện tại do chủ repo chốt là **Azure Cosmos DB for Apache Cassandra, Capacity mode Serverless**.
MongoDB cho auth cũng dùng cloud; chủ repo chọn database mới, không migrate dữ liệu local.

## Quyết định

| Thành phần | Local (mặc định) | Cloud | Cờ |
| --- | --- | --- | --- |
| Lake | HDFS 3.4 | Cloudflare R2 qua `s3a://` | `CLOUD=lake` |
| Kafka | Kafka 3.8 KRaft | Azure Event Hubs, gói Standard trở lên | `CLOUD=kafka` |
| Cassandra | Cassandra 4.1 | Azure Cosmos DB for Apache Cassandra, Serverless | `CLOUD=cassandra` |
| Redis | Redis 7.2 | Azure Managed Redis, chính sách `NoCluster` | `CLOUD=redis` |
| MongoDB (auth) | MongoDB 7 | MongoDB cloud qua URI đầy đủ `MONGODB_URI` | `CLOUD=mongo` |
| Spark, API, web, auth, Mosquitto, simulator | container | vẫn là container, trên một máy ảo | |

1. **Chỉ đổi biến môi trường và overlay.** Code xử lý, schema, topic và API không đổi. `compose.yaml` đọc địa chỉ và đăng
   nhập từ `.env`; overlay chỉ tắt container local và thay bước init. `make up` không có `CLOUD` cho cấu hình như cũ
   (đã so `docker compose config` trước và sau: chỉ thêm biến mới để trống).
2. **Chuyển từng phần được.** Năm overlay độc lập, ghép tùy ý; `CLOUD=1` là cả năm và cần `MONGODB_URI`. Dùng danh sách
   `CLOUD=lake,kafka,cassandra,redis` nếu muốn giữ MongoDB local.
3. **Ba service init giữ tên, đổi việc.** `hdfs_init` thử ghi/đọc/xóa trên lake, `kafka_init` kiểm đăng nhập và đủ topic,
   `cassandra_init` tạo bảng. Sai cấu hình thì pipeline không khởi động, như khi local chưa sẵn sàng.
4. **Cấu hình thiếu hoặc mâu thuẫn là lỗi.** Có mật khẩu mà quên bật SASL/TLS thì dừng, không âm thầm nối bằng plaintext.
5. **Checkpoint của Q1/Q6 vẫn nằm cùng lake** như contract. HDFS ghi checkpoint nguyên tử bằng đổi tên; trên S3 đổi tên là
   chép rồi xóa. Spark dùng `AbortableStreamBasedCheckpointFileManager` (jar `spark-hadoop-cloud`): object chỉ hiện ra
   khi đóng stream. Checkpoint của Q2–Q5 ở volume cục bộ như cũ.
6. **Lake S3 dùng `hadoop-aws` 3.3.4**, đúng phiên bản Hadoop trong image Spark 3.5.7. Image tăng khoảng 280 MB
   (`aws-java-sdk-bundle`), kể cả khi chạy local.
7. **Capacity mode Cosmos phải khớp tài khoản.** `.env` đặt `COSMOS_CAPACITY_MODE=serverless`: init giữ cú pháp CREATE
   KEYSPACE chuẩn (Cosmos bỏ qua replication), không gửi throughput. Schema/TTL giữ nguyên. Mặc định biến này vẫn là
   `provisioned` để giữ cấu hình cũ; chỉ chế độ đó đọc `COSMOS_KEYSPACE_RUS` và cấp throughput dùng chung cho keyspace.
8. **MongoDB cloud chỉ thay kết nối auth.** Overlay tắt container `mongodb` và bỏ dependency của auth lên MongoDB local;
   không đổi volume, không restore/seed. `make cloud-check CLOUD=mongo` dùng Mongoose có sẵn trong image auth để đăng nhập
   và PING, không import models, không tạo collection/index/user và không log URI chứa mật khẩu.

## Khác biệt của từng dịch vụ và cách xử lý

| Dịch vụ | Giới hạn (theo tài liệu, 12/2026) | Xử lý |
| --- | --- | --- |
| R2 | `UploadPartCopy` không hỗ trợ điều kiện ETag mà S3A dùng khi đổi tên file lớn | Ngưỡng multipart 1 GB, file của lake cỡ MB nên không chạm tới |
| R2 | Tính tiền theo request | Giữ directory marker, giãn nhịp trigger (bảng dưới) |
| Event Hubs | Chỉ nhận nén `gzip`, và chỉ ở gói Premium/Dedicated | `KAFKA_COMPRESSION=none` với gói Standard |
| Event Hubs | Giữ dữ liệu tối đa 7 ngày ở Standard; local giữ 14 và 30 ngày ở ba topic | Tạo topic với 168 giờ; Q6 chép ground truth và lịch sử tưới vào lake mỗi vài phút |
| Event Hubs | 10 event hub mỗi namespace ở Standard, hệ thống dùng 8 | `make backfill` cần thêm 3 topic mỗi lượt nên chỉ chạy với Kafka local |
| Event Hubs | Đóng kết nối rảnh sau 240 giây | Client tự đóng/làm mới sau 180 giây |
| Cosmos DB | cqlsh 4.x không nối được | `apply_schema.py` dùng driver Python |
| Cosmos DB | Bỏ qua option lúc tạo bảng, nhưng có hỗ trợ TTL | Đặt lại TTL bằng `ALTER TABLE` |
| Cosmos DB Serverless | Không nhận throughput/shared throughput khi tạo, chỉ một region; có thể bị throttling | Đặt `COSMOS_CAPACITY_MODE=serverless`, theo dõi RU/throttling và điều chỉnh tải Spark bằng `CASSANDRA_WRITE_*` |
| Managed Redis | Bản chia shard từ chối script Lua chạm nhiều khóa | Chính sách `NoCluster`; `make cloud-check` thử đúng trường hợp này |

## Số đo request trên lake S3

Đo trên bộ giả lập S3 (moto), Q1 ghi 10 loại cảm biến của một ngày, trung bình 22 batch:

| | Loại A (PUT + LIST) | Loại B (HEAD + GET) | Xóa |
| --- | --- | --- | --- |
| Một batch Q1 | 45 | 58 | 0 (14 nếu không giữ directory marker) |
| Một lần B0 ghi lại ngày có 230 file bronze | 67 | 1.676 (≈ 7,3 mỗi file) | 6 |
| Một lần B0 thấy ngày không đổi | 8 | 19 | 0 |

Suy ra cho 30 ngày, chỉ tính Q1 và B0 của ngày hiện tại (R2 miễn phí 1 triệu loại A và 10 triệu loại B mỗi tháng):

| Nhịp | Q1 loại A | B0 loại B |
| --- | --- | --- |
| Mặc định local: Q1 60 giây, B0 15 phút | 1,9 triệu | ≈ 151 triệu |
| Đề nghị cho cloud: Q1 5 phút, B0 1 giờ | 0,4 triệu | ≈ 7,6 triệu |

Đây là ước lượng từ bộ giả lập, chưa gồm Q6, B1–B3; phải xem số thật trên trang R2 sau ngày đầu.

## Kiểm chứng

Đã chạy (2026-12-21), không dùng Docker và không dùng tài khoản cloud:

- **Kafka 4.2.2 thật, bắt đăng nhập SASL/PLAIN** (username `$ConnectionString`, không TLS) + S3 giả lập: producer của cầu
  nối, lệnh bơm của core, `spark_bronze` ghi bronze, bị `SIGKILL` giữa chừng rồi chạy tiếp từ checkpoint trên S3.
  `verify_q1.py`: 10.000/10.000 bản ghi khớp, 0 thiếu, 0 trùng, 0 khác byte. Mật khẩu không xuất hiện trong log.
- **Lake S3** (`bigdata/tests/test_spark_s3_lake.py`): Q1, khởi động lại, B0 ghi đè, xóa file mồ côi, retention.
- **S3A qua HTTPS** tới Amazon S3 bằng khóa giả: bắt tay TLS được, bị từ chối 403 như mong đợi.
- **Redis TLS** với redis-py 5.0.8 (core) và 6.4.0 (Spark) trên server TLS thử: nối được khi chứng chỉ đúng, từ chối khi
  sai tên host hoặc CA lạ.
- **Cosmos Serverless (offline):** schema plan không gửi throughput, bỏ qua RU/s còn sót, giữ nguyên bảng/TTL; mode sai
  bị từ chối. `test_cloud_conf` 23 PASS; `test_cloud_mode` 9 PASS kiểm cả việc truyền capacity mode vào init; env examples
  6 PASS, contracts 19 PASS. Chưa xác nhận CQL này trên tài khoản Cosmos thật.
- **MongoDB cloud (offline):** `test_cloud_mode` 10 PASS, gồm đủ 31 tổ hợp của năm overlay và giữ MongoDB local khi chưa
  bật `CLOUD=mongo`; env examples 6 PASS, contracts 19 PASS. Script check MongoDB qua kiểm tra cú pháp Node và từ chối URI
  trống/sai định dạng mà không lộ mật khẩu. Chưa thử URI cloud thật.

Kiểm tra kết nối chỉ đọc với tài khoản thật: R2 liệt kê bucket/prefix, Event Hubs đăng nhập Kafka/metadata (sau khi sửa
bootstrap từ 443 sang 9093), Cosmos DB đăng nhập/CQL SELECT, Redis PING và Lua nhiều khóa đều đạt. Event Hubs còn thiếu
8 topic, Cosmos còn thiếu keyspace `iot`/5 bảng, prefix R2 đang trống; chưa thử ghi hoặc khởi tạo tài nguyên qua các check này.

**Chưa chạy:** MongoDB cloud; build image và cả stack bằng Docker ở chế độ cloud; hiệu năng và chi phí. Không coi A08 hay
G5 đạt khi chưa có `make cloud-check CLOUD=1` và một lượt chạy trên tài khoản thật.

## Hệ quả

- Số đo trong báo cáo (E1–E5, F1–F11) là của bản local; chạy cloud phải đo lại.
- Dữ liệu cũ trong HDFS/Cassandra/Redis local không tự chuyển lên cloud.
- Offset Kafka không chuyển được giữa hai broker. Checkpoint cũ không dùng được với Kafka mới, nên chế độ cloud phải chạy
  bằng volume riêng (`COMPOSE_PROJECT_NAME`), xem [runbook](../runbooks/cloud-deployment.md).
