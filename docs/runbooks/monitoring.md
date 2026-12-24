# Giám sát hệ thống (Prometheus + Grafana)

`make up ... MONITORING=1` bật profile `monitoring` trong [compose.yaml](../../compose.yaml), gồm 4 container:

| Service | Việc | `mem_limit` |
| --- | --- | --- |
| `prometheus` | Cứ 15 giây lấy số liệu một lần; giữ 15 ngày hoặc tối đa 2 GB (volume `prometheus_data`) | 512m |
| `grafana` | Dashboard, có màn đăng nhập riêng (volume `grafana_data`) | 384m |
| `cadvisor` | CPU, RAM, mạng của từng container | 256m |
| `node_exporter` | CPU, RAM, đĩa, load của máy chủ | 128m |

Không service nào khác phải đổi: api_gateway và mqtt_bridge vốn đã có `/metrics`. Không bật `MONITORING=1` thì stack
chạy y như cũ và không cần biến nào mới.

## Bật ở local

```bash
make bootstrap                      # sinh GRAFANA_ADMIN_PASSWORD nếu .env chưa có (không in ra màn hình)
make up PIPELINE=1 MONITORING=1
grep '^GRAFANA_ADMIN_PASSWORD=' .env
```

- Grafana: <http://localhost:3001/grafana/>, đăng nhập `admin` với mật khẩu ở trên. Dashboard nằm trong thư mục
  **Giám sát hệ thống**.
- Prometheus: <http://localhost:9090/targets> để xem target nào đang lên hay xuống.
- Cổng đổi bằng `GRAFANA_PUBLISH_PORT`, `PROMETHEUS_PUBLISH_PORT` trong `.env`; cả hai chỉ bind `127.0.0.1`.

## Bật trên server

Grafana nằm ở `https://<DOMAIN>/grafana/`, đi qua Caddy như web nên **không cần mở thêm cổng nào**. Prometheus, cAdvisor
và node_exporter không ra internet. Làm đúng thứ tự:

1. **Thêm `GRAFANA_ADMIN_PASSWORD` vào Infisical** (environment `prod`, folder `/`), ví dụ giá trị từ
   `openssl rand -hex 24`. Thiếu biến này thì Grafana từ chối khởi động, `make up` lỗi và lượt deploy không được ghi
   nhận.
2. **Thêm `MONITORING=1` vào tham số make trên VM.** Tham số nằm trong forced command trên VM, GitHub không đổi được,
   nên chạy lại script cài trên máy dev
   ([server-deployment.md](server-deployment.md#tự-cập-nhật-từ-github)):

   ```bash
   deploy/setup-github-deploy.sh -i ~/.ssh/<khóa-VM>.pem azureuser@<IP> CLOUD=1 PIPELINE=1 SERVER=1 MONITORING=1
   ```

3. **Deploy:** push lên `master`, hoặc `gh workflow run deploy.yml` nếu code đã có trên `master`.

Kiểm tra: `curl -sI https://$DOMAIN/grafana/login` trả `200`. Chưa bật giám sát thì đường `/grafana/` trả `502`.

## Dashboard

File JSON nằm trong [infra/grafana/dashboards](../../infra/grafana/dashboards), Grafana tự nạp khi khởi động.

| Dashboard | Xem gì |
| --- | --- |
| Hạ tầng: máy chủ và container | Target nào đang lên, CPU/RAM/đĩa máy chủ, CPU/RAM/mạng từng service, RAM so với `mem_limit` (chạm 100% là bị OOM kill) |
| API Gateway | Request/giây theo service và trạng thái, tỉ lệ lỗi 5xx, độ trễ p50/p95/p99, đường dẫn chậm nhất và nhiều request nhất |
| Luồng MQTT → Kafka (bridge) | Tin/giây nhận MQTT, Kafka xác nhận, PUBACK; tin đang chờ, độ trễ, lỗi parse/giao, kết nối lại MQTT |

Sửa dashboard trên giao diện **không lưu được** (dashboard nạp từ file). Sửa xong thì **Export → Export as JSON**,
chép đè file trong repo rồi commit. `tests/unit/test_monitoring.py` kiểm mọi metric mà dashboard truy vấn có thật
trong code của gateway và bridge.

## Số liệu lấy từ đâu

Cấu hình: [infra/prometheus/prometheus.yml](../../infra/prometheus/prometheus.yml).

| Job | Target | Ghi chú |
| --- | --- | --- |
| `api_gateway` | `api_gateway:8000/metrics` | `api_gateway_requests_total`, `..._request_duration_seconds`, `..._requests_in_flight`. Nhãn `status` là chữ (`OK`, `Not Found`), không phải mã số. Dashboard bỏ `/metrics` và `/health` (Prometheus và healthcheck gọi) |
| `mqtt_bridge` | `mqtt_bridge:9108/metrics` | Chỉ có khi `PIPELINE=1`, nếu không target này báo xuống. Ý nghĩa từng số: [bigdata/ingestion/README.md](../../bigdata/ingestion/README.md#metrics-và-health) |
| `cadvisor` | `cadvisor:8080/metrics` | Chỉ giữ hai nhãn `com.docker.compose.service` và `com.docker.compose.project` |
| `node` | `node_exporter:9100/metrics` | |

## Mật khẩu Grafana

`GRAFANA_ADMIN_PASSWORD` chỉ có hiệu lực khi volume `grafana_data` được tạo lần đầu. Đổi về sau thì đổi cả trong
Grafana, rồi sửa `.env` (server: sửa trên Infisical) cho khớp:

```bash
docker compose -f compose.yaml --profile monitoring exec grafana grafana cli admin reset-admin-password '<mật-khẩu-mới>'
```

Đăng nhập sai nhiều lần thì Grafana tạm khóa tài khoản (chống dò mật khẩu, mặc định của Grafana). Tự đăng ký và truy
cập ẩn danh đều tắt.

## Chưa có

- **Cảnh báo.** Mới có dashboard, chưa có rule báo khi đĩa gần đầy hay target xuống. Thêm được bằng Grafana Alerting
  (gửi qua Telegram).
- **Spark, Kafka, Cassandra, Redis, MongoDB** chưa có exporter. Spark xem qua `/api/bigdata/pipeline/metrics` hoặc
  Spark UI; khi chạy `CLOUD=1`, Event Hubs, Cosmos DB, Azure Managed Redis có số liệu riêng trên Azure Monitor.
- **Mạng của máy chủ:** node_exporter chạy trong mạng container nên không có số này; xem mạng theo từng container.

cAdvisor đọc Docker socket và cgroup của máy chủ (chỉ đọc), node_exporter đọc `/proc`, `/sys` và `/` của máy chủ (chỉ
đọc). Cả hai không mở cổng ra host.
