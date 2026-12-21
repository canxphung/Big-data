# Chạy với dịch vụ cloud

Đưa từng kho dữ liệu lên dịch vụ cloud, phần còn lại vẫn chạy bằng Docker Compose trên một máy ảo. Quyết định và giới hạn:
[ADR-0014](../adr/0014-cloud-services.md). Cài máy ảo, tên miền, HTTPS: [server-deployment.md](server-deployment.md).

> **Trạng thái:** đã kiểm đăng nhập/đọc trên R2, Event Hubs, Cosmos DB Cassandra và Managed Redis thật; **chưa chạy cả stack
> Docker ở chế độ cloud hoặc kiểm tra ghi end-to-end**. MongoDB cloud chưa thử khi `MONGODB_URI` còn trống. Các lệnh `az`
> dưới đây viết theo tài liệu, chưa chạy. Chuyển từng phần được bằng `CLOUD=lake`, `CLOUD=mongo`, v.v.

## 0. Chuẩn bị

1. Ưu tiên máy ảo, Event Hubs, Cosmos DB và Redis cùng region Azure. Cosmos DB Serverless chỉ có một region; nếu tài khoản
   đã tạo, dùng đúng region/endpoint của tài khoản đó.
2. Dùng máy mới, hoặc tách volume với bản local bằng một dòng trong `.env`. Checkpoint và offset của Kafka local không dùng
   được với Event Hubs:

   ```bash
   COMPOSE_PROJECT_NAME=greenhouse-cloud
   ```

3. Mọi khóa chỉ nằm trong `.env` (không commit) hoặc Infisical. Giá trị có `$`, `;` hoặc `=` phải bọc **nháy đơn**.
4. Đặt cảnh báo ngân sách trên cả Azure lẫn Cloudflare trước khi tạo tài nguyên.

## 1. Lake: Cloudflare R2

1. Trang quản trị Cloudflare → R2 → tạo bucket, ví dụ `greenhouse-lake` (Standard).
2. R2 → Manage API tokens → quyền **Object Read & Write**, giới hạn đúng bucket đó. Lưu Access Key ID và Secret Access Key;
   secret chỉ hiện một lần.
3. `.env`:

   ```bash
   LAKE_URI=s3a://greenhouse-lake/iot
   LAKE_S3_ENDPOINT=https://<ACCOUNT_ID>.r2.cloudflarestorage.com
   LAKE_S3_ACCESS_KEY_ID='...'
   LAKE_S3_SECRET_ACCESS_KEY='...'
   # R2 tính tiền theo request: giãn nhịp ghi. Đổi lại số liệu trong ngày trên web cập nhật mỗi giờ thay vì 15 phút.
   Q1_TRIGGER_INTERVAL='5 minutes'
   Q6_TRIGGER_INTERVAL='15 minutes'
   DAILY_STATS_INTERVAL_S=3600
   ```

4. `make cloud-check CLOUD=lake`, đạt thì `make up CLOUD=lake PIPELINE=1`.

Bucket tạo trong một jurisdiction (EU...) có endpoint riêng; chép endpoint từ trang quản trị.

## 2. Kafka: Azure Event Hubs

Cần gói **Standard** trở lên; Basic không có Kafka. Tên và số partition lấy từ `infra/kafka/create-topics.sh`:

```bash
RG=greenhouse; LOC=southeastasia; NS=<tên-namespace>
az group create -n $RG -l $LOC
az eventhubs namespace create -g $RG -n $NS -l $LOC --sku Standard --capacity 1
grep '^create ' infra/kafka/create-topics.sh | while read -r _ topic partitions _; do
  if [ "$topic" = iot.actuator.state ]; then policy="--cleanup-policy Compact"
  else policy="--cleanup-policy Delete --retention-time-in-hours 168"; fi
  az eventhubs eventhub create -g $RG --namespace-name $NS -n "$topic" --partition-count "$partitions" $policy
done
az eventhubs namespace authorization-rule create -g $RG --namespace-name $NS -n pipeline --rights Send Listen
az eventhubs namespace authorization-rule keys list -g $RG --namespace-name $NS -n pipeline \
  --query primaryConnectionString -o tsv
```

Chạy bằng `bash`. `.env` (username đúng nguyên văn chuỗi `$ConnectionString`):

```bash
KAFKA_BOOTSTRAP_SERVERS=<tên-namespace>.servicebus.windows.net:9093
KAFKA_SECURITY_PROTOCOL=SASL_SSL
KAFKA_SASL_MECHANISM=PLAIN
KAFKA_SASL_USERNAME='$ConnectionString'
KAFKA_SASL_PASSWORD='Endpoint=sb://...'
KAFKA_COMPRESSION=none
```

Một throughput unit nhận 1 MB/giây hoặc 1.000 bản tin/giây. Bài tải cao cần nhiều đơn vị hơn. `make backfill` chỉ chạy với
Kafka local.

## 3. Cassandra: Azure Cosmos DB for Apache Cassandra - Serverless

Lựa chọn hiện tại là **API Apache Cassandra**, **Capacity mode Serverless**, một region; giữ consistency **Session** mặc
định cho demo. Không chọn SKU, node, disk hoặc throughput RU/s. Đây là dịch vụ Cosmos DB, không dùng IP/private seed node
và mật khẩu của Azure Managed Instance for Apache Cassandra.

Trong tài khoản → **Connection String**, chép nguyên **CONTACT POINT**, **PORT**, **USERNAME**, **PASSWORD**. Host không kèm
`https://` hoặc port; port thường là `10350`, dùng giá trị portal hiển thị. Bật access-key authentication; trong Networking
cho phép IP public đầu ra của VM (thêm IP máy dev nếu thử từ máy dev), hoặc cấu hình private endpoint với mạng/DNS phù hợp.

`.env`:

```bash
CASSANDRA_HOST=<contact-point-từ-portal>
CASSANDRA_PORT=10350
CASSANDRA_USERNAME='<username-từ-portal>'
CASSANDRA_PASSWORD='<password-từ-portal>'
CASSANDRA_SSL=true
CASSANDRA_SSL_CA_FILE=
CASSANDRA_SSL_CHECK_HOSTNAME=false   # driver của API nối bằng IP, chứng chỉ chỉ có tên; vẫn kiểm CA
CASSANDRA_WRITE_CONCURRENCY=2
CASSANDRA_WRITE_BATCH_ROWS=1
COSMOS_CAPACITY_MODE=serverless
```

`COSMOS_CAPACITY_MODE=serverless` làm init tạo keyspace **không cấp throughput**, rồi tạo 5 bảng và đặt TTL theo schema chuẩn.
Không cần điền `COSMOS_KEYSPACE_RUS`: biến này bị bỏ qua ở serverless. Khóa, cột và TTL không đổi; Cosmos bỏ qua replication.
Serverless từ chối throughput/shared throughput khi tạo tài nguyên, xem [giới hạn serverless](https://learn.microsoft.com/en-us/azure/cosmos-db/serverless).

Chạy `make cloud-check CLOUD=cassandra`. Sau đó kiểm trên portal rằng mỗi bảng có **Time to Live** đúng như
`packages/contracts/cql/schema.cql`; không tự tạo bảng bằng khóa đoán. Mức ghi Spark `2/1` là điểm khởi đầu cho demo,
không phải giới hạn chi phí. Khi có `OverloadedException`, xem RU consumed/throttling trong Metrics và giảm tải ghi;
serverless không có RU/s cấp sẵn để chỉnh. Chưa kiểm chứng các bước này với tài khoản Cosmos thật.

Nếu dùng tài khoản **Provisioned throughput** đã có, đặt `COSMOS_CAPACITY_MODE=provisioned` (mặc định tương thích cấu hình
cũ) và `COSMOS_KEYSPACE_RUS=1000`. RU/s chỉ được đặt lúc tạo keyspace; đổi sau đó trên portal. Hai biến này không đổi
Capacity mode của tài khoản Azure.

## 4. Redis: Azure Managed Redis

Bắt buộc chính sách **NoCluster**: lệnh bơm và lịch tưới dùng script Lua nhiều khóa, bản chia shard từ chối. Đăng nhập bằng
access key mặc định tắt nên phải bật:

```bash
az redisenterprise create -g $RG -n <tên-redis> -l $LOC --sku Balanced_B0 --clustering-policy NoCluster \
  --access-keys-auth Enabled --client-protocol Encrypted --eviction-policy NoEviction --public-network-access Enabled
az redisenterprise database list-keys -g $RG --cluster-name <tên-redis>
```

`.env` (host chép từ portal):

```bash
REDIS_HOST=<tên-redis>.<region>.redis.azure.net
REDIS_PORT=10000
REDIS_PASSWORD='...'
REDIS_SSL=true
```

Redis còn giữ cấu hình và lịch tưới, không chỉ là cache: giữ `NoEviction` và bật persistence nếu dùng lâu dài. Không dùng
chung với `AI=1`.

## 5. MongoDB cloud cho auth

Chủ repo chọn **database mới**, tạo lại tài khoản demo; không migrate hoặc seed dữ liệu local. Tạo tài nguyên MongoDB cloud,
database user có quyền đọc/ghi `auth_db`, cho phép IP đầu ra của VM trong Network Access hoặc cấu hình private networking.
Chép URI ứng dụng từ **Connect → Drivers** vào `.env` gốc. Ví dụ MongoDB Atlas:

```bash
MONGODB_URI='mongodb+srv://<db-user>:<encoded-password>@<cluster>/auth_db?retryWrites=true&w=majority'
```

URI phải có tên database `/auth_db` trước dấu `?`; username/password có ký tự đặc biệt phải URL-encode. Giữ TLS theo URI
nhà cung cấp (`mongodb+srv` bật TLS mặc định). `MONGO_USERNAME`, `MONGO_PASSWORD`, `MONGO_DB` chỉ cấu hình MongoDB local,
không thay thông tin trong URI cloud; giữ các biến local do `make bootstrap` sinh để Compose nội suy được file nền.

Chạy `make cloud-check CLOUD=mongo`: build image auth và thử đăng nhập/PING, không tạo collection/index/user. Sau khi đạt,
`make up CLOUD=mongo` chạy auth với URI cloud và tắt container `mongodb`; volume local giữ nguyên. Nếu dùng cả pipeline
cloud thì chạy các lệnh `CLOUD=1` bên dưới. `.env` của `services/auth` chỉ dùng khi chạy Node trực tiếp, không qua Docker.

**`CLOUD=1` hiện gồm cả MongoDB cloud**, nên cần điền `MONGODB_URI`. Muốn dùng bốn dịch vụ cloud và giữ MongoDB local thì
truyền `CLOUD=lake,kafka,cassandra,redis`. Tài khoản web/admin trên database mới cần tạo lại theo runbook server; giữ
`JWT_SECRET` dùng chung giữa auth/gateway. Không dùng `seed` để thay cho tạo tài khoản.

## 6. Chạy và kiểm tra

```bash
make cloud-check CLOUD=1                        # thử từng dịch vụ, chưa khởi động gì khác
make up CLOUD=1 PIPELINE=1 SERVER=1             # bỏ SERVER=1 nếu không có tên miền
make verify-bronze LAST=50000 CLOUD=1          # đối chiếu bronze trên R2 với Event Hubs theo offset
make batch-status CLOUD=1
```

Luôn truyền cùng giá trị `CLOUD` cho mọi lệnh make dùng Docker: `up`, `config`, `logs`, `build`, `batch`, `rerun-day`,
`batch-status`, `b3`, `verify-bronze`, `verify-archive`. Không có `CLOUD` (hoặc `CLOUD=0`) thì mọi client nối container local
dù `.env` đang chứa thông tin cloud: compose.yaml cố ý không đọc địa chỉ, tài khoản và khóa cloud từ `.env`, để chạy thử
local không ghi nhầm vào dữ liệu thật. Chỉ overlay `infra/compose/cloud-*.yaml` mới đưa chúng vào container.

| Dấu hiệu | Nguyên nhân thường gặp |
| --- | --- |
| `hdfs_init` báo `UnknownStoreException` | Sai tên bucket trong `LAKE_URI` |
| `hdfs_init` báo `AccessDenied`/403 | Sai khóa, hoặc token không có quyền trên bucket |
| `hdfs_init` báo `handshake_failure` | Sai `<ACCOUNT_ID>` trong endpoint |
| `kafka_init` báo thiếu topic | Chưa tạo đủ event hub, hoặc sai namespace |
| `kafka_init` báo `Authentication failed` | Thiếu nháy đơn quanh connection string hoặc `$ConnectionString` |
| `mqtt_bridge` báo lỗi message format | `KAFKA_COMPRESSION` khác `none` ở gói Standard |
| `redis_check` báo `CROSSSLOT` | Redis không phải `NoCluster`; phải tạo lại |
| Compose báo thiếu `MONGODB_URI` | `CLOUD=mongo`/`CLOUD=1` đã chọn nhưng chưa điền URI trong `.env` gốc |
| MongoDB báo `MongoServerSelectionError` | Kiểm URI, Network Access/IP của VM, DNS và kết nối TLS |

## 7. Quay lại local và dọn tài nguyên

- Quay lại local: bỏ các biến cloud và `COMPOSE_PROJECT_NAME` khỏi `.env`, chạy `make up PIPELINE=1`. Volume local còn nguyên;
  dữ liệu đã ghi trên cloud không tự chép về.
- Dừng tính tiền: `make down` **không** xóa dịch vụ cloud. Xóa cả resource group Azure (`az group delete -n greenhouse`, mất hết
  dữ liệu trong đó) và bucket R2 (phải xóa hết object trước), rồi thu hồi API token.
- MongoDB cloud nằm ở dịch vụ quản lý riêng (ví dụ Atlas) cần được dừng/xóa ở dịch vụ đó nếu không dùng nữa.
