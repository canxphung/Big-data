# Kế hoạch nâng cấp Greenhouse IoT & Big Data — phân việc cho các agent

Ngày lập: **07/11/2026**. Trạng thái: **kế hoạch để triển khai, chưa thực hiện các thay đổi kiến trúc bên dưới**.

## 1. Mục tiêu và cách sử dụng

Nâng cấp đồ án hiện tại thành một hệ thống nhà kính có pipeline dữ liệu luồng, chạy demo được trên máy cá nhân, có dữ liệu lịch sử và kết quả phân tích đo được. Đồng thời chỉnh lại cấu trúc repo, cấu hình và các lỗi nền tảng để những agent sau có thể làm việc độc lập mà vẫn ghép được sản phẩm.

Hướng triển khai: **cải tạo từng phần trên mã đang có**. Giữ React, Go gateway, Node.js auth và Python core; bổ sung MQTT → Kafka → Spark → HDFS/Cassandra/Redis. Chỉ sửa AI Service ở mức cần để khởi động, cấu hình và tương thích; phần ML mới thuộc pipeline Big Data.

Tài liệu này dùng để giao việc, không phải báo cáo tính năng đã hoàn thành. Coordinator đọc toàn bộ; từng agent đọc phần hợp đồng chung, task card của mình, đầu ra của các dependency và tiêu chí nghiệm thu liên quan. Mọi task bắt đầu ở trạng thái `TODO`.

### 1.1. Căn cứ đã đọc

- [Thiết kế Big Data gốc](design/bigdata-design.md), gồm 15 mục và các giai đoạn P1–P8.
- [README hiện tại](../README.md), [hướng dẫn Docker](runbooks/local-development.md), [Compose](../compose.yaml).
- Mã nguồn gateway/auth, lifecycle và factory của core, models/collectors/scheduling, API, service dữ liệu và routes của frontend, entrypoint/dependencies/tests của AI.

Đã kiểm tra cú pháp bằng `ast.parse` cho **118 file Python**, không thấy lỗi cú pháp. Đã kiểm tra phương thức trùng và ignore rule của Git. **Chưa cài dependencies, chưa chạy build/test ứng dụng, chưa khởi động Docker và chưa đo hiệu năng**; các nhận xét runtime dưới đây là nguy cơ từ việc đọc mã, không thay cho kết quả chạy thật. Workspace chưa có `node_modules` cho web/auth; chưa có `bigdata/` và `.github/`. Git mới khởi tạo chưa có commit, nên chưa có baseline để các agent tách nhánh.

### 1.2. Kết quả phải có

1. Người khác chạy được bản local từ checkout sạch và file cấu hình mẫu, không cần tài khoản Adafruit/Firebase cho chế độ Big Data.
2. Ba nhà kính, mỗi nhà kính bốn zone; 10 loại cảm biến, dữ liệu có tương quan và có lỗi được chèn có chủ đích.
3. Dashboard đọc dữ liệu từ pipeline, phân biệt rõ dữ liệu thiếu, cũ, giả lập và replay; điều khiển bơm có phản hồi thực thi.
4. Bronze giữ dữ liệu nhận vào; Cassandra phục vụ truy vấn hữu hạn; Redis phục vụ latest; batch tính lại lịch sử, ML được so với baseline.
5. Có kiểm thử chức năng, chịu lỗi, số liệu hiệu năng, hướng dẫn demo và phân công đủ rõ để giao trực tiếp cho agent.
6. Profile hybrid/cloud có hợp đồng cấu hình và kiểm tra kết nối. Chỉ ghi nhận cloud đã đạt khi chạy thật trên hạ tầng cụ thể.

## 2. Những vấn đề cần xử lý trước khi mở rộng

Đường dẫn trong bảng là đường dẫn **hiện tại**, trước khi đổi cấu trúc.

| ID | Phát hiện từ repo | Hệ quả | Chủ trì / ưu tiên |
| --- | --- | --- | --- |
| F01 | `.gitignore` có BOM UTF-16, nhiều byte NUL và cả đoạn PowerShell; `git check-ignore` không nhận `.env` ở root | Có thể đưa cấu hình riêng và cache vào commit đầu | A00 / P0 |
| F02 | `api_gateway/internal/auth/middleware.go:58,119` có public path `/`, sau đó dùng `strings.HasPrefix` với mọi public path | Mọi đường dẫn bắt đầu bằng `/` có thể bỏ qua kiểm tra JWT của middleware này | A04 / P0 |
| F03 | Auth tạo JWT với `sub`, `type`; gateway lấy `user_id`, không kiểm tra `type=access`; tên biến secret cũng khác | Khi sửa F02 có thể lộ lỗi nhận dạng user; cần chặn refresh token dùng như access token | A04 / P0 |
| F04 | YAML gateway dùng cổng 3000 và backend localhost 8001/8002/8003; Compose map gateway 8000, auth 3000, core 8001; frontend gọi gateway 3000 | Chạy bằng các cách khác nhau có thể gọi nhầm dịch vụ; localhost trong container không trỏ sang container khác | A01 + A04 / P0 |
| F05 | `config.yaml` ở `internal/config/`, trong khi loader tìm `.`, `./config`, `/etc/api-gateway` | Có thể không nạp file cấu hình tưởng đang dùng | A04 / P0 |
| F06 | Startup, health check, factory, collector và scheduler gọi trực tiếp Adafruit/Firebase | Thêm adapter đơn lẻ chưa đủ để chạy Big Data không credentials | A04 / P0 |
| F07 | `BaseCollector._cache_reading` được định nghĩa hai lần, lần sau không nhận `ttl`; phía trước gọi `ttl=600` | Phương thức bị ghi đè; nhánh gọi này có nguy cơ `TypeError` | A04 / P0 |
| F08 | `TemperatureReading`, `HumidityReading`, `SoilMoistureReading` xét WARNING cao trước CRITICAL cao | Nhiệt độ 45°C và độ ẩm >90% có thể chỉ thành WARNING | A04 / P0 |
| F09 | `DataManager` và `OptimizedDataManager` cùng tồn tại; nhiều lớp cache 120–600 giây | Cache cũ có thể phá mục tiêu độ trễ dù Spark xử lý nhanh | A04 / P1 |
| F10 | `Frontend/src/utils/sensorService.js` sinh lịch sử bằng `Math.random`; Home/Devices cũng có điểm số ngẫu nhiên | Biểu đồ/điểm số chưa chứng minh được dữ liệu thực của pipeline | A05 / P1 |
| F11 | Có cả `src/services/sensorService.js` và `src/utils/sensorService.js`; file trong `services/` import `./api` không có file tương ứng | Cần xác định caller thật trước khi hợp nhất/xóa, tránh mang mã lỗi sang cấu trúc mới | A05 / P1 |
| F12 | Frontend dùng `moisture`/`soil`, backend dùng `humidity`/`soil_moisture`, ngưỡng không đồng nhất | Sai mapping, trạng thái và màu hiển thị | A00 + A04 + A05 / P1 |
| F13 | Auth có module `require('redis')` nhưng manifest chưa khai báo trực tiếp; code client dùng callback/promisify kiểu cũ | Phải kiểm tra đường import có được dùng và chọn API client tương ứng trước khi bật | A04 / P1 |
| F14 | Auth log access/refresh token; gateway log nhiều header; Compose mount toàn bộ source vào `/app` kể cả gateway binary build tại đó | Cần bỏ log token và tách mount dev/runtime; mount có thể che binary | A04 + A01 / P1 |
| F15 | AI requirements có dependency lặp/không khóa version, các version NumPy/pandas cần được resolver kiểm chứng; config đọc `int(os.getenv('API_PORT'))` | Chưa bảo đảm cài mới và khởi động được khi thiếu env | A01 / P1 |
| F16 | Nhiều file `data_processor/test/` là script gọi dịch vụ ngoài, có thể trả `False` thay vì assertion | Không thể dùng số test pass làm bằng chứng nghiệp vụ đã đúng | A07 / P1 |

P0 là việc chặn tích hợp; P1 là việc phải xử lý trong bản local hoàn chỉnh. Đây là sửa lỗi cụ thể đã thấy, không mở rộng thành một đợt viết lại toàn bộ auth/AI.

## 3. Phạm vi, mốc bàn giao và ưu tiên

| Mốc | Nội dung bắt buộc | Điều kiện qua mốc |
| --- | --- | --- |
| R0 — Repo và hợp đồng | Sửa ignore, baseline Git sạch, đổi cấu trúc, thống nhất cấu hình/ports/schema, xử lý lỗi P0 liên quan auth/cache | Có build/check cơ bản tái lập được; hợp đồng v1 đã chốt; các agent có thể tách nhánh |
| R1 — Luồng dữ liệu đầu tiên | Simulator → MQTT → bridge → Kafka → Spark → bronze/Cassandra/Redis | Truy vết được một tập `message_id` cố định qua các tầng; restart cơ bản được kiểm tra |
| R2 — Ứng dụng local hoàn chỉnh | 10 cảm biến, 12 zone, API, dashboard, alerts và vòng điều khiển bơm (legacy regression đã bỏ theo Q5=C, 2026-12-09) | Chạy từ checkout sạch; lệnh có ACK; E2E qua gateway; không cần cloud credentials |
| R3 — Phân tích và bằng chứng | B0–B3, backfill, quan sát pipeline, fault tests, E1–E5, tài liệu báo cáo/demo | Có artifact dữ liệu/metrics; baseline ML; số liệu thật kèm cấu hình máy |
| R4 — Hybrid/cloud | Profile cấu hình, connectivity checker, một đường chạy cloud cụ thể và demo Wokwi khi được chọn | Chạy thật, có log/bằng chứng và hướng dẫn thu hồi tài nguyên |

R2 là bản ứng dụng có thể demo; R3 là mốc hoàn thiện nội dung Big Data local. Nếu cần nghiệm thu **toàn bộ** phạm vi P1–P8 của tài liệu gốc thì còn phải đạt R4, bao gồm kiểm chứng Kafka/Cassandra cloud. Không đánh dấu toàn bộ kế hoạch hoàn thành chỉ vì local đã chạy.

Ưu tiên sau R3: replay Intel Lab, hybrid MQTT, Wokwi, rồi cloud từng thành phần. Airflow, Kubernetes, chuyển toàn bộ frontend sang TypeScript, viết lại auth, thay React framework, LLM tự điều khiển bơm và nhiều nhà cung cấp cloud cùng lúc để đợt sau. Phần ML mới trước hết phục vụ phân tích/dự báo; tự động tưới theo ML là phần mở rộng có đánh giá riêng.

### 3.1. Đối chiếu với P1–P8 của tài liệu gốc

| Phần gốc | Agent chính | Mốc mới | Điều chỉnh cần chú ý |
| --- | --- | --- | --- |
| Nền repo chưa có trong P1–P8 | A00, A01, A04 | R0 | Thêm migration, contract và sửa lỗi nền trước tích hợp |
| P1 Ingestion | A01, A02 | R1 | 111 luồng đúng scope; kiểm chứng ACK/session khi restart |
| P2 Storage | A01 | R1 | Có thể song song ingestion; sửa key/query/retention trước khi viết consumer |
| P3 Streaming | A03 | R1–R2 | Bronze trước parse/filter, stateful execution plan hợp lệ, timeout alert độc lập |
| P4 Batch & ML | A06 | R3 | Backfill tách realtime; split/tuning theo thời gian; báo đúng kết quả baseline |
| P5 Core | A04 | R0–R2 | Refactor cả startup/health/scheduler, sửa auth/JWT/cache để API mới chạy đúng |
| P6 Frontend | A05 | R2 | Bỏ dữ liệu ngẫu nhiên trong đường nghiệm thu; hỗ trợ scope, stale và command ACK |
| P7 Cloud | A08 | R4 | Một đường cloud cụ thể; kiểm tra thật trước khi công nhận tương thích |
| P8 Benchmark & tài liệu | A07, A00 | R3–R4 | Đo local ở R3; bổ sung cloud report sau R4 nếu có yêu cầu |

## 4. Cấu trúc repo đích và cách di chuyển

Tên sản phẩm dùng trong tài liệu: **Greenhouse IoT & Big Data**. Có thể đổi tên thư mục checkout ngoài cùng thành `greenhouse-iot-platform` sau này; không cần đổi tên GitHub repo hoặc Go module khi chỉ sắp xếp file.

```text
.
├── apps/
│   └── web/                         # React + Vite
├── services/
│   ├── api-gateway/                 # Go
│   ├── auth/                        # Node.js + MongoDB
│   ├── core-operations/             # FastAPI; Big Data
│   └── ai/                          # AI hiện tại; bật tùy nhu cầu
├── bigdata/
│   ├── simulator/                   # realtime, fault injection, backfill
│   ├── ingestion/                   # MQTT bridge, replay
│   ├── spark/{common,streaming,batch,ml}/
│   ├── storage/cassandra/           # schema/migration CQL
│   ├── firmware/wokwi-esp32/        # tùy chọn
│   └── tests/
├── packages/
│   └── contracts/
│       ├── sensor_catalog.json
│       ├── schemas/                 # sensor, alert, command, state, ground truth
│       ├── openapi/                 # Big Data API đã chốt
│       ├── fixtures/                # valid, invalid, late, duplicate, scope
│       └── generated/               # JSON/JS/Python sinh từ nguồn chuẩn
├── infra/
│   ├── compose/                     # overlay dev, server, hybrid/cloud
│   ├── mosquitto/
│   ├── hadoop/
│   └── spark/                       # image + connector manifest
├── deploy/
│   ├── env/                         # *.env.example; env thật được ignore
│   └── secrets/                     # ignore; chứng chỉ/bundle
├── scripts/                         # bootstrap, doctor, topics, smoke, batch, bench
├── tests/{contracts,integration,e2e}/
├── docs/
│   ├── PROJECT_UPGRADE_PLAN.md
│   ├── design/                     # tài liệu gốc
│   ├── adr/                        # quyết định và lý do
│   ├── agents/                     # task status + handoff
│   ├── runbooks/
│   └── reports/                    # báo cáo gọn; dữ liệu lớn ở artifacts/
├── .github/workflows/
├── compose.yaml                    # entrypoint local thống nhất
├── Makefile                        # lệnh điều phối; có lệnh tương đương trong README
├── AGENTS.md                       # quy ước repo khi bắt đầu triển khai
└── README.md
```

| Hiện tại | Đích | Những nơi phải cập nhật cùng lần di chuyển |
| --- | --- | --- |
| `Frontend/` | `apps/web/` | README, build context, script CI, đường dẫn generated catalog |
| `api_gateway/` | `services/api-gateway/` | Docker/Compose, config loader, script; giữ Go module path hiện tại trước |
| `user_auth_service/` | `services/auth/` | build context, env loader, script seed/test, Swagger file globs |
| `data_processor/` | `services/core-operations/` | Docker, PYTHONPATH, test discovery, đường dẫn config/credentials |
| `AI_service/` | `services/ai/` | Docker, config/data paths, test discovery, cache/model volume |
| Tài liệu thiết kế dài ở root | `docs/design/bigdata-design.md` | Link trong README và tài liệu này; giữ nguyên nội dung nguồn |
| `README.docker.md` | `docs/runbooks/local-development.md` | Hợp nhất chỉ dẫn, bỏ lệnh/port đã sai |
| `docker-compose.yml` | `compose.yaml` + overlay trong `infra/compose/` | Một project/network/Redis chung, volume có tên ổn định |

**Quy trình migration do A00 làm trước khi chia nhánh:**

1. Ghi manifest đường dẫn và snapshot hiện trạng; sửa `.gitignore` sang UTF-8, loại phần PowerShell; bổ sung `.vite/`, cache, logs, secrets và dữ liệu lớn vào ignore. Không xóa tệp cấu hình thật của người dùng.
2. Kiểm tra `git check-ignore` với `.env`, env service, secrets, cache và với file example phải commit được. Không dùng `git add .` trước khi xem danh sách file được đưa vào baseline.
3. Tạo commit baseline đã kiểm tra, sau đó commit chỉ di chuyển thư mục và sửa tham chiếu cần thiết. Không gộp sửa nghiệp vụ vào commit đổi tên.
4. Chỉnh build context/import/config path/README theo cấu trúc mới; chạy check tương ứng. Lưu tên volume cũ, cách backup/restore và lệnh quay về cấu hình trước; không dùng `down -v` khi nâng cấp.
5. Giữ Go module/import hiện tại để tránh đổi thêm danh tính repo; chỉ đổi khi URL repo mới đã được quyết định và có task riêng.
6. Xóa hoặc đánh dấu deprecated các entrypoint cũ sau khi hướng dẫn mới được kiểm chứng. Các agent nhận base commit sau migration; không tự tạo bản sao service ở đường dẫn cũ.

Đợt lập kế hoạch này **chỉ tạo file Markdown**, chưa thực hiện các bước migration trên.

## 5. Quyết định kiến trúc và hợp đồng chung

Những điểm dưới đây cụ thể hóa hoặc điều chỉnh bản thiết kế gốc. A00 ghi thành ADR và version hóa trước khi agent phụ thuộc bắt đầu; agent không tự đổi schema vì thấy tiện cho riêng mình.

### 5.1. Biên dịch vụ, cấu hình và ports

- `core-operations` sở hữu nghiệp vụ tưới, cấu hình, lịch, API cảm biến và API Big Data; Spark không trực tiếp bật bơm.
- Chỉ còn đường Big Data. Chế độ `DATA_SOURCE=adafruit` (Adafruit IO/Firebase) đã bị xóa hẳn theo quyết định Q5=C ngày 2026-12-09: core không đọc `DATA_SOURCE`, không nạp SDK cloud, Compose không còn profile `legacy`. Trước đó mặc định code là `adafruit` để tương thích.
- Một Compose project/network; không chạy hai Redis hoặc hai core trùng nhau như khi ghép hai Compose độc lập. AI/PostgreSQL thuộc profile tùy chọn; web, gateway và auth có đường chạy đầy đủ cho demo đăng nhập.
- Chọn một bộ versions đã kiểm thử tương thích giữa Python, Java, Spark/Scala, Kafka connector, Cassandra connector và Hadoop connector. Các version trong thiết kế gốc là đầu vào để thử, chưa phải bảo đảm tương thích; khóa image/dependencies sau khi build và smoke thật.
- Cấu hình endpoint qua env. Không đổi API công khai `/api/v1/core-operations/*` chỉ vì đổi tên thư mục. Các alias cũ chỉ giữ nếu có caller và test.

| Dịch vụ | Cổng host đề xuất | Địa chỉ nội bộ Compose |
| --- | --- | --- |
| Web dev | 5173 | theo dev profile |
| API Gateway | 8000 | `api-gateway:8000` |
| Auth | 3001 khi cần debug | `auth:3001` |
| Core | 8001 khi cần debug | `core-operations:8000` |
| AI | 8080, profile riêng | `ai:8080` |
| MQTT / Kafka | 1883 / 9094 | `mosquitto:1883` / `kafka:9092` |
| Spark master UI / driver UI | 8090 / 4040 | cấu hình theo image |
| HDFS UI / Cassandra / Redis | 9870 / 9042 / 6379 khi cần debug | tên service tương ứng |

`VITE_API_BASE_URL=http://localhost:8000/api/v1` cho local; auth/gateway dùng chung secret qua hai tên env hiện có hoặc một mapping rõ ràng. Cloud frontend cần build lại theo env vì Vite nhúng cấu hình lúc build. Hạ tầng/debug bind local ở cấu hình mặc định; ứng dụng đi qua gateway. README có bảng ports duy nhất và override khi host trùng cổng.

### 5.2. Catalog và scope của 10 cảm biến

- Nguồn chuẩn: `packages/contracts/sensor_catalog.json`, có `catalog_version`, tên chuẩn, nhãn, unit, scope, chu kỳ, valid range, boundary rules và rule trạng thái. Không giữ thêm bản chỉnh tay trong frontend/Spark/core.
- Sinh artifact frontend/Python khi build hoặc copy catalog vào từng image. Có kiểm tra generated output không bị lệch; không để container chỉ chạy được khi mount nguyên repo.
- Tên chuẩn: `temperature`, `humidity`, `light`, `soil_moisture`, `co2`, `soil_temperature`, `soil_ph`, `soil_ec`, `water_level`, `water_flow`. Alias `moisture`/`soil` chỉ nằm ở lớp tương thích.
- Có **9 luồng/zone × 12 zone + 3 water_level/nhà kính = 111 luồng**, không phải 120. Theo chu kỳ thiết kế: `12 × (3/5 + 2/10 + 1/30 + 2/60 + 1/2) + 3/10 = 16,7 msg/s`, khoảng **1.442.880 bản ghi/ngày**, trước lỗi/retry.
- `water_level` có `scope=greenhouse`, `zone_id=null`, `device_id=gh01-water_level`. MQTT dùng `greenhouse/{gh}/_greenhouse/sensor/water_level`; `_greenhouse` là scope key vận chuyển, không phải một zone thật. Các cảm biến khác có `scope=zone` và zone thật.
- API latest của một zone ghép 9 giá trị zone với water_level của nhà kính. Giữ scope gốc trong response; không tạo bốn bản ghi water_level giả cho bốn zone. Tương quan/ML broadcast giá trị nhà kính theo thời gian, kiểm tra thiếu dữ liệu.
- `quality=valid|invalid` độc lập với `status=normal|warning|critical|unknown`; `stale` là trạng thái độ mới. Ngoài valid range vẫn vào bronze; chỉ dữ liệu hợp lệ vào aggregate.
- Cận trên/dưới phải được viết thành quy tắc không chồng lấn. Ánh sáng xét khung giờ địa phương của nhà kính; event lưu UTC. `water_flow` cần trạng thái bơm đúng thời điểm, không chỉ ngưỡng tĩnh.

### 5.3. Schema sự kiện, lỗi và bronze

- Sensor v1 giữ các field của thiết kế gốc; bổ sung `scope`, `boot_id` và `dataset_id`. `message_id` là định danh sự kiện ổn định qua retry; `seq` chỉ có ý nghĩa trong `(device_id, boot_id)`. `ingest_time` do bridge gắn, không tin giá trị do thiết bị gửi.
- `event_time`, `ingest_time`, `processed_at`, `served_at` dùng UTC có timezone; xác định độ chính xác khi map timestamp sang Cassandra. Không dùng `datetime.now()` không timezone cho dữ liệu mới.
- Bridge giữ nguyên payload đầu vào trong envelope gồm raw bytes/base64 hoặc raw text, MQTT topic, thời điểm nhận, source và thông tin parse tối thiểu. JSON hỏng vẫn chuyển được vào raw bằng key fallback có quy tắc; Spark chịu trách nhiệm validate nghiệp vụ.
- Bronze lưu **mọi Kafka record đọc được**, gồm JSON hỏng, invalid, trùng, trễ; có Kafka topic/partition/offset, raw payload và `error_reason`. Không đặt bronze sau filter/dedup. Với record không parse được, partition theo ngày nhận và sensor type `_unknown`.
- Dead letter chứa vị trí nguồn, raw payload/reference và reason code xác định. Có thể gửi lại khi chạy lại batch; QA đối chiếu theo định danh nguồn, không chỉ đếm số Kafka record DLQ.
- Bảo đảm lưu trữ chỉ áp dụng sau điểm Kafka đã ACK và khi nguồn còn trong retention/volume còn nguyên. Phải theo dõi lag và thời gian tới retention; RF=1 không chịu được mất ổ đĩa của broker.
- Fixtures chung bao gồm: sai JSON, thiếu field, unit sai, NaN/Infinity, trùng ID, cùng timestamp khác ID, đổi boot, water_level cấp nhà kính, event tương lai, event trễ, dữ liệu backfill.

### 5.4. Giao nhận và điều khiển bơm

- Uplink là at-least-once. MQTT QoS 1 không tự bảo đảm bridge đã ghi Kafka: phải gắn ACK MQTT sau Kafka delivery success, hoặc ghi durable outbox trước ACK. Paho có chế độ manual ACK để ứng dụng xác nhận sau xử lý; version/client sử dụng phải được kiểm tra cùng callback API, không giả định dependency paho 1.6 của service cũ có API giống bản bridge mới. Kiểm thử crash đúng khoảng giữa hai ACK. Tham chiếu: [Paho Client — manual_ack và ack](https://eclipse.dev/paho/files/paho.mqtt.python/html/client.html).
- Mosquitto bật persistence, session/client ID ổn định và giới hạn queue rõ ràng. Kiểm chứng shared subscription khi mọi bridge đều offline; nếu chưa chứng minh lưu/khôi phục được thì bản đầu dùng một bridge subscriber bền vững, chỉ bật chia tải sau.
- Command schema có `command_id`, scope/zone, `action`, `duration_s`, `issued_at`, `expires_at`, actor và correlation ID. Publish command MQTT **không retained**. Downlink chỉ commit Kafka offset sau publish ACK hoặc sau ghi outbox bền vững.
- Retry giữ nguyên `command_id`; actuator/simulator lưu dedup bền qua restart, không khởi động lại timer khi nhận lệnh cũ. Lệnh đã hết hạn không được thực thi sau reconnect; OFF luôn có đường thực thi rõ ràng.
- API trả `202 accepted` khi đưa lệnh vào hàng đợi; trạng thái `pending → applied|rejected|expired|failed` chỉ đổi theo ACK/callback tương ứng. Kafka ACK không đồng nghĩa bơm đã chạy.
- Trạng thái thiết bị gửi cả `command_id`, `state`, `event_time`, `boot_id` và version/seq; retained state là trạng thái được thiết bị xác nhận, không phải dự đoán từ phía gửi lệnh.
- Mỗi zone có một chủ điều khiển tại một thời điểm. `gh01/z1` dùng core; controller tự động của simulator tắt cho zone này. Manual override, lịch và auto có ưu tiên và TTL; không để ba vòng điều khiển bật/tắt tranh nhau.
- `duration_s` có giới hạn, hết hạn tự tắt, thiếu telemetry/ACK không báo thành công. Phần này là hành vi cần thiết cho vòng điều khiển của đồ án, không biến thành dự án bảo mật production.

### 5.5. Streaming, idempotency và dữ liệu đến trễ

- Mỗi query có checkpoint bền và tên ổn định; không chia sẻ checkpoint. Khi đổi schema/state operator, viết kế hoạch migrate/rebuild từ Kafka/bronze, không xóa checkpoint để che lỗi.
- Q1 bronze độc lập với luồng valid/dedup; triển khai Q1, Q2 Cassandra và Q5 Redis trước rồi mới Q3 aggregate, Q4 alerts, Q6 archive.
- A03 phải làm spike chạy thật cho tổ hợp dedup, aggregation, output mode và stateful alert. Bản Spark 3.5 được thiết kế gốc nhắm tới không hỗ trợ nối nhiều stateful operator ở Update/Complete mode; vì vậy mẫu dedup rồi aggregate Q3 ở Update mode cần đổi execution plan. Tách qua topic/stage trung gian hoặc chọn phương án khác đã thử, được A00/A01 cập nhật hợp đồng, thay vì cố nhồi sáu query vào một DataFrame. Tham chiếu: [Spark 3.5.6 — Unsupported Operations](https://spark.apache.org/docs/3.5.6/structured-streaming-programming-guide.html#unsupported-operations).
- Watermark 2 phút tính theo tiến triển event-time, không phải lời hứa chấp nhận mọi bản ghi trễ 2 phút theo đồng hồ thật. Phân biệt aggregate **tạm thời** cập nhật mỗi batch với aggregate **chốt** sau watermark. Cảnh báo cần phản ứng sớm không chờ cửa sổ chốt.
- Cassandra đọc theo query-first; raw key có `message_id` cùng timestamp và scope để không ghi đè hai sự kiện khác nhau cùng millisecond. Không chỉ dùng timestamp/device làm định danh. Upsert cùng ID phải cho cùng kết quả khi retry.
- Alert ID xác định theo thiết bị/rule/episode; chỉ phát khi chuyển mức hoặc phục hồi. Đường out_of_range lấy từ invalid; đường device_silent dùng timeout/heartbeat độc lập, kể cả khi luồng không còn dòng mới.
- Rule bơm–lưu lượng dùng state có hiệu lực theo thời gian và giới hạn độ cũ. Topic compacted current state không thay thế lịch sử trạng thái; lưu các transition vào archive để batch đối chiếu.
- Redis latest cập nhật atomically theo `(event_time, seq/boot, message_id)` với quy tắc tie-break đã chốt; dữ liệu cũ từ late/replay/restart không ghi đè dữ liệu mới. Hash TTL không đủ: trả độ mới **từng sensor**, ví dụ `max(3 × chu kỳ, 15 s)` theo catalog.
- Metrics phân biệt ingest lag, processing lag, thời điểm Redis ghi và thời điểm web hiển thị; không cộng throughput của sáu query đọc cùng nguồn thành sáu lần dữ liệu thật.

### 5.6. API và lưu trữ

- Giữ API cũ; `/api/sensors/snapshot` có thể mở rộng đủ 10 field nullable trong Big Data. Với legacy thiếu sáu cảm biến mới, trả null/unknown thay vì buộc tạo feed mới hoặc coi toàn hệ thống hỏng.
- API mới ở core là `/api/bigdata/*`; phía ngoài đi qua `/api/v1/core-operations/bigdata/*`. OpenAPI phải có schema response, ví dụ, lỗi, phân trang và quy tắc timestamp trước khi web triển khai.
- Readings/aggregates/alerts luôn giới hạn thời gian, số zone và số điểm; quy định pagination cursor, order và truy vấn nhiều ngày. Mức mặc định đề xuất: page 500, tối đa 2.000 điểm/page; range tối đa tùy endpoint được chốt trong OpenAPI.
- Cassandra dùng đúng partition/clustering key, không dựa vào `ALLOW FILTERING` hoặc scan toàn cụm cho dashboard. Severity filter/zone list cần bảng truy vấn phù hợp hoặc lọc trên page hữu hạn với semantics được công bố.
- Các bảng daily stats/forecast cũng cần retention hoặc time bucket; thiết kế gốc chưa bucket mọi bảng. CQL schema phải được đối chiếu từng endpoint trước khi cố định.
- RedisDocumentStore thay Firebase cho config/schedule chỉ được coi là bền khi Redis bật AOF/volume và có backup. Phải test semantics update/push/delete, thao tác đồng thời và phục hồi lịch sau restart; không dùng Redis cache có TTL để lưu lịch tưới.
- Health tách liveness với readiness; mode Big Data kiểm tra dependency của Big Data, không gọi Adafruit. API fail rõ khi dependency lỗi; không trả số 0/random như dữ liệu đo thật.

## 6. Phân công agent và task card

Các đường dẫn từ đây là **cấu trúc đích**. Mỗi agent có thể được dùng lại qua nhiều lượt; không cần mở đồng thời tất cả các vai trò. Một người có thể lần lượt đảm nhiệm nhiều vai trò nếu chạy tuần tự.

### A00 — Coordinator / kiến trúc / migration

**Mục tiêu:** tạo nền chung, chốt interface và tích hợp kết quả. Đây là vai trò điều phối xuyên suốt, không phải một agent chỉ viết thêm tài liệu rồi rời dự án.

**Sở hữu:** layout repo, `.gitignore`, `.gitattributes`, `AGENTS.md`, `packages/contracts/**`, `docs/adr/**`, task board và README cấp root. Chỉ A00 nhận thay đổi contract/root layout; các agent khác gửi đề xuất có ví dụ và tác động.

**Task:**

- [ ] `A00-01`: xử lý F01, kiểm tra file nhạy cảm/generated, ghi baseline hiện trạng và tạo commit nền theo mục 4.
- [ ] `A00-02`: di chuyển thư mục theo bảng mapping; ghi migration manifest, chỉnh tham chiếu, ổn định base commit cho worker.
- [ ] `A00-03`: tạo catalog/schemas/OpenAPI/fixtures v1; chốt scope water_level, ID, timestamps, lỗi, command ACK, Redis keys và CQL query matrix cùng A01/A03/A04.
- [ ] `A00-04`: viết ADR cho stack compatibility, Compose topology, event delivery, stateful Spark, data retention, source adapters và chế độ backfill; ghi quyết định đã thử với quyết định còn chờ spike.
- [ ] `A00-05`: tạo task board theo ID; mỗi task có dependency, owner, trạng thái và evidence; xử lý thay đổi interface theo version và cập nhật mọi consumer.
- [ ] `A00-06`: tích hợp theo thứ tự phụ thuộc, chạy gate trên commit tích hợp; cập nhật README và link tài liệu sau di chuyển.

**Đầu ra:** hợp đồng v1, manifest migration, ADR, baseline commit, lệnh chạy thống nhất, task board và các mốc R0–R4 có evidence.

**Nghiệm thu:** `git check-ignore` đúng cho env/secrets/cache nhưng cho phép examples; link nội bộ không hỏng; không còn chỉ dẫn thực thi trỏ thư mục cũ; fixtures validate schema; worker không cần đoán key/status/port. Spike chưa giải quyết phải ghi dependency cụ thể, không đánh dấu contract liên quan đã khóa.

### A01 — Hạ tầng local, packaging và storage

**Bắt đầu sau:** migration và contract nền G0a. Có thể làm song song A02/A04. **Sở hữu:** `compose.yaml`, `infra/**`, `deploy/**` phần local, `bigdata/storage/**`, Dockerfiles, dependency manifests/lockfiles và script doctor/bootstrap/storage-init. A08 chỉ sửa cloud overlay sau khi nhận bàn giao.

**Task:**

- [ ] `A01-01`: chuẩn hóa runtime của năm app; sửa paths, env loading/build context, mount dev và release. Kiểm tra resolver Python AI, dependency auth và Node/Go theo build thật; khóa versions thay vì nâng tất cả lên latest.
- [ ] `A01-02`: tạo Compose dùng một network/Redis; profiles `legacy`, `bigdata`, `ai`, `tools` hoặc bộ tên tương đương được tài liệu hóa. Có đường bật web/gateway/auth/core đầy đủ và đường chạy pipeline độc lập khi phát triển.
- [ ] `A01-03`: thêm Mosquitto persistence, Kafka KRaft/listeners host-vs-container, HDFS volume/checkpoint, Cassandra heap/CQL, Redis AOF. Named volumes tách rõ data và checkpoint.
- [ ] `A01-04`: tạo init job idempotent cho topics, CQL và HDFS. Dependency bắt đầu khi health sẵn sàng, init lỗi phải fail rõ; restart init không xóa dữ liệu.
- [ ] `A01-05`: thiết kế raw/aggregate/alerts/stats/forecast theo API query matrix; bảo toàn `message_id`, scope, day/time bucket và TTL. Seed fixture đủ để API/web phát triển trước streaming.
- [ ] `A01-06`: đóng sẵn connector/JAR trong image Spark; lưu manifest Python/Java/Scala/JAR/image versions. Doctor kiểm tra runtime, env bắt buộc, ports, disk và kết nối cần thiết; không in secrets.
- [ ] `A01-07`: đo RAM/CPU/disk lúc idle và demo, chốt memory limit đã chạy thử; tạo cấu hình dev nhỏ 1 nhà kính × 1 zone và full demo 3 × 4. Không dùng reduced profile làm số liệu nghiệm thu full.

**Đầu ra:** images build được, Compose local/legacy, examples, schema CQL, init jobs, connectivity smoke, version matrix và runbook volumes/backup.

**Nghiệm thu:** `docker compose ... config` và `build` qua; máy sạch chạy đúng profiles; lệnh init chạy lần hai không nhân dữ liệu; Redis/Cassandra/HDFS giữ fixture sau restart; gateway gọi backend bằng service DNS; không thiếu binary do mount. Budget RAM trong tài liệu gốc phải được đo lại, chưa coi 10,5 GB là kết quả của repo này.

### A02 — Simulator, fault injection và MQTT ↔ Kafka

**Bắt đầu sau:** G0a; tích hợp sau hạ tầng ingestion của A01. **Sở hữu:** `bigdata/simulator/**`, `bigdata/ingestion/**`, script inject/replay. Contract do A00 sở hữu; simulator tạo dữ liệu backfill, A06 sở hữu job và đánh giá backfill.

**Task:**

- [ ] `A02-01`: simulator đọc catalog, config topology/seed và sinh đủ 111 luồng ở full demo; một trạng thái vi khí hậu chung cho mỗi zone, bồn chung mỗi nhà kính; tách bước thời gian mô phỏng và tốc độ publish.
- [ ] `A02-02`: triển khai mô hình ngày/đêm, nhiễu, soil moisture, lưu lượng và mực nước; cùng seed có thể tái lập trên clock giả; unit test các bất biến vật lý và phản ứng khi bật bơm.
- [ ] `A02-03`: chèn spike/stuck/dropout/duplicate/late/malformed/pump_fault bằng seed hoặc command; ground truth ghi start/end, device/rule/fault, event IDs và run ID để đánh giá được.
- [ ] `A02-04`: bridge uplink giữ raw envelope, stable ID/partition key, producer retry/idempotence; backpressure có giới hạn và metrics; ACK/outbox theo mục 5.4, không silent-drop khi Kafka ngừng.
- [ ] `A02-05`: downlink có retry/ACK/expiry; simulator xử lý command dedup bền, publish state và lưu lifecycle command; expiry/timer còn hiệu lực sau restart theo policy.
- [ ] `A02-06`: các profile demo/medium/load và CLI sinh backfill theo khoảng thời gian, run ID, seed, tốc độ; replay có timestamp policy rõ. Chế độ backfill không phát lệnh điều khiển thực.
- [ ] `A02-07`: tắt/bật bridge với session ổn định, broker persistence; kiểm thử crash trước/sau Kafka ACK và downlink ACK, ghi boundary nào được bảo đảm.

**Đầu ra:** source và config simulator/bridge, CLI inject/backfill/replay, fixtures ground truth, log một vòng lệnh và báo cáo retry/crash.

**Nghiệm thu:** full demo gần 16,7 msg/s theo cửa sổ đo đủ dài; đúng số device/scopes; tắt bridge một phút rồi chạy lại đối chiếu tập ID đã broker ACK; duplicate command không tưới lần hai; lệnh quá hạn không chạy khi reconnect. Broker quá queue limit phải có lỗi/metrics, không tuyên bố không mất tin ngoài điều kiện đã cấu hình.

### A03 — Spark streaming, serving và alert engine

**Bắt đầu sau:** G0a để viết transform; cần G1 ingestion/storage và version matrix trước khi chạy job tích hợp. **Sở hữu:** `bigdata/spark/common/**`, `bigdata/spark/streaming/**`, streaming tests; batch dùng chung helper qua interface do A03 công bố.

**Task:**

- [ ] `A03-01`: spike source/connectors, checkpoint recovery, dedup + aggregate + stateful alerts trên Spark đã khóa. Chốt execution plan hợp lệ; nếu cần stage/topic mới, báo A00/A01 trước khi triển khai consumer.
- [ ] `A03-02`: Q1 raw bronze lưu cả malformed/invalid/duplicate/late với Kafka provenance; native file sink/checkpoint riêng, đo file count và bytes thực.
- [ ] `A03-03`: Q2 raw Cassandra và Q5 Redis latest; unit test transform, integration test retry upsert/atomic latest, timestamp ties và event cũ tới sau event mới.
- [ ] `A03-04`: Q3 aggregate theo event-time; nêu rõ provisional/final, boundary của watermark, late metrics; count chỉ valid unique. Update mode retry không được cộng dồn count lần hai.
- [ ] `A03-05`: Q4 threshold, out_of_range, stuck, silent, pump_no_flow/leak và recovery; timeout hoạt động khi thiết bị ngừng gửi; correlation với actuator state đúng thời điểm.
- [ ] `A03-06`: Q6 archive irrigation/ground truth/actuator transitions; parse failure lưu raw, không mất nhãn đánh giá vì schema lỗi.
- [ ] `A03-07`: metrics per query + metrics toàn pipeline, deterministic alert IDs và checkpoint paths; graceful shutdown, retry/backpressure và listener không làm chết stream vì Redis metrics tạm lỗi.

**Đầu ra:** job chạy được bằng submit script, reusable transform, streaming runbook, metrics schema, checkpoint/recovery report và test stateful operators.

**Nghiệm thu:** fixture có ID biết trước xuất hiện đúng tầng; invalid không vào aggregate nhưng có bronze/DLQ; rerun không tăng raw logical row count; latest không lùi thời gian. Restart stream giữ dữ liệu trong điều kiện retention và volume còn nguyên. Cảnh báo pump fault đạt deadline đã chốt mà không chờ watermark chốt toàn cửa sổ.

### A04 — Core API, source adapters và sửa tích hợp gateway/auth

**Bắt đầu sau:** G0a; adapter/API có thể dùng Redis/Cassandra seed và fake client trước khi có Spark. **Sở hữu:** source/tests của `services/core-operations/**`, `services/api-gateway/**`, `services/auth/**`; phối hợp A01 để đổi manifests/Dockerfiles, không tự sửa file A01 đang giữ.

**Task:**

- [ ] `A04-01`: sửa public route matching theo exact path hoặc prefix có boundary/method rõ; dùng JWT access với `sub`, thống nhất secret/type/expiry và mapping role. Bỏ log token. Test anonymous, token hỏng/hết hạn, refresh token và user không có quyền điều khiển; kiểm tra cả middleware thực sự được gắn vào route.
- [ ] `A04-02`: định nghĩa interface `SensorSource`, `ActuatorGateway`, `DocumentStore`, `TimeSeriesRepository`; legacy client và stream adapter thực hiện cùng interface. Refactor factory/lifecycle/health/collector/scheduler theo dependency được inject.
- [ ] `A04-03`: xử lý hai `_cache_reading`, ngưỡng critical, timezone; xác định DataManager nào được dùng rồi hợp nhất phần cần thiết. Không giữ nhiều snapshot cache che dữ liệu mới; cấu hình cache theo data source.
- [ ] `A04-04`: thêm sáu sensor qua catalog/collector tổng quát, EnvironmentSnapshot/Analyzer hỗ trợ scope. Legacy thiếu feed mới vẫn khởi động và trả unknown/null; không tự tạo hàng loạt feed mới để làm test pass.
- [ ] `A04-05`: RedisDocumentStore có namespace/config/schedule/history, thao tác atomic cần thiết và persistence; Kafka producer cho commands/events, consumer state/alerts có consumer group/offset policy rõ, không chạy trùng scheduler khi thêm API worker.
- [ ] `A04-06`: triển khai endpoints theo bảng mục 7; repo Cassandra phân trang, limit/range, consistent response/error; endpoint catalog cung cấp catalog version cho frontend.
- [ ] `A04-07`: command `202` + status theo ACK, duration/expiry/idempotency, ưu tiên manual/schedule/auto; hỗ trợ zone bất kỳ. Lệnh legacy primary zone vẫn dùng route cũ.
- [ ] `A04-08`: sửa config loader gateway, path rewrite/CORS và service env; kiểm thử login → API qua gateway. Auth chỉ sửa lỗi cần cho baseline, không làm lại mô hình role/permission toàn bộ.

**Đầu ra:** adapters, API/OpenAPI implementation, gateway/auth patch nhỏ có test, mode-aware readiness, legacy regression suite và migration note cho config/lịch.

**Nghiệm thu:** startup Big Data không credentials ngoài; fake Adafruit/Firebase xác nhận không được khởi tạo ở mode này; snapshot đủ 10 slot; protected request không token trả 401, thiếu quyền trả 403, access token hợp lệ đi được. Lịch/config sống qua restart; không có hai vòng tưới cùng điều khiển một zone. Regression legacy chạy bằng fake client, test kết nối thật tách riêng.

### A05 — Frontend và trải nghiệm dữ liệu

**Bắt đầu sau:** G0a để dựng mock theo OpenAPI; tích hợp sau API A04. **Sở hữu:** `apps/web/src/**`, frontend tests và asset cần cho giao diện. Đề xuất dependency mới cho A01, tránh tự ghi lockfile khi A01 đang ổn định build.

**Task:**

- [ ] `A05-01`: chuyển base URL sang env; gom API client và sensor service đang dùng, xóa mã chết sau khi tìm caller; xử lý auth refresh một nơi. Dọn lỗi lint/build của baseline và ghi lỗi nào đã có từ trước.
- [ ] `A05-02`: dùng catalog generated và tên chuẩn; lớp tương thích cho các màn cũ. Màu/status theo backend/catalog, không thêm bộ ngưỡng chỉnh tay khác.
- [ ] `A05-03`: trang `/bigdata` có nhà kính/zone selector, 10 card đúng scope/unit/time/source, chart aggregate, alert table, daily stats và pipeline metrics; thêm route/sidebar/permission.
- [ ] `A05-04`: polling 5 giây có hủy request khi unmount/đổi zone; không chồng request; page/cursor/range phù hợp API; không tải hàng triệu raw points về browser.
- [ ] `A05-05`: xử lý loading/empty/error/stale/disconnected; giữ event time thật khi cache fallback; không biến null thành 0. Loại biểu đồ/điểm số random trong đường dữ liệu của bản nâng cấp; mock chỉ bật rõ trong dev/test.
- [ ] `A05-06`: điều khiển pump có pending/applied/rejected/timeout, hiển thị thiết bị xác nhận và thời gian tưới; khóa thao tác theo quyền. Nút gửi được request không được coi là bơm đã bật.
- [ ] `A05-07`: cập nhật Home, Devices và Reports đang dùng sensor service; giữ login/schedule/AI optional hoạt động hoặc hiện trạng thái dependency chưa bật rõ ràng. Kiểm tra layout mobile và keyboard cho thao tác chính.

**Đầu ra:** web tích hợp dữ liệu thật, fixture/mock chỉ cho phát triển, kiểm thử luồng dữ liệu và screenshots của các trạng thái chính.

**Nghiệm thu:** lint/build pass; E2E đổi zone, dữ liệu/stale/error và ACK bơm; không hiển thị random như số liệu đo; water_level nhận diện là bồn dùng chung. Đo sensor → browser theo mục 10, gồm cả API cache và chu kỳ polling.

### A06 — Batch analytics, backfill và ML

**Bắt đầu sau:** schema/fixtures để phát triển; G2 streaming archive để nghiệm thu dữ liệu thật. **Sở hữu:** `bigdata/spark/batch/**`, `bigdata/spark/ml/**`, script chạy batch và artifact đánh giá. A02 cung cấp generator; A03 sở hữu common helpers.

**Task:**

- [ ] `A06-01`: quy trình backfill có seed, `dataset_id`, thời gian, counts và manifest. Chạy nhỏ trước 1 ngày/ít zone, rồi 14–30 ngày; không mặc định bắt mọi máy tạo ngay 43 triệu record.
- [ ] `A06-02`: B0 dedup toàn phần/validate/compact; xử lý muộn bằng reprocess cửa sổ ngày hữu hạn có cấu hình. Chỉ overwrite partition/ngày trong scope được chọn, chạy lại không nhân kết quả.
- [ ] `A06-03`: B1 daily stats/count/p95/in-range/completeness. Mẫu kỳ vọng dựa vào catalog, active interval, scope, tốc độ mô phỏng và downtime; completeness không tăng vì duplicate hoặc device chưa triển khai.
- [ ] `A06-04`: B2 feature/correlation/anomaly; water_level join cấp nhà kính, sensor thiếu và mẫu số được mô tả. Z-score/cluster không biến mọi outlier thành nhãn đúng; đối chiếu ground truth bằng event ID hoặc khoảng thời gian với tolerance công bố.
- [ ] `A06-05`: B3 resample 5 phút, label đúng `t+30 phút`, lag/feature chỉ lấy quá khứ. Không dùng đơn giản `lead(6)` nếu thiếu bin làm nhảy thời gian; split train/validation/test theo ngày và purge biên tối thiểu theo horizon/lookback để tránh leakage.
- [ ] `A06-06`: so persistence, LinearRegression, RandomForest, GBT; fit imputer/scaler/tuning chỉ trên train/validation theo thời gian, không random split mặc định. Báo RMSE/MAE/R² và theo zone; lưu dataset hash, seed, split, feature list và model version.
- [ ] `A06-07`: schedule B0→B1→B2 có dependency thành công/retry/lock; B3 tuần/thủ công. Không chỉ dùng ba cron lệch 15 phút rồi giả định job trước đã xong. Có CLI chạy lại một ngày.

**Quy tắc backfill:** tách topic/consumer/checkpoint/run path khỏi realtime, ví dụ topic `backfill.<run_id>.sensor.raw`, lake `/iot/backfills/<run_id>/...`; bounded job đọc hết run. Không ghi Redis latest, cảnh báo live hoặc điều khiển bơm từ lịch sử cũ. Nếu cần publish thống kê vào serving phải chọn dataset rõ và không đè dữ liệu live; schema/API liên quan được A00 version hóa trước.

**Đầu ra:** B0–B3, manifest backfill, gold/model artifacts, báo cáo so baseline, anomaly evaluation, scheduler/runbook. Forecast serving/inference chỉ triển khai ở task mở rộng sau khi model được đánh giá, không trả forecast giả khi chưa có model.

**Nghiệm thu:** rerun batch idempotent; dữ liệu trễ được batch bổ sung; ít nhất 14 ngày dùng cho train và một tập test độc lập theo thời gian; count khớp manifest sau lọc. GBT tốt hơn baseline là mục tiêu nghiên cứu; nếu chưa đạt phải báo đúng metrics, tìm leakage/data issue/tuning và giữ task cải thiện mở, không chỉnh số liệu để qua mốc. Ma trận từ simulator phải được ghi rõ là dữ liệu giả lập.

### A07 — QA tích hợp, CI, benchmark và tài liệu demo

**Bắt đầu sau:** G0a để dựng harness; chạy tích hợp khi từng mốc bàn giao xong. **Sở hữu:** `tests/**`, `.github/workflows/**`, scripts smoke/e2e/bench và `docs/reports/**`, runbook kiểm thử/demo. Test nội bộ service do agent service sở hữu; A07 không sửa implementation để làm assertion pass.

**Task:**

- [ ] `A07-01`: tách unit offline khỏi integration cần MongoDB/Redis/... và live test cần credentials; thay script chỉ in/return bool bằng assertion ở các đường dùng để nghiệm thu. Test live không chạy mặc định.
- [ ] `A07-02`: CI theo đường dẫn thay đổi: contract/generated drift, web lint/build, Go test/vet, auth tests có DB riêng, Python unit và Spark transform; integration profile riêng với timeout/cleanup không xóa volume người dùng.
- [ ] `A07-03`: E2E fixture ID cố định, phân loại valid/invalid/malformed/duplicate/late; kiểm tra bronze/Cassandra/Redis/DLQ và aggregate. Đối chiếu tập ID/provenance, không chỉ tổng số dòng.
- [ ] `A07-04`: E2E qua browser/gateway cho login, zone selection, stale state, alerts, pump ACK, lịch tưới; assert request không quyền bị từ chối ở backend.
- [ ] `A07-05`: fault tests bridge/Spark/broker/storage restart, dependency tạm mất, stale telemetry, duplicate/expired command; ghi dữ liệu mất/trùng và thời gian phục hồi trong giới hạn bảo đảm.
- [ ] `A07-06`: thực hiện E1–E5 theo mục 10; thu RAM/CPU/disk/lag và manifest cấu hình. Tăng tải từng bậc và dừng đúng điều kiện, không chạy batch/ML cùng benchmark trừ khi đo riêng sự tranh chấp tài nguyên.
- [ ] `A07-07`: kiểm chứng README từ checkout sạch và volume test mới; viết demo 10–15 phút, expected outputs và cách khôi phục nếu một bước hỏng.

**Đầu ra:** CI, harness, reports CSV/JSON gọn, screenshots/log references, benchmark report, runbook demo và danh sách giới hạn còn mở.

**Nghiệm thu:** gate có command và exit code rõ; skip có lý do không được tính là pass; không bịa số hiệu năng khi chưa đủ tài nguyên. Report ghi phiên bản, cấu hình máy, seed, thời gian đo, cỡ mẫu và bottleneck.

### A08 — Hybrid/cloud và firmware tùy chọn

**Bắt đầu sau:** local contracts ổn định và G2; chỉ cần thực thi cloud sau khi có endpoint/credentials/tài nguyên phù hợp. **Sở hữu sau bàn giao A01:** cloud/hybrid overlays và examples trong `deploy/`, cloud connectivity script, `bigdata/firmware/**`, cloud runbook. Không sửa local Compose đang được A01/A00 tích hợp mà không gửi patch phối hợp.

**Task:**

- [ ] `A08-01`: chọn một đường triển khai mục tiêu; xác minh tính năng, connector/auth/TTL/giới hạn cần dùng từ tài liệu chính thức tại thời điểm làm. Không mặc định mọi dịch vụ nói Kafka/Cassandra-compatible là thay thế tương đương.
- [ ] `A08-02`: cấu hình MQTT TLS, Kafka SASL_SSL, Redis TLS, Cassandra cloud và lake/checkpoint; phân biệt endpoint host/VM/container. Không hard-code provider vào transform/nghiệp vụ.
- [ ] `A08-03`: connectivity checker kiểm tra DNS/TLS/auth/topic/CQL/lake read-write theo dependency được bật, che thông tin nhạy cảm; local vẫn chạy được khi không có credentials cloud.
- [ ] `A08-04`: hybrid đưa MQTT ra ngoài trước; Wokwi gửi schema v1/nhận pump command và report state. Firmware áp dụng expiry/dedup cùng hợp đồng; kiểm tra TLS/chứng chỉ thay vì tắt verify cho qua demo.
- [ ] `A08-05`: nếu nghiệm thu P7 đầy đủ, chạy ít nhất Kafka và Cassandra cloud bằng cùng business code; ghi cấu hình connector, bằng chứng đường dữ liệu, giới hạn và lệnh teardown.

**Đầu ra:** examples không secrets, scripts, firmware, cloud compatibility matrix và evidence hoặc trạng thái chưa kiểm chứng nêu dependency cụ thể.

**Nghiệm thu:** cùng fixtures đi qua đường local và đường cloud đã chọn; đổi endpoint/config không đổi transform; không đánh dấu cloud pass chỉ vì file example tồn tại. Nếu chưa có tài khoản/ngân sách, hoàn thiện cấu hình và test offline trước, ghi cloud integration chưa chạy; R0–R3 vẫn tiếp tục.

## 7. Danh sách API cần chốt trước khi frontend tích hợp

Các path bên dưới là path **trực tiếp của core**; phía gateway thay `/api/` bằng `/api/v1/core-operations/`. Các endpoint mới dùng envelope thống nhất cho data/page/error và có `catalog_version` khi cần; API cũ giữ response để tương thích.

| Method / path | Dữ liệu / hành vi | Điều kiện contract |
| --- | --- | --- |
| `GET /api/bigdata/catalog` | Catalog/version để client kiểm tra | Không có secrets; generated frontend cùng version |
| `GET /api/bigdata/zones` | Nhà kính/zone, lần nhận gần nhất, online/stale | Không coi mọi member cũ trong Redis set là đang online |
| `GET /api/bigdata/zones/{gh}/{zone}/latest` | 9 sensor zone + water_level nhà kính | Giá trị nullable, scope, event/ingest/served time, quality/status/stale/source |
| `GET /api/bigdata/readings` | `gh`, `zone`, `sensor_type`, `from`, `to`, `limit`, `cursor` | Raw point query theo bucket, range hữu hạn, order/cursor rõ |
| `GET /api/bigdata/aggregates` | Cửa sổ 1 phút theo gh/sensor/zones/range | `window_start/end`, count, avg/min/max, provisional/final nếu cung cấp |
| `GET /api/bigdata/alerts` | Gh/time range/severity/cursor | Có alert ID, rule, episode và trạng thái phục hồi; filter không làm pagination sai |
| `GET /api/bigdata/daily-stats` | Gh/sensor/days hoặc range | Completeness/count/expected count, timezone và dataset rõ |
| `GET /api/bigdata/pipeline/metrics` | Ingest/processing rate, lag, p95, counts, updated_at | Có cửa sổ đo; stale metrics không hiện như current |
| `POST /api/bigdata/zones/{gh}/{zone}/pump/{on\|off}` | Command có duration/expiry/idempotency | Yêu cầu auth/quyền; trả 202 + command ID; không trả applied sớm |
| `GET /api/bigdata/commands/{command_id}` | Pending/applied/rejected/expired/failed | Có thời điểm chuyển trạng thái và ACK nguồn |
| `GET /api/bigdata/forecast/{gh}/{zone}` | Chỉ mở khi inference/serving có thật | Model/data version, horizon; no-forecast có response rõ, không mock |

Không có thông số Cassandra hợp lệ thì trả validation error trước khi query. Không tự thêm khả năng query SQL tùy ý từ browser. API control có test role/permission phía backend, không chỉ ẩn nút trên UI.

## 8. Thứ tự thực thi và công việc song song

### 8.1. Dependency tổng quát

```text
A00: baseline → migration → contract v1 (G0a)
                         │
          ┌──────────────┼────────────────┐
          ▼              ▼                ▼
 A01: infra/storage  A02: sim/bridge  A04: P0 + adapters
          └──────┬───────┘                │
                 ▼                        ▼
            G1: ingestion           G0b: baseline app
                 │                        │
                 ▼                        ▼
       A03: streaming → G2       A04: API/control ↔ A05: web
                 └──────────────┬─────────┘
                                ▼
                    G3: local app + vòng bơm
                                │
                 ┌──────────────┼────────────────┐
                 ▼              ▼                ▼
          A06: batch/ML    A07: QA/benchmark  A08: hybrid/cloud
                 └──────────────┼────────────────┘
                         G4 local / G5 cloud
```

A04/A05 được phát triển dựa trên fixtures trước G2, nhưng không nghiệm thu bằng mock. A06 có thể viết job trước G3 khi G2 đã có archive; cloud không cần chờ huấn luyện ML. Không ép toàn bộ công việc theo một chuỗi dài như P1→P2→P3 nếu ingestion và storage đang độc lập.

### 8.2. Lịch chia slot đề xuất

Giả định công cụ chạy được tối đa bốn agent cùng lúc: **A00 + ba worker**. Bảng là thứ tự theo gate; mỗi đợt có thể cần nhiều lượt làm việc, không phải hứa hoàn thành trong một phiên chat.

| Đợt | Coordinator | Worker 1 | Worker 2 | Worker 3 | Đầu ra chặn đợt sau |
| --- | --- | --- | --- | --- | --- |
| W0 | A00 baseline/migration/contracts | Chưa mở nhánh | Chưa mở nhánh | Chưa mở nhánh | G0a |
| W1 | Chốt schema/CQL/API và tích hợp | A01 infra + packaging | A02 simulator + bridge | A04 lỗi P0 + adapter nền | G0b, G1 |
| W2 | Review execution plan và hợp đồng | A03 spike + bronze/latest/raw/aggregate | A04 API/control, xong thì chuyển A07 harness | A05 web trên fixtures → API thật | G2; API usable |
| W3 | Tích hợp vòng bơm, regression và docs | A03 alerts/archive/metrics, phối hợp A05 sửa tích hợp khi cần | A06 B0–B2/backfill | A07 E2E/fault/CI | G3; archive/analytics nền |
| W4 | Đóng release và ghi giới hạn | A06 B3/evaluation hoặc frontend còn task mở | A07 E1–E5/clean checkout | A08 hybrid/cloud theo điều kiện | G4 và G5 nếu đủ điều kiện |

Nếu W2 còn frontend chưa xong thì tiếp tục A05 trước khi tái sử dụng slot; không mở thêm worker để vượt giới hạn. A07 có thể nhận checklist từ sớm và triển khai harness ngay khi slot A04 trống. Cloud bị thiếu credentials không chặn nhánh local/ML/benchmark.

### 8.3. Quy tắc quyền sửa file

- Root layout/contracts/ADR do A00 giữ. Compose/infra/manifest/lockfile do A01 giữ trong W1–W2; cloud overlay bàn giao cho A08 sau đó.
- A04 giữ source core/gateway/auth; A05 giữ source web; A02 giữ simulator/ingestion; A03 giữ Spark common/stream; A06 giữ batch/ML; A07 giữ E2E/CI/benchmark.
- Agent cần sửa file của owner khác gửi patch/đề xuất rõ; owner nhận và áp dụng. Không để hai agent đồng thời chạy formatter, dependency resolver hoặc đổi cùng lockfile.
- Schema thay đổi phải cập nhật fixtures, producer và consumer, ghi khả năng tương thích. Generated files chỉ sửa bằng generator.
- Với workspace dùng chung, tách phạm vi file thật rõ. Dùng worktree/branch riêng khi công cụ hỗ trợ; tách nhánh sau baseline/migration, không dùng `reset --hard`, clean hoặc xóa thay đổi của agent khác để giải conflict.
- A00 tích hợp theo dependency và chạy lại check liên quan; mọi owner cập nhật handoff nếu kết quả tích hợp làm thay đổi interface.

## 9. Các gate nghiệm thu

| Gate | Bằng chứng bắt buộc | Mốc tương ứng |
| --- | --- | --- |
| G0a — Repo/contracts | Baseline commit, migration manifest, UTF-8 ignore đúng, contract fixtures + owner map | Cho phép mở worker |
| G0b — App nền | Build/check đã chọn chạy được; auth bypass/JWT/cache/ngưỡng có regression test; lỗi nền còn lại có ID/owner | R0 |
| G1 — Ingestion/storage | MQTT→Kafka fixture, session recovery, init HDFS/CQL/Redis, persistence/connection smoke | Đầu vào streaming |
| G2 — Pipeline bền | Bronze full provenance, Cassandra logical uniqueness, monotonic latest, watermark/restart tests | R1 |
| G3 — App local | Gateway/auth/API/web, 12 zone/111 streams, 10 card đúng scope, command ACK (legacy regression đã bỏ theo Q5=C) | R2 |
| G4 — Big Data local | Batch/ML artifacts, data quality evaluation, E1–E5, CI và demo từ checkout sạch | R3 |
| G5 — Cloud đã thử | Endpoint/profile cụ thể, fixtures chạy thật qua cloud, connectivity/teardown evidence | R4 / P7 đầy đủ |

Mỗi gate ghi `PASS`, `FAIL` hoặc `NOT_RUN`, commit, lệnh chạy, môi trường, evidence path và issue còn mở. `SKIP` do thiếu dependency không đổi thành `PASS`. Một mục tiêu hiệu năng/ML chưa đạt phải được báo là chưa đạt dù chức năng đã chạy.

### 9.1. Ma trận test tối thiểu

| Nhóm | Case cần chứng minh | Owner |
| --- | --- | --- |
| Contract/catalog | 10 sensor, 111 luồng, scope nhà kính, unit và biên 10/15/35/40°C, 90% humidity/soil, ánh sáng ngày/đêm | A00 + A04 |
| Auth/gateway | Login công khai, route được bảo vệ, token access/refresh, expired, role, prefix boundary và path rewrite | A04 |
| Simulator | Seed/clock tái lập, pump làm flow/moisture/level đổi đúng hướng, duration, dedup và expiry | A02 |
| Delivery | Crash trước/sau ACK, Kafka mất kết nối, bridge restart, full queue và client session | A02 + A07 |
| Streaming | Parse/invalid/duplicate/late/future, watermark, same timestamp khác ID, latest không lùi, raw bronze đủ | A03 |
| Alert | Invalid out_of_range, chuyển mức/phục hồi, silent không có dòng mới, stuck, pump fault theo state | A03 + A07 |
| Core | Core không nạp SDK Firebase/Adafruit, cache freshness, pagination/range, config/schedule persistence | A04 |
| Web | Đổi zone, hủy polling, null/stale/error, water_level chung, command pending/ACK, permission | A05 + A07 |
| Batch | Rerun một ngày, late correction, global dedup, completeness, missing time bins, scope join | A06 |
| ML | Chronological split, purge biên, fit chỉ trên train, baseline, metrics tái lập | A06 |
| Hệ thống | ID reconciliation, restart từng dependency, clean checkout, resource budget | A07 |

E2E chuẩn dùng **1.000 record đầu vào** do fixture builder sinh, kèm manifest phân loại ID: valid, duplicate, invalid, malformed, within-watermark, beyond-watermark và future. Test kiểm tra bronze theo `(topic, partition, offset)`, Cassandra theo tập ID hợp lệ đủ điều kiện stream, Redis theo event mới nhất, DLQ theo loại lỗi, batch theo tập valid unique toàn phần. Không ép Cassandra chứa event quá watermark mà hợp đồng chỉ hứa archive/batch xử lý.

Khởi động test bằng project name/volumes riêng, đưa đèn trạng thái dependency vào log và timeout hữu hạn. Không test trực tiếp trên database/thiết bị của người dùng. Chạy test phù hợp phạm vi thay đổi; chỉ mở rộng khi có dependency hoặc lỗi mới cần chứng minh.

### 9.2. Bộ lệnh đích cần được triển khai

Đây là **interface công cụ dự kiến**, chưa phải lệnh đã tồn tại trong repo:

```bash
make bootstrap                    # tạo env local từ example, không ghi đè env đã có
make doctor                       # runtime/env/ports/disk và dependency đã chọn
make up MODE=bigdata SIZE=demo     # app đầy đủ + pipeline local
make smoke                        # health, auth, một vòng telemetry
make test-unit                    # không gọi dịch vụ ngoài
make test-integration             # stack dữ liệu test riêng
make test-e2e                     # gateway/browser + ID reconciliation
make batch JOB=daily DATE=2026-11-01
make bench EXPERIMENT=E1
make down                         # dừng container, giữ dữ liệu
```

README ghi lệnh Docker/npm/pytest/Go tương đương để dùng được khi thiếu Make. Manifest versions/env examples/Compose command phải trùng nhau. CI chạy các entrypoint này hoặc script được cùng entrypoint gọi, không duy trì một bộ lệnh khác với local.

## 10. Hiệu năng, batch/ML và cách báo cáo

### 10.1. Mục tiêu đo và ngưỡng đạt

- **Demo:** full 3 × 4, khoảng 16,7 msg/s; chạy ổn định tối thiểu 30 phút sau warm-up, không có lag tăng liên tục; báo counts thực khi bật fault injection.
- **Sensor → Redis:** `served_at - event_time` trên sample realtime. **Sensor → browser:** thời điểm browser thực sự hiển thị trừ event time, gồm API/cache/polling; cùng clock hoặc có phương án đồng bộ/đo sai lệch.
- **Mục tiêu tài liệu gốc:** p95 sensor → dashboard ≤10 giây và throughput ≥5.000 msg/s trên máy ghi cấu hình cụ thể. Hai chỉ tiêu đo riêng ở demo và load; không ngầm bảo đảm p95 này dưới mọi mức tải.
- Trigger 5 giây + polling 5 giây chưa tự chứng minh đạt 10 giây; phải đo cả cache/network và điều chỉnh trigger/polling có cấu hình nếu cần. Backfill/late/future không trộn vào mẫu latency realtime; báo riêng.
- Raw retention trên Kafka/bronze phải được định nghĩa bằng dung lượng/disk thực; không coi ước tính 300 byte JSON hoặc 30–50 byte Parquet của bản thiết kế là số đã đo.
- Throughput lấy từ ingress duy nhất và offsets/counts đã xác nhận, không cộng rate sáu query. Stable capacity cần lag không tăng, không chỉ producer báo gửi đủ nhanh.

### 10.2. E1–E5

| Thí nghiệm | Cách thực hiện | Báo cáo |
| --- | --- | --- |
| E1 — Capacity | Tăng 100→500→1.000→2.000→5.000→10.000 msg/s hoặc tới giới hạn; mỗi bậc warm-up rồi đo ít nhất 5 phút; bậc kết luận chạy 10–15 phút | Publish ACK rate, unique ingress, processed, lag slope, CPU/RAM/disk, lỗi; max stable rate |
| E2 — Latency | Trigger 1/5/10 giây; poll interval ghi rõ; một fixture realtime/source/clock như nhau | p50/p95/p99 ingest/processing/Redis/browser, sample count, clock skew |
| E3 — Scale | Workers 1/2/3 và partitions 3/6/12 nếu đủ tài nguyên; dataset/seed/rate được giữ cố định | Throughput/lag/latency kèm tổng cores/RAM; nhiều worker cùng máy chỉ là scale trong tài nguyên host |
| E4 — Storage/query | Cùng tập 1 ngày, cùng count; đo JSON Kafka, Parquet HDFS, Cassandra; query có cùng filter/result | Bytes/record, tổng dung lượng, query p50/p95 và cold/warm cache riêng |
| E5 — Recovery | Tắt stream 2 phút trong lúc producer chạy; khởi động cùng checkpoint; lặp fault bridge/storage trong test riêng | Backlog, catch-up time, missing/duplicate IDs, latest/state sau phục hồi |

Không đổi partition count giữa một bài đo rồi kết luận ordering theo device vẫn như cũ. Load benchmark có `run_id`, dữ liệu/metrics namespace riêng và cleanup theo run; không xóa volume đang dùng để lấy trạng thái sạch. Nếu máy không đạt 5.000 msg/s, báo mức tối đa ổn định, bottleneck và hướng thử tiếp; mục tiêu throughput vẫn là chưa đạt.

### 10.3. ML/anomaly evidence

Mỗi báo cáo ML lưu: dataset source/run ID, time span, counts sau lọc, missingness, split thời gian, horizon, features, seed, model params, metrics baseline và các model, commit/runtime versions. Nêu rõ phần nào là mô phỏng, phần nào từ replay đo thật.

Ground truth không dùng làm feature. Cách match alert với nhãn lỗi phải có tolerance thời gian, xử lý episode và mẫu âm; precision/recall không thể chỉ tính trên các lỗi đã phát hiện. Khi dữ liệu synthetic quá dễ hoặc model thua persistence, báo kết quả thật và phân tích thay vì chọn lại test set để có điểm đẹp.

## 11. Bàn giao, prompt giao việc và quản lý trạng thái

### 11.1. State machine của task

`TODO → READY → IN_PROGRESS → IN_REVIEW → DONE`; có thể chuyển `BLOCKED` kèm dependency/điều kiện mở khóa. Task chỉ `READY` khi có contract/input cần thiết, chỉ `DONE` khi có evidence cho tiêu chí liên quan. Cập nhật ở `docs/agents/task-board.md`; không sửa trạng thái ở nhiều bản sao kế hoạch.

Mỗi worker bàn giao file `docs/agents/<agent-id>-handoff.md`:

```markdown
# Axx — Bàn giao
- Base commit / commit kết quả:
- Task IDs và trạng thái:
- Hành vi đã thực hiện:
- File/phạm vi đã sửa:
- Interface/schema/config đã dùng hoặc đề nghị đổi:
- Lệnh kiểm tra và kết quả thực tế:
- Evidence/artifact paths:
- Migration/rollback nếu có:
- Lỗi còn mở, mức ảnh hưởng và owner tiếp theo:
- Dependency đang chờ và điều kiện tiếp tục:
```

Không đưa token/password hoặc dump database lớn vào handoff. Artifacts lớn ở thư mục ignored hoặc kho artifact được chọn; commit manifest/checksum/report nhỏ để kết quả truy vết được.

### 11.2. Prompt mẫu cho worker

```text
Bạn đảm nhiệm vai trò <Axx> theo docs/PROJECT_UPGRADE_PLAN.md.
Đọc AGENTS.md, các hợp đồng trong packages/contracts và handoff dependency.
Base commit: <sha>. Task được giao: <Axx-yy,...>.
Phạm vi sở hữu: <paths>. Đầu vào đã có: <gate/artifacts>.
Triển khai task tới trạng thái reviewable, chạy kiểm tra phù hợp và ghi evidence.
Không tự đổi contract hoặc sửa file owner khác; đề xuất patch nếu cần phối hợp.
Phân biệt rõ code đã viết, kiểm tra đã chạy, kiểm tra chưa chạy và lỗi còn mở.
Cập nhật docs/agents/<Axx>-handoff.md theo mẫu của kế hoạch.
```

Coordinator nhận prompt: giữ thứ tự gate, theo dõi hợp đồng/ownership, phân phối tối đa ba worker, review diff và tích hợp. Khi có blocker của một task, chuyển slot sang việc độc lập đang READY; không yêu cầu người dùng xác nhận lại những quyết định kỹ thuật thường lệ đã nằm trong phạm vi nâng cấp.

## 12. Rủi ro và những điểm cần chốt khi bắt đầu triển khai

| Điểm cần chốt | Mặc định trong kế hoạch | Khi nào cần thay đổi |
| --- | --- | --- |
| Hạn nộp, ưu tiên demo/báo cáo/cloud | R0→R2 trước, R3 sau, R4 theo mục tiêu nghiệm thu | Có rubric môn học hoặc deadline cụ thể |
| Tài nguyên máy | Đo bằng doctor/idle/demo; cấu hình demo nhỏ để dev | Full stack OOM thì giảm app tùy chọn hoặc chọn hybrid; không bỏ HDFS/Cassandra rồi tuyên bố đúng thiết kế |
| Phiên bản stack | Thử build/spike rồi khóa compatibility matrix | Connector/state API không tương thích |
| Ranh giới lưu bền MQTT | Manual ACK sau Kafka hoặc durable outbox đã thử crash | Client/broker không hỗ trợ behavior cần thiết |
| Stateful Spark | Chốt sau spike, query/checkpoint tách rõ | Phải thêm stage/topic trung gian |
| Auth/AI cũ | Sửa lỗi chạy/tích hợp cần thiết; AI profile optional | Có yêu cầu tính năng auth/LLM mới thì mở task riêng |
| Dữ liệu cũ Firebase/PostgreSQL/MongoDB | Giữ volume/data, không migrate/xóa tự động | Người dùng cần chuyển dữ liệu thật thì lập mapping/backup và kế hoạch riêng |
| ML không thắng baseline | Giữ persistence, báo số thật, tiếp tục task đánh giá | Có dữ liệu/feature tốt hơn đã được kiểm chứng |
| Cloud chưa có tài nguyên | Làm config/checker/test offline, giữ cloud NOT_RUN | Có endpoint/credentials và phạm vi chi phí cụ thể |
| Thiết bị thật chưa có | Simulator là nguồn chính, đánh dấu source rõ | Có hardware thì publish MQTT theo cùng contract; không còn đường Adafruit IO |
| Chế độ legacy Adafruit IO/Firebase | **Đã chốt Q5=C (2026-12-09): xóa hẳn** khỏi core, AI, Compose, scripts và docs. Phần legacy trong A01-02, A04-02/04/07, mục 9 (G3) và R2 không còn hiệu lực | Chỉ mở lại bằng quyết định mới của chủ repo kèm task riêng |

Việc nên bắt đầu khi triển khai là **A00-01 → A00-02 → A00-03**, rồi mở ba nhánh **A01, A02, A04**. Cách này tạo được nền repo và hợp đồng trước, đồng thời sớm có hạ tầng, nguồn dữ liệu và API để các agent sau nối vào.

