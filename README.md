# Hướng Dẫn Cài Đặt & Chạy Hệ Thống Web Quản Lý Nhà Kính

## Chạy bằng Docker

Yêu cầu Docker Engine với Compose >= 2.24.4 và BuildKit. Từ root repo:

```bash
make bootstrap               # chỉ tạo env còn thiếu, không in secret
make doctor                  # runtime, env, cổng, disk và kết nối đang có
make up MODE=bigdata PIPELINE=1
```

Web: http://localhost:5173; gateway: http://localhost:8000; core: http://localhost:8001.
`MODE=bigdata` chạy web/gateway/auth/core/MongoDB/Redis, không cần Firebase, Adafruit hoặc AI.
`PIPELINE=1` bật simulator → MQTT → Kafka → Spark → HDFS/Cassandra/Redis và batch scheduler.
Nếu chỉ phát triển pipeline, dùng `make up MODE=pipeline`; nếu chỉ cần stack web/API, bỏ `PIPELINE=1`.
Nếu cổng đã được dùng, đổi `WEB_PUBLISH_PORT`, `GATEWAY_PUBLISH_PORT`, `CORE_PUBLISH_PORT`
trong `.env`; web Docker gọi API qua cùng origin. Vì `compose.yaml` đặt cố định `name: da_cnpm_242`,
nếu chạy thêm bản checkout khác trên cùng máy (cần bộ volume riêng), đặt `COMPOSE_PROJECT_NAME=<tên_khác>`
trước khi chạy `make up`/`make doctor`/`make down` để không dùng chung volume `mongodb_data` với mật khẩu cũ.
Để mở khóa nút điều khiển bơm trên `/bigdata` hoặc API ghi qua gateway, tạo tài khoản admin sau khi `up`
bằng `docker compose --profile bigdata exec -e ADMIN_EMAIL=… -e ADMIN_PASSWORD=… user_auth_service npm run create-admin` (xem [runbook local](docs/runbooks/local-development.md)).

```bash
make smoke                   # project/volume test riêng: đăng nhập/API và Redis recovery
make logs
make down                    # dừng container, giữ toàn bộ volume
```

### Pipeline, batch và backfill

Trang `/bigdata` đọc dữ liệu thật qua API. Pipeline gồm Q1 bronze trên HDFS, Q2 raw trên
Cassandra, Q3 aggregate một phút, Q4 alerts, Q5 latest trên Redis và Q6 archive ground truth/lịch
sử tưới. `iot.sensor.deadletter` và `iot.irrigation.events` chưa có producer; forecast serving/API
cũng chưa triển khai, nên hệ thống không trả dự báo giả. Đề xuất contract đang chờ A00 tại
[forecast-dlq-irrigation-events](docs/agents/proposals/forecast-dlq-irrigation-events.md).

```bash
make batch-status
make verify-bronze LAST=50000
make verify-archive
make rerun-day DATE=2026-12-05
make batch JOB=daily DATE=2026-12-05
make batch JOB=compact DATE=2026-12-05
make batch JOB=anomaly DATE=2026-12-05

# Backfill nhỏ trước; topic và lake path tách khỏi realtime:
make backfill RUN_ID=bf-1d-small START=2026-11-16 DAYS=1 GREENHOUSES=1 ZONES=2
make backfill-b2 RUN_ID=bf-1d-small
make b3 RUN_ID=bf-1d-small

# B3 trên lake realtime cần ít nhất 14 ngày có dữ liệu:
make b3 TO=yesterday WINDOW=14
```

B0 → B1 → B2 chạy theo DAG; B3 học và đánh giá model 30 phút nhưng chưa phục vụ forecast.
Mọi job batch chạy tay phải đi qua các lệnh `make` trên để dùng chung khóa với scheduler. Không
gọi `spark-submit` trực tiếp và không sửa `state.json` ngoài `scheduler.py run -- ...`. Chỉ chạy
một JVM batch (giới hạn 2 GB); không chạy benchmark cùng batch/backfill/B3.

Mỗi chu kỳ B1 (15 phút), B0 tìm dữ liệu trễ: ngày đã qua có bản ghi trễ thì B1 tính lại; ngày B2 đã
xong mà một ngày UTC **đã khép** chạm tới nó bị ghi lại thì B2 chạy lại ngày đó một lần (thường một
lần mỗi sáng sau 07:00, khi ngày UTC chạm hôm qua khép lại). Lỗi job nằm trong log, `make batch-status`
và `history.jsonl`; đặt `BATCH_ALERT_WEBHOOK_URL` nếu muốn webhook cảnh báo. Retention chạy sau
`RETENTION_RUN_AFTER` (mặc định 03:00): bronze mặc định 365 ngày, silver `0` nghĩa là giữ vĩnh viễn
theo contract; giá trị khác 0 phải ≥ 30 ngày. Chạy tay qua `make batch JOB=retention`; chỉnh
`BRONZE_RETENTION_DAYS`/`SILVER_RETENTION_DAYS` có chủ đích vì thao tác xóa partition thật.

### Backup Redis document store và crash test

Cấu hình/lịch/lịch sử của core nằm trong cây `core:document_store:v1`. Backup dưới đây không
`FLUSHDB` và không đụng các key cache/command khác:

```bash
mkdir -p artifacts/backups
docker compose --profile bigdata exec data_processor \
  python -m src.infrastructure.database.redis_document_store_backup backup /tmp/core-document.json
docker compose cp data_processor:/tmp/core-document.json artifacts/backups/core-document.json

# Restore mặc định từ chối nếu cây document hiện đang có dữ liệu:
docker compose cp artifacts/backups/core-document.json data_processor:/tmp/core-document.json
docker compose --profile bigdata exec data_processor \
  python -m src.infrastructure.database.redis_document_store_backup restore /tmp/core-document.json
```

File backup chứa dữ liệu vận hành, có checksum và quyền 0600 khi tạo trực tiếp trên host; giữ ngoài
Git. Chỉ dùng `--force` khi chủ đích thay toàn bộ cây document. Backup RDB/MongoDB và rollback xem
[runbook local](docs/runbooks/local-development.md).

Crash test downlink tạo Compose project và volume riêng, kill ngay sau MQTT PUBACK nhưng trước
Kafka commit, rồi kiểm tra cùng command ID được gửi lại và thiết bị trả nguyên kết quả:

```bash
python3 scripts/fault_downlink.py    # build image hiện tại; thêm --no-build nếu image đúng source
# Evidence: artifacts/fault/<run-id>/report.json; không xóa volume.
```

Lệnh tương đương khi thiếu Make, cấu hình legacy/AI và danh sách địa chỉ service được ghi ở
[runbook local](docs/runbooks/local-development.md). Chi tiết transform và cấu hình Spark nằm ở
[bigdata/spark/README.md](bigdata/spark/README.md).

## Giới thiệu

Hệ thống Web Quản Lý Nhà Kính là một nền tảng nông nghiệp thông minh được phát triển theo kiến trúc microservices. Mục tiêu của hệ thống là hỗ trợ người nông dân và tổ chức nông nghiệp trong việc giám sát và điều khiển điều kiện môi trường trồng trọt như nhiệt độ, độ ẩm, ánh sáng và độ ẩm đất. 

Các thành phần chính của hệ thống bao gồm API Gateway, dịch vụ xác thực người dùng, dịch vụ xử lý dữ liệu cảm biến, dịch vụ trí tuệ nhân tạo hỗ trợ phân tích môi trường và tư vấn chăm sóc cây trồng, và giao diện người dùng được phát triển bằng React. 

Mỗi thành phần được triển khai bằng một ngôn ngữ lập trình phù hợp (Go, Node.js, Python, JavaScript) và giao tiếp với nhau qua API chuẩn REST hoặc hàng đợi thông điệp. Hệ thống có khả năng mở rộng cao, dễ bảo trì và có thể triển khai trên nền tảng đám mây hoặc máy chủ cục bộ.

---

## Yêu cầu hệ thống

- Git
- Python 3.10+
- Node.js v18+
- Go 1.21+
- MongoDB
- Redis
- Firebase Realtime Database và Adafruit chỉ cần cho chế độ legacy

## Kiến trúc hệ thống Web

Hệ thống được chia làm 5 thành phần chính:

1. **API Gateway** - Viết bằng Go
2. **User & Authentication Service** - Viết bằng Node.js
3. **Core Operations Service** - Viết bằng Python
4. **Greenhouse AI Service** - Viết bằng Python
5. **Frontend Web (UI)** - Viết bằng React + Vite

---

## 1. Cài đặt & chạy API Gateway (Go)

### Cấu trúc thư mục:
```
services/api-gateway/
├── cmd/
│   └── server/
│       └── main.go
├── go.mod
└── ...
```

### Cài đặt:
```bash
cd services/api-gateway
# (Tuỳ chọn) cập nhật module
go mod tidy
```

### Chạy server:
```bash
go run ./cmd/server/main.go
```

---

## 2. Cài đặt & chạy User & Authentication Service (Node.js)

### Cấu trúc thư mục:
```
services/auth/
├── src/
├── package.json
└── ...
```

### Cài đặt:
```bash
cd services/auth
npm install
```

### Chạy server:
```bash
npm run start
```

---

## 3. Cài đặt & chạy Core Operations Service (Python)

### Cấu trúc thư mục:
```
services/core-operations/
├── main.py
├── requirements.txt
└── ...
```

### Cài đặt môi trường ảo và thư viện:
```bash
cd services/core-operations
python -m venv venv
source venv/bin/activate  # Linux/macOS
venv\Scripts\activate     # Windows
pip install -r requirements.txt
```

### Chạy server:
```bash
python main.py
```

---

## 4. Cài đặt & chạy Greenhouse AI Service (Python)

### Cấu trúc thư mục:
```
services/ai/
├── main.py
├── requirements.txt
└── ...
```

### Cài đặt môi trường ảo và thư viện:
```bash
cd services/ai
python -m venv venv
source venv/bin/activate  # Linux/macOS
venv\Scripts\activate     # Windows
pip install -r requirements.txt
```

### Chạy server:
```bash
python main.py
```

---

## 5. Cài đặt & chạy Frontend Web (React + Vite)

### Cấu trúc thư mục:
```
apps/web/
├── index.html
├── package.json
├── vite.config.js
└── src/
    └── main.jsx
```

### Cài đặt:
```bash
cd apps/web
npm install
```

### Chạy frontend:
```bash
npm run dev
```

> Truy cập địa chỉ hiển thị (mặc định http://localhost:5173/) để kiểm tra giao diện web.

---

## Tổng kết

| Service                  | Ngôn ngữ     | Câu lệnh chạy                         |
|-------------------------|--------------|--------------------------------------|
| API Gateway             | Go           | `go run ./cmd/server/main.go`        |
| Auth Service            | Node.js      | `npm run start`                      |
| Core Operations Service | Python       | `python main.py`                     |
| AI Service              | Python       | `python main.py`                     |
| Frontend UI             | React + Vite | `npm run dev`                        |

> Khi chạy từng service ngoài Docker, dùng file `.env.example` tương ứng.
> Firebase/Adafruit chỉ cần với `DATA_SOURCE=adafruit`; Big Data dùng Redis.
