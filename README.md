# Hệ Thống Quản Lý Nhà Kính IoT & Big Data

Nền tảng giám sát và điều khiển nhà kính thông minh gồm giao diện web, các microservice API và pipeline Big Data xử lý luồng/theo lô.

## Kiến trúc & Bố cục repo

- **Pipeline IoT & Big Data:** `simulator` → Mosquitto (MQTT) → `mqtt_bridge` → Kafka → Spark (`spark_streaming`, `spark_bronze`, `spark_batch`) → Redis / Cassandra / HDFS.
- **Tầng ứng dụng:** Web (`apps/web`) → API Gateway (`services/api-gateway`) → Auth (`services/auth`, MongoDB) & Core Operations (`services/core-operations`, Redis/Kafka/Cassandra), tùy chọn AI Service (`services/ai`, PostgreSQL).

| Thư mục | Vai trò |
| --- | --- |
| [`apps/web`](apps/web) | Giao diện React 19 + Vite (dashboard `/bigdata`, điều khiển bơm, báo cáo) |
| [`services/api-gateway`](services/api-gateway) | Gateway Go: định tuyến `/api/v1/*`, xác thực JWT, phân quyền API ghi |
| [`services/auth`](services/auth) | Node.js + MongoDB: đăng ký, đăng nhập, refresh token, quản lý role |
| [`services/core-operations`](services/core-operations) | Python FastAPI: đọc telemetry/lịch sử, điều khiển bơm, lịch tưới |
| [`services/ai`](services/ai) | Python FastAPI + PostgreSQL: trợ lý, khuyến nghị, phân tích (bật qua `AI=1`) |
| [`bigdata`](bigdata) | Bộ sinh dữ liệu (`simulator`), bridge MQTT↔Kafka (`ingestion`), Spark streaming/batch (`spark`) |
| [`packages/contracts`](packages/contracts) | Nguồn chuẩn catalog cảm biến (`sensor_catalog.json`), JSON schema, CQL, Redis keys, OpenAPI |
| [`infra`](infra) | Cấu hình & Dockerfile cho Caddy, Mosquitto, Kafka, Cassandra, HDFS, Spark và compose overlay |
| [`docs`](docs) | Thiết kế, ADR, kịch bản demo, báo cáo và runbook vận hành |

## Chạy nhanh bằng Docker

Yêu cầu **Docker Engine** với **Compose >= 2.24.4** (BuildKit). Nếu không dùng `make`, xem lệnh `docker compose` thuần trong [runbook local](docs/runbooks/local-development.md).

```bash
make bootstrap                     # tạo các file .env còn thiếu từ *.example và tự sinh secret
make doctor                        # kiểm tra runtime, env, cổng và kết nối
make up MODE=bigdata PIPELINE=1    # dựng và chạy web/API + toàn bộ pipeline Big Data
```

### Tùy chọn chạy

| Lệnh | Mô tả |
| --- | --- |
| `make up MODE=bigdata` | Chỉ chạy web, gateway, auth, core, MongoDB, Redis (không pipeline, không AI) |
| `make up MODE=bigdata PIPELINE=1` | Chạy stack web/API + pipeline IoT đầy đủ (mặc định 3 nhà kính × 4 zone) |
| `make up MODE=bigdata PIPELINE=1 DEV_SMALL=1` | Như trên nhưng thu gọn simulator còn 1 nhà kính × 1 zone |
| `make up MODE=bigdata PIPELINE=1 AI=1` | Bật thêm AI Service, PostgreSQL và 3 trang AI trên web |
| `make up MODE=pipeline` | Chỉ chạy pipeline Big Data (không bật web/gateway/auth/core) |
| `make up MODE=bigdata PIPELINE=1 SERVER=1` | Triển khai server với Caddy HTTPS tự động cho `DOMAIN` |
| `make up MODE=bigdata PIPELINE=1 MONITORING=1` | Bật thêm Prometheus + Grafana (dashboard ở `localhost:3001/grafana/`) |

### Địa chỉ mặc định & Tài khoản quản trị

| Dịch vụ | Địa chỉ | Biến đổi cổng trong `.env` |
| --- | --- | --- |
| Web UI | `http://localhost:5173` | `WEB_PUBLISH_PORT` |
| API Gateway | `http://localhost:8000` | `GATEWAY_PUBLISH_PORT` |
| Core Operations | `http://localhost:8001` | `CORE_PUBLISH_PORT` |
| Spark Streaming / Bronze UI | `http://localhost:4040` / `4041` | `SPARK_UI_PUBLISH_PORT` / `SPARK_BRONZE_UI_PUBLISH_PORT` |
| HDFS NameNode UI | `http://localhost:9870` | `HDFS_UI_PUBLISH_PORT` |

Người dùng tự đăng ký có role `user` (chỉ xem). Để mở khóa điều khiển bơm trên `/bigdata` và các API ghi, tạo tài khoản admin sau khi stack đã lên:

```bash
docker compose --profile bigdata exec -e ADMIN_EMAIL=admin@example.com -e ADMIN_PASSWORD='<mật_khẩu_12+_ký_tự>' \
  user_auth_service npm run create-admin
```

```bash
make logs    # theo dõi log của stack đang chọn
make down    # dừng toàn bộ container (giữ nguyên volume dữ liệu)
```

> **Lưu ý:**
> - `compose.yaml` đặt cố định `name: da_cnpm_242`. Nếu chạy thêm bản clone khác trên cùng máy, export `COMPOSE_PROJECT_NAME=<tên_khác>` trước khi chạy `make up`/`make doctor`/`make down` để tránh dùng chung volume `mongodb_data` cũ.
> - Không dùng `docker compose down -v` nếu muốn giữ dữ liệu trong volume.

## Pipeline, Batch & Kiểm thử

Mọi job batch chạy tay phải đi qua `make` để dùng chung khóa với `spark_batch` scheduler (không gọi `spark-submit` trực tiếp và không sửa `state.json` ngoài `scheduler.py`).

| Tác vụ | Lệnh | Ghi chú |
| --- | --- | --- |
| Trạng thái batch | `make batch-status` | Xem khóa, trạng thái scheduler và lịch sử job |
| Đối chiếu dữ liệu | `make verify-bronze LAST=50000` · `make verify-archive` | Đối chiếu Kafka với bronze (`Q1`) và archive (`Q6`) |
| Chạy lại batch | `make rerun-day DATE=2026-12-05` · `make batch JOB=compact\|daily\|anomaly DATE=...` · `make batch JOB=retention` | Chạy DAG `B0 → B1 → B2` hoặc từng job lẻ |
| Backfill & B3 | `make backfill RUN_ID=bf-1d START=2026-11-16 DAYS=1 GREENHOUSES=1 ZONES=2` · `make backfill-b2 RUN_ID=...` · `make b3 RUN_ID=...` | Topic/path tách khỏi dữ liệu realtime; chạy `make b3` trên lake realtime cần ≥ 14 ngày dữ liệu |
| Replay dữ liệu thật | `make intel-lab-data` · `make replay-intel-lab` · `make replay-intel-lab-stop` | Phát bộ dữ liệu Intel Berkeley Lab qua MQTT |
| Kiểm thử | `make test-all` · `make test-contracts` · `make test-bigdata` · `make test-spark` · `make smoke` · `make fault-downlink` | `test-all` chạy mọi suite offline; `smoke` và `fault-downlink` dùng Compose project/volume cô lập |

**Dự báo độ ẩm đất sau 30 phút.** Mở trang chi tiết một khu mô phỏng và chọn **Xem dự báo** khi có đủ 35 phút lịch sử. Web dùng mô hình Spark MLlib GBT đóng gói sẵn và API số đo hiện có. Không cần bật AI Service. Xem [thử nghiệm tương tác](docs/reports/du-bao-do-am.html) và [cách huấn luyện lại](bigdata/spark/README.md#b3-trên-web).

*Giới hạn hiện tại.* `iot.sensor.deadletter` và `iot.irrigation.events` chưa có producer. Chưa có API dự báo riêng hay tác vụ ghi dự báo định kỳ vào Cassandra (xem [đề xuất](docs/agents/proposals/forecast-dlq-irrigation-events.md)).

## Chạy thủ công ngoài Docker (Dev)

Chạy `make bootstrap` (hoặc copy `*.env.example` → `.env` trong từng thư mục) trước khi khởi chạy từng service. Core chỉ hỗ trợ đường Big Data (bắt buộc có Redis; thêm Kafka/Cassandra khi dùng bơm và lịch sử; chế độ Adafruit IO/Firebase cũ đã bị xóa).

| Thành phần | Stack | Thư mục | Cổng mặc định | Lệnh chạy |
| --- | --- | --- | --- | --- |
| API Gateway | Go 1.23+ | `services/api-gateway` | `8000` | `go run ./cmd/server/main.go` |
| Auth Service | Node.js 22+ | `services/auth` | `3001` | `npm install && npm start` |
| Core Operations | Python 3.10+ | `services/core-operations` | `8000` *(đặt `API_PORT=8001` khi chạy cùng Gateway)* | `pip install -r requirements.txt && python main.py` |
| AI Service | Python 3.10+ | `services/ai` | `8080` | `pip install -r requirements.txt && python main.py` |
| Frontend Web | React + Vite | `apps/web` | `5173` | `npm install && npm run dev` |

## Tài liệu chi tiết

- **Phát triển local, biến môi trường, backup/restore & rollback:** [docs/runbooks/local-development.md](docs/runbooks/local-development.md)
- **Triển khai lên server cloud (HTTPS/Caddy & Infisical):** [docs/runbooks/server-deployment.md](docs/runbooks/server-deployment.md)
- **Dùng dịch vụ cloud cho lake, Kafka, Cassandra, Redis, MongoDB:** [docs/runbooks/cloud-deployment.md](docs/runbooks/cloud-deployment.md)
- **Giám sát hệ thống (Prometheus + Grafana):** [docs/runbooks/monitoring.md](docs/runbooks/monitoring.md)
- **Kịch bản demo & kiểm chứng checkout sạch:** [docs/reports/demo-script.md](docs/reports/demo-script.md)
- **Chi tiết pipeline Big Data:** [bigdata/spark/README.md](bigdata/spark/README.md) · [bigdata/ingestion/README.md](bigdata/ingestion/README.md) · [bigdata/simulator/README.md](bigdata/simulator/README.md)
- **Thiết kế tổng thể & Kế hoạch nâng cấp:** [docs/design/bigdata-design.md](docs/design/bigdata-design.md) · [docs/PROJECT_UPGRADE_PLAN.md](docs/PROJECT_UPGRADE_PLAN.md)
