# Hướng Dẫn Cài Đặt & Chạy Hệ Thống Web Quản Lý Nhà Kính

## Chạy stack nền bằng Docker

```bash
make bootstrap
make config
make up MODE=bigdata
```

Web: http://localhost:5173; gateway: http://localhost:8000; core: http://localhost:8001.
Chế độ Big Data chạy web/gateway/auth/core/MongoDB/Redis, không cần Firebase,
Adafruit hoặc AI. Pipeline MQTT/Kafka/Spark chưa được triển khai trong đợt này.
Nếu cổng đã được dùng, đổi `WEB_PUBLISH_PORT`, `GATEWAY_PUBLISH_PORT`,
`CORE_PUBLISH_PORT` trong `.env`; web Docker gọi API qua cùng origin.

```bash
make smoke                   # Stack test riêng, đăng nhập/API và Redis recovery
make logs
make down                    # Giữ toàn bộ volume
```

Lệnh tương đương khi thiếu Make và cấu hình legacy/AI được ghi ở
[runbook local](docs/runbooks/local-development.md).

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
