# Triển khai lên server

Overlay [infra/compose/server.yaml](../../infra/compose/server.yaml) thêm Caddy làm cổng vào
duy nhất: HTTPS tự động (Let's Encrypt) cho `DOMAIN`. Web, gateway và core không mở cổng
host nào, nên mọi request đều qua Caddy → nginx → gateway (xác thực và phân quyền).

> Pipeline Big Data (bridge, Spark, Cassandra, HDFS) chưa hoàn thành. Khi chạy ở chế độ này,
> dashboard chưa có số liệu cảm biến. Xem [docs/agents/task-board.md](../agents/task-board.md).

## Chuẩn bị

1. Server Linux có Docker Engine và Compose ≥ 2.24.4. Stack nền dùng khoảng 0,5 GB RAM,
   pipeline hiện tại thêm khoảng 1 GB.
2. Bản ghi DNS `A`/`AAAA` của tên miền trỏ về IP server.
3. Firewall mở **80/tcp, 443/tcp, 443/udp**. Không mở 1883, 9094, 8000, 8001, 27017, 6379.

## Cài đặt

```bash
git clone <repo> && cd <repo>
make bootstrap            # tạo .env, sinh JWT_SECRET và MONGO_PASSWORD (không in ra màn hình)
echo "DOMAIN=greenhouse.example.com" >> .env
make up MODE=bigdata SERVER=1
```

`MONGO_PASSWORD` chỉ có hiệu lực khi volume `mongodb_data` được tạo lần đầu. Trên server mới,
dùng giá trị do bootstrap sinh. Đừng mang volume local (mật khẩu cũ `password`) lên server.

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
curl -I http://$DOMAIN/              # 308 chuyển sang https
curl -s https://$DOMAIN/health       # ok
curl -s -o /dev/null -w '%{http_code}\n' -X PUT https://$DOMAIN/api/v1/core-operations/system/config \
  -H 'Content-Type: application/json' -d '{"path":"x","value":1}'   # 401
```

## Phân quyền và bảo mật đang áp dụng

| Cơ chế | Ở đâu |
| --- | --- |
| Path công khai chỉ mở cho GET/HEAD; ghi luôn cần token | `services/api-gateway/internal/auth/middleware.go` |
| Ghi vào core (bơm, lịch, cấu hình) chỉ cho role trong `CORE_WRITE_ROLES` (mặc định `admin,manager`) | gateway, `RequireRoleForWrites` |
| JWT secret bắt buộc, ≥ 32 ký tự, không phải chuỗi mẫu; gateway/auth từ chối khởi động nếu sai | compose `${JWT_SECRET:?}`, `ValidateJWTSecret`, `validateJwtSecret` |
| Rate limit theo IP client thật: 100 request/15 phút; đăng nhập sai 10 lần/15 phút; đăng ký 10 lần/giờ | auth `rate-limit.middleware.js`; IP lấy qua Caddy → nginx (realip) → gateway |
| HTTPS, HSTS, `X-Frame-Options`, `nosniff` | `infra/caddy/Caddyfile` |

## Vận hành

- Dừng: `make down` (dọn cả Caddy). Không dùng `docker compose down -v`.
- Chứng chỉ nằm trong volume `caddy_data`; giữ lại để không bị Let's Encrypt giới hạn khi tạo lại container.
- Backup MongoDB/Redis: xem [local-development.md](local-development.md#dữ-liệu-và-rollback).
- Còn nên làm (chưa có): giới hạn kích thước log Docker, hạ log gateway khỏi mức DEBUG, backup định kỳ.
