# Triển khai lên server (một máy ảo cloud)

Toàn bộ stack (web, gateway, auth, core, MongoDB, Redis và pipeline MQTT → Kafka → Spark → HDFS/Cassandra) chạy
trên một máy Linux bằng Docker Compose. Overlay [infra/compose/server.yaml](../../infra/compose/server.yaml) thêm
Caddy làm cổng vào duy nhất: HTTPS tự động (Let's Encrypt) cho `DOMAIN`. Web, gateway, core, database, Kafka và MQTT
không mở cổng host nào; mọi request đi qua Caddy → nginx → gateway (xác thực và phân quyền).

Dữ liệu cảm biến đến từ simulator trong stack (3 nhà kính × 4 zone). Muốn thay HDFS, Kafka, Cassandra hoặc Redis bằng dịch
vụ cloud (`CLOUD=...`): xem [cloud-deployment.md](cloud-deployment.md), chưa chạy với tài khoản thật (A08, gate G5).

## Chuẩn bị

1. **Máy:** Linux x86_64, Docker Engine và Compose ≥ 2.24.4.
   - **RAM 16 GB.** Đo demo 3×4 30 phút: đỉnh `≈ 7,9 GiB` cho 16 container; tổng `mem_limit` là `11,5 GiB`
     (`spark_streaming` 4g, `spark_batch` 2g, `spark_bronze` 2g, `cassandra` 2g, `namenode`/`datanode` 768m), cộng
     Kafka/MongoDB/core/auth/web không đặt limit `≈ 1,5 GiB`. Không có `PIPELINE=1` thì stack nền dưới 1 GB.
   - **CPU 4–8 vCPU.** Bình thường dùng khoảng 1,3 core; mỗi lần batch B0/B1 chạy, CPU vọt tạm thời lên khoảng
     10 core. Ít core hơn thì batch chạy lâu hơn, không hỏng.
   - **Đĩa ≥ 100 GB, theo dõi định kỳ.** Image (không AI) khoảng 10 GB. Stack chính sau khoảng một tuần:
     HDFS `14,8 GB`, Kafka `6,1 GB`, MongoDB `0,34 GB`, Cassandra `0,3 GB`. Bronze giữ `BRONZE_RETENTION_DAYS=365`
     ngày nên HDFS tăng dần; giảm biến này trong `.env` nếu đĩa nhỏ.
   - Số đo: [docs/reports/resources.md](../reports/resources.md).
2. Bản ghi DNS `A`/`AAAA` của tên miền trỏ về IP server.
3. Firewall chỉ mở **80/tcp, 443/tcp, 443/udp**. Không mở 1883, 9094, 9042, 8000, 8001, 27017, 6379.

## Cài đặt

```bash
git clone <repo> && cd <repo>
make bootstrap            # tạo .env, sinh JWT_SECRET, MONGO_PASSWORD, POSTGRES_PASSWORD (không in ra màn hình)
grep -q '^DOMAIN=' .env && sed -i 's/^DOMAIN=.*/DOMAIN=greenhouse.example.com/' .env \
  || echo "DOMAIN=greenhouse.example.com" >> .env   # .env tạo từ example mới đã có dòng DOMAIN=
make up MODE=bigdata PIPELINE=1 SERVER=1
```

Lần đầu phải build image Spark và Hadoop nên mất khá lâu. `MONGO_PASSWORD` chỉ có hiệu lực khi volume
`mongodb_data` được tạo lần đầu: trên server mới dùng giá trị bootstrap sinh, **không mang `.env` hay volume local**
(mật khẩu mặc định cũ `password`) lên server.

## Lưu env trên Infisical

Infisical là nơi lưu chuẩn của 6 file `.env` (gốc, gateway, auth, core, ai, web). Mỗi file là một folder (`/`,
`/api-gateway`, `/auth`, `/core-operations`, `/ai`, `/web`) trong environment `prod`. Server chỉ đọc. Script:
[`scripts/infisical_env.py`](../../scripts/infisical_env.py), cần [Infisical CLI](https://infisical.com/docs/cli/overview).

Chuẩn bị một lần:

1. Trên Infisical: tạo project, lấy Project ID. Tạo machine identity `greenhouse-server`, bật Universal Auth, tạo client
   secret, thêm identity vào project với role **Viewer**.
2. Trên server, lưu thông tin đăng nhập ngoài repo (script từ chối file mà người khác đọc được):

   ```bash
   install -d -m 700 ~/.config/greenhouse
   install -m 600 /dev/null ~/.config/greenhouse/infisical.env
   cat >> ~/.config/greenhouse/infisical.env <<'EOF'
   INFISICAL_PROJECT_ID=...
   INFISICAL_UNIVERSAL_AUTH_CLIENT_ID=...
   INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET=...
   # INFISICAL_DOMAIN=https://eu.infisical.com   (EU Cloud hoặc self-host; bỏ trống nếu dùng US Cloud)
   EOF
   ```

Lần đầu, khi Infisical chưa có gì: chạy `make bootstrap` và sửa `.env` như mục Cài đặt, tạm nâng identity lên role
**Member**, đẩy lên, rồi hạ về **Viewer**:

```bash
make env-push INFISICAL_ENV=prod
```

Server mới, cài lại, hoặc sau khi sửa giá trị trên Infisical:

```bash
make env-pull INFISICAL_ENV=prod     # file local khác Infisical thì dừng và liệt kê tên khóa; đúng ý thì thêm FORCE=1
make up MODE=bigdata PIPELINE=1 SERVER=1
```

`make env-check INFISICAL_ENV=prod` so tên khóa giữa file local, Infisical và `.env.example`, không in giá trị. Lưu ý:

- Infisical không nhận giá trị rỗng, nên khóa rỗng (như `CASSANDRA_USERNAME=`) không được đẩy lên. Khi pull, khóa đó
  lấy giá trị trong `.env.example`, thường cũng rỗng.
- `pull` dựng file từ `.env.example` nên giữ thứ tự và chú thích; khóa không có trong example được ghi ở cuối file.
- Đổi `MONGO_PASSWORD`/`POSTGRES_PASSWORD` trên Infisical không đổi mật khẩu trong database đã khởi tạo; hai bên phải
  khớp với volume đang chạy.
- Client secret của identity là secret duy nhất nằm trên server ngoài các file `.env`. Nghi lộ thì thu hồi và tạo lại
  trên Infisical.

Tạo tài khoản admin (người dùng tự đăng ký chỉ có quyền xem):

```bash
docker compose -f compose.yaml -f infra/compose/server.yaml --profile bigdata exec \
  -e ADMIN_EMAIL=you@example.com -e ADMIN_PASSWORD='mật-khẩu-dài-ít-nhất-12-ký-tự' \
  user_auth_service npm run create-admin
```

Script không xóa dữ liệu. Nếu email đã tồn tại, script chỉ nâng role lên `admin`, và chỉ đổi
mật khẩu khi có thêm `-e ADMIN_RESET_PASSWORD=true`. **Không chạy `npm run seed` trên server:**
`seed.js` xóa toàn bộ user và tạo tài khoản mật khẩu cố định (script đã bị chặn khi `NODE_ENV=production`).

## Kiểm tra sau khi lên

```bash
C="docker compose -f compose.yaml -f infra/compose/server.yaml --profile bigdata --profile pipeline"
$C ps                                # mọi service healthy; *_init đã thoát với mã 0
curl -I http://$DOMAIN/              # 308 chuyển sang https
curl -s https://$DOMAIN/health       # ok
curl -s -o /dev/null -w '%{http_code}\n' -X PUT https://$DOMAIN/api/v1/core-operations/system/config \
  -H 'Content-Type: application/json' -d '{"path":"x","value":1}'   # 401
# Pipeline (API /api/bigdata/* cần token khi đi qua gateway, nên gọi thẳng trong container core):
$C exec -T data_processor python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000/api/bigdata/pipeline/metrics').read()[:300])"
```

Sau vài phút, `pipeline/metrics` phải có `status` là `ok` và `spark_lag_events` gần 0. Dashboard hiện đủ 12 zone.

**Batch trên lake mới:** B0/B1 chạy mỗi ngày cho ngày hôm trước. B3 (dự báo độ ẩm đất) cần ít nhất 14 ngày silver;
trước đó `make batch-status` ghi `insufficient_data`, đây là trạng thái bình thường, không phải lỗi.

## Phân quyền và bảo mật đang áp dụng

| Cơ chế | Ở đâu |
| --- | --- |
| Path công khai chỉ mở cho GET/HEAD; ghi luôn cần token | `services/api-gateway/internal/auth/middleware.go` |
| Ghi vào core (bơm, lịch, cấu hình) chỉ cho role trong `CORE_WRITE_ROLES` (mặc định `admin,manager`) | gateway, `RequireRoleForWrites` |
| JWT secret bắt buộc, ≥ 32 ký tự, không phải chuỗi mẫu; gateway/auth từ chối khởi động nếu sai | compose `${JWT_SECRET:?}`, `ValidateJWTSecret`, `validateJwtSecret` |
| Rate limit theo IP client thật: 100 request/15 phút; đăng nhập sai 10 lần/15 phút; đăng ký 10 lần/giờ | auth `rate-limit.middleware.js`; IP lấy qua Caddy → nginx (realip) → gateway |
| HTTPS, HSTS, `X-Frame-Options`, `nosniff` | `infra/caddy/Caddyfile` |
| Database, Kafka, Cassandra, HDFS, MQTT chỉ trong mạng Docker | `compose.yaml` (`ports` chỉ bind `127.0.0.1`, overlay server bỏ cả các cổng đó với web/gateway/core) |

MQTT (Mosquitto) đang cho phép kết nối ẩn danh và không có TLS. An toàn khi chỉ simulator trong mạng Docker dùng;
**không mở cổng 1883** cho thiết bị thật qua internet trước khi có TLS và đăng nhập (A08-04).

## Vận hành

- Cập nhật: `git pull && make up MODE=bigdata PIPELINE=1 SERVER=1` (chỉ tạo lại container có image/cấu hình đổi).
- Dừng: `make down` (dọn cả Caddy). Không dùng `docker compose down -v`.
- Log Docker mỗi container giới hạn 3 file × 10 MB (`x-logging` trong `compose.yaml`); core còn file log riêng
  trong volume `data_processor_logs` (5 × 10 MB). Xem log: `make logs MODE=bigdata PIPELINE=1 SERVER=1`.
- Theo dõi đĩa: `docker system df -v`.
- Chứng chỉ nằm trong volume `caddy_data`; giữ lại để không bị Let's Encrypt giới hạn khi tạo lại container.
- Backup MongoDB/Redis bằng tay: xem [local-development.md](local-development.md#dữ-liệu-và-rollback).
- **Chưa có:** backup định kỳ (MongoDB, Redis, Cassandra, HDFS), giám sát/cảnh báo ngoài `/health`, triển khai tự
  động (CD).
