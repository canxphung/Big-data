# Hệ thống IoT Big Data cho Nhà kính thông minh — Tài liệu thiết kế & triển khai

Oct 29, 2026 · @Phung Xuong Can

> **Nguồn chuẩn.** Định nghĩa chính xác (catalog, schema JSON, Redis key, CQL, OpenAPI) nằm ở
> [packages/contracts](../../packages/contracts/); khi tài liệu này lệch, contract đúng. Quyết định sau
> bản gốc: [ADR-0001](../adr/0001-layout-and-contracts.md), [ADR-0002](../adr/0002-contract-v1.1.md).
> Layout thư mục hiện tại: [PROJECT_UPGRADE_PLAN.md](../PROJECT_UPGRADE_PLAN.md) mục 4.

## 1. Tổng quan

Hệ thống nhà kính chuyển từ poll Adafruit IO 3 phút/lần sang pipeline dữ liệu luồng: thiết bị (giả lập) → MQTT → Kafka → Spark → HDFS + Cassandra, với 10 loại cảm biến. Toàn bộ hệ thống chạy được cả tự host lẫn trên cloud chỉ bằng đổi cấu hình.

### Hiện trạng

| Thành phần | Công nghệ | Vai trò hiện tại |
| --- | --- | --- |
| API Gateway | Go | Định tuyến `/api/v1/*`, xác thực JWT |
| User & Auth | Node.js, MongoDB | Người dùng, vai trò, quyền |
| Core Operations (`data_processor`) | Python FastAPI, Redis, Firebase | Thu thập cảm biến, điều khiển bơm, lịch tưới |
| AI Service | Python FastAPI, PostgreSQL, OpenAI/Gemini | Khuyến nghị tưới, chatbot |
| Frontend | React 19 + Vite | Dashboard, điều khiển, báo cáo |

Hạn chế so với yêu cầu môn Big Data:

- Dữ liệu lấy bằng HTTP polling Adafruit IO mỗi 180 s, không phải luồng; gói miễn phí Adafruit IO còn bị giới hạn tốc độ.
- 1 nhà kính, 4 cảm biến (light, temperature, humidity, soil\_moisture): khoảng 1.900 bản ghi/ngày.
- Firebase Realtime Database lưu JSON, không phù hợp phân tích khối lượng lớn; Redis chỉ giữ 100 bản ghi gần nhất mỗi cảm biến.
- Chưa có lớp xử lý luồng, kho dữ liệu phân tích hay ML trên dữ liệu lịch sử.
- Chưa có thiết bị thật, nên nguồn dữ liệu phải giả lập (mục 4).

### Mục tiêu

| Mục tiêu | Chỉ tiêu |
| --- | --- |
| Số loại cảm biến | 10 (4 cũ + 6 mới) |
| Quy mô mặc định | 3 nhà kính × 4 zone, khoảng 17 msg/s, khoảng 1,5 triệu bản ghi/ngày |
| Quy mô load test | ≥ 5.000 msg/s trên một máy (đo ở giai đoạn P8) |
| Độ trễ cảm biến → dashboard | p95 ≤ 10 s |
| Lưu trữ | 100% bản ghi thô trên HDFS (Parquet); truy vấn time-series qua Cassandra |
| Phân tích | Thống kê ngày, tương quan, phát hiện bất thường, dự báo độ ẩm đất 30 phút tới |
| Triển khai | Đổi self-host ↔ cloud chỉ bằng file cấu hình |
| Tương thích | Web app cũ giữ nguyên giao diện/API; core chỉ còn đường Big Data (chế độ `DATA_SOURCE=adafruit` đã xóa hẳn theo quyết định Q5=C ngày 2026-12-09) |

### Phạm vi

- **Trong phạm vi:** simulator, ingestion, Spark streaming/batch/ML, HDFS, Cassandra, chế độ bigdata của `data_processor`, trang Big Data trên frontend, các profile triển khai cloud.
- **Ngoài phạm vi đợt này:** AI Service và User & Auth (giữ nguyên), phần cứng thật, bảo mật mức production (TLS nội bộ, ACL Kafka).

## 2. Kiến trúc tổng thể

Hệ thống theo kiến trúc Lambda. Kafka giữ một log bất biến cho mọi bản ghi. **Speed layer** là Spark Structured Streaming, ghi kết quả gần thời gian thực vào Cassandra và Redis. **Batch layer** là Spark batch, đọc lại toàn bộ lịch sử trên HDFS để tính lại chính xác (kể cả dữ liệu đến muộn) và huấn luyện mô hình. **Serving layer** gồm Cassandra, Redis và API của `data_processor`.

&#91;embedded content: kiến trúc hệ thống · 11 thành phần, 1 vòng lệnh\]

Speed layer đi theo cột giữa và phải (Kafka → Spark Streaming → Cassandra, Redis), batch layer ở cột trái đọc lại HDFS. Đường nét đứt là lệnh bơm đi ngược về thiết bị, khép vòng điều khiển.

| Tầng | Thành phần | Công nghệ (self-host) | Vai trò |
| --- | --- | --- | --- |
| 1. Thiết bị | Simulator, Wokwi ESP32 (tùy chọn), replay dataset | Python, paho-mqtt, Arduino | Sinh dữ liệu cảm biến, nhận lệnh bơm |
| 2. Thu nhận | MQTT broker, MQTT ↔ Kafka bridge | Eclipse Mosquitto 2, Python | Giao thức nhẹ cho thiết bị; chuyển dữ liệu vào log phân tán |
| 3. Message log | Kafka | Apache Kafka 3.8 (KRaft) | Đệm, phát lại (replay), tách producer với consumer, song song theo partition |
| 4. Xử lý luồng | Spark Structured Streaming | Apache Spark 3.5 | Validate, loại trùng, gộp theo cửa sổ, cảnh báo, ghi sink |
| 5. Lưu trữ | Data lake, time-series DB, cache | HDFS 3.4, Cassandra 4.1, Redis 7 | Lịch sử đầy đủ, truy vấn theo khóa, giá trị mới nhất |
| 6. Phân tích | Batch analytics, ML | Spark SQL, Spark MLlib | Thống kê, tương quan, bất thường, dự báo |
| 7. Phục vụ & hiển thị | API, web, công cụ giám sát | FastAPI, React, Kafka UI, Spark UI, HDFS UI | Dashboard, điều khiển, quan sát pipeline |

### Vì sao chọn các công nghệ này

- **MQTT trước Kafka:** vi điều khiển yếu và mạng chập chờn cần giao thức nhẹ có QoS và Last Will. Kafka client quá nặng để chạy trên ESP32.
- **Kafka:** throughput cao, giữ log theo retention nên Spark lỗi vẫn đọc lại được. Key = `device_id` giữ thứ tự bản ghi của từng thiết bị.
- **Spark Structured Streaming:** cùng API DataFrame cho stream và batch, có sẵn cửa sổ theo event-time, watermark và checkpoint. MLlib dùng chung cụm.
- **HDFS:** lưu rẻ khối lượng lớn, Parquet nén theo cột, đọc song song cho batch. Spark đọc qua lớp Hadoop FileSystem nên thay bằng S3/GCS khi lên cloud mà không sửa code.
- **Cassandra:** ghi rất nhanh, scale ngang. Mô hình partition theo (thiết bị, ngày) hợp với time-series, có TTL tự xóa dữ liệu cũ.
- **Redis:** trả giá trị mới nhất cho dashboard dưới 1 ms; web app cũ đã dùng sẵn.

## 3. Danh mục cảm biến

Mỗi zone có 9 cảm biến, mỗi nhà kính có thêm 1 cảm biến mực nước bồn. Ở quy mô mặc định (3 nhà kính × 4 zone) có 111 luồng cảm biến, khoảng 17 msg/s và 1,44 triệu bản ghi/ngày.

| sensor\_type | Tên | Đơn vị | Phần cứng tham chiếu | Cấp | Chu kỳ gửi | Khoảng hợp lệ |
| --- | --- | --- | --- | --- | --- | --- |
| temperature | Nhiệt độ không khí | °C | DHT20 | zone | 5 s | −40 – 80 |
| humidity | Độ ẩm không khí | % | DHT20 | zone | 5 s | 0 – 100 |
| light | Cường độ ánh sáng | lux | BH1750 | zone | 5 s | 0 – 65.535 |
| soil\_moisture | Độ ẩm đất | % | Capacitive soil moisture v1.2 | zone | 10 s | 0 – 100 |
| **co2** | Nồng độ CO₂ | ppm | MH-Z19B | zone | 10 s | 0 – 5.000 |
| **soil\_temperature** | Nhiệt độ đất | °C | DS18B20 (đầu dò chống nước) | zone | 30 s | −55 – 125 |
| **soil\_ph** | Độ pH đất | pH | Đầu đo pH đất RS485 | zone | 60 s | 0 – 14 |
| **soil\_ec** | Độ dẫn điện đất (dinh dưỡng) | mS/cm | Đầu đo EC đất RS485 | zone | 60 s | 0 – 20 |
| **water\_level** | Mực nước bồn chứa | % | JSN-SR04T (siêu âm) | nhà kính | 10 s | 0 – 100 |
| **water\_flow** | Lưu lượng nước tưới | L/min | YF-S201 | zone | 2 s | 0 – 30 |

In đậm là 6 cảm biến mới. Bản ghi nằm ngoài *khoảng hợp lệ* bị đánh dấu `invalid`: vẫn lưu ở lớp bronze nhưng không đưa vào thống kê. Khi có phần cứng thật, có thể thay 4 cảm biến đất bằng một đầu đo đất RS485 đa chỉ số (độ ẩm, nhiệt độ, EC, pH).

### Ngưỡng trạng thái

| sensor\_type | Bình thường | Cảnh báo | Nguy hiểm | Ghi chú |
| --- | --- | --- | --- | --- |
| temperature | 15 – 35 °C | 10 – 15 hoặc 35 – 40 | < 10 hoặc > 40 | Giữ như code hiện tại |
| humidity | 40 – 80 % | 30 – 40 hoặc 80 – 90 | < 30 hoặc > 90 | Giữ như code hiện tại |
| light | 200 – 10.000 lux | 50 – 200 hoặc > 10.000 | < 50 | Chỉ xét 07:00–17:00, ban đêm tối là bình thường |
| soil\_moisture | 30 – 80 % | 20 – 30 hoặc 80 – 90 | < 20 hoặc > 90 | Giữ như code hiện tại |
| co2 | 350 – 1.500 ppm | 250 – 350 hoặc 1.500 – 2.500 | < 250 hoặc > 2.500 | Ban ngày đóng kín, quang hợp làm CO₂ tụt |
| soil\_temperature | 15 – 30 °C | 10 – 15 hoặc 30 – 35 | < 10 hoặc > 35 |  |
| soil\_ph | 5,5 – 7,5 | 5,0 – 5,5 hoặc 7,5 – 8,0 | < 5,0 hoặc > 8,0 |  |
| soil\_ec | 0,8 – 3,0 mS/cm | 0,5 – 0,8 hoặc 3,0 – 4,0 | < 0,5 hoặc > 4,0 | EC cao là thừa phân hoặc đất mặn |
| water\_level | > 30 % | 15 – 30 % | < 15 % | Bồn dùng chung cả nhà kính |
| water\_flow | Theo trạng thái bơm | Bơm OFF mà > 0,5 L/min (rò rỉ) | Bơm ON mà < 0,5 L/min quá 30 s (tắc hoặc hết nước) | Rule chéo, không dùng ngưỡng tĩnh |

Ngưỡng là giá trị mặc định cho rau ăn lá và cà chua. Tất cả nằm trong `bigdata/sensor_catalog.json`, nguồn chuẩn duy nhất mà simulator, Spark, `data_processor` và frontend cùng dùng. Frontend hiện đặt tên `moisture`/`soil` và dùng ngưỡng khác backend; sẽ đồng bộ theo catalog (mục 9).

## 4. Giả lập thiết bị khi chưa có phần cứng

Giả lập được, và đủ để làm trọn bài. Pipeline chỉ cần "thiết bị" gửi đúng giao thức MQTT và đúng schema ở mục 5, nên phía sau không phân biệt dữ liệu thật hay giả. Đề xuất kết hợp 3 nguồn: Python simulator làm nguồn chính, replay dataset Intel Lab để có dữ liệu đo thật, và Wokwi ESP32 để demo đường đi của firmware.

| Phương án | Cách làm | Ưu điểm | Nhược điểm | Dùng cho |
| --- | --- | --- | --- | --- |
| Python simulator (tự viết) | Mỗi thiết bị ảo là một task asyncio, gửi MQTT theo chu kỳ ở mục 3 | Quy mô tùy ý đến hàng nghìn msg/s; chủ động chèn lỗi; nhận lệnh bơm (vòng lặp kín) | Dữ liệu sinh từ mô hình, không phải đo thật | Nguồn chính, load test, sinh lịch sử cho ML |
| Replay dataset thật | Đọc file dataset, phát lại vào MQTT hoặc Kafka với tốc độ nhân ×1 đến ×1000 | Dữ liệu đo thật, khối lượng lớn có sẵn | Chỉ có nhiệt độ, độ ẩm, ánh sáng; phải ánh xạ sang schema | Kiểm tra pipeline và tương quan với dữ liệu thật |
| Wokwi ESP32 | Chạy firmware Arduino thật trên ESP32 ảo trong trình duyệt; Wi-Fi ảo `Wokwi-GUEST` ra internet | Chứng minh đường đi firmware → MQTT; dùng lại code khi có phần cứng | Chỉ vài thiết bị; cần broker truy cập được từ internet (profile hybrid) | Demo 1–2 thiết bị "thật" |
| Công cụ bench MQTT (emqtt-bench, MQTTX CLI) | Mở hàng nghìn kết nối gửi payload mẫu | Đo giới hạn broker nhanh | Dữ liệu vô nghĩa | Chỉ benchmark broker |

### Thiết kế simulator

- **Mô hình thiết bị:** `device_id` = `{greenhouse_id}-{zone_id}-{sensor_type}`, ví dụ `gh01-z2-soil_moisture`. Mỗi thiết bị có `seq` tăng dần, pin giảm dần, RSSI dao động và phiên bản firmware, khai báo trong `simulator/config.yaml`.
- **Vi khí hậu chung theo zone:** các cảm biến trong một zone đọc từ cùng một trạng thái, cộng nhiễu đo riêng. Nhờ đó giữa các cảm biến có tương quan thật.
- **Giao thức:** MQTT QoS 1, có Last Will `offline` ở topic status.

| Đại lượng | Quy luật mô phỏng (h = giờ trong ngày) |
| --- | --- |
| light | L = Lmax · max(0, sin(π(h − 6)/12)) · c(t); Lmax ≈ 9.000 lux (có lưới che), c(t) ∈ \[0,4; 1\] là độ che mây, đổi chậm theo random walk |
| temperature | Tiến dần về T\* = Tđêm + (Tngày − Tđêm) · L/Lmax với hằng số thời gian 15 phút; Tđêm ≈ 22 °C, Tngày ≈ 32 °C |
| humidity | Ngược chiều nhiệt độ: RH\* = 85 − 2,5 · (T − 22), tăng thêm khi đang tưới; kẹp trong 20–98 % |
| soil\_moisture | Phương trình bên dưới |
| soil\_temperature | Theo nhiệt độ không khí, trễ khoảng 1 giờ, biên độ khoảng 40% |
| co2 | Ban đêm tăng do hô hấp lên 600–800 ppm; ban ngày giảm tỷ lệ với L, có thể xuống dưới 350 khi đóng kín |
| soil\_ph | Trôi chậm quanh 6,3 ± 0,3; giảm nhẹ sau sự kiện bón phân |
| soil\_ec | Tăng bậc khi bón phân, giảm dần khi tưới (rửa trôi) |
| water\_flow | Khoảng 8 L/min ± nhiễu khi bơm bật, 0 khi tắt |
| water\_level | Giảm theo tổng lưu lượng các zone; tự nạp lại khi còn 10 % (tắt được để demo cảnh báo) |

Độ ẩm đất θ giảm theo bốc thoát hơi (phụ thuộc nhiệt độ và ánh sáng) và tăng khi bơm chạy:

```latex
\theta_{t+\Delta t} = \theta_t - k_{ET}\,\big(1 + 0.04\,(T_t - 25)\big)\,\frac{L_t}{L_{max}}\,\Delta t + r_{pump}\,\mathbb{1}[\text{pump on}]\,\Delta t + \varepsilon_t
```

Giá trị khởi điểm: k\_ET ≈ 1,5 %/giờ, r\_pump ≈ 1,5 %/phút (tưới 10 phút tăng khoảng 15 %), ε là nhiễu Gauss σ = 0,3 %. Các hệ số sẽ hiệu chỉnh khi chạy thử để đường cong trông hợp lý.

**Vòng lặp kín:** `data_processor` gửi lệnh vào Kafka `iot.actuator.commands`. Bridge chuyển lệnh xuống MQTT `greenhouse/{gh}/{zone}/cmd/pump`, simulator bật bơm cho zone đó, và `water_flow` tăng, `soil_moisture` tăng, `water_level` giảm. Simulator báo trạng thái bơm lên `greenhouse/{gh}/{zone}/actuator/pump/state`. Zone chính `gh01/z1` do web app điều khiển. Các zone còn lại dùng bộ điều khiển cục bộ có trễ: bật khi dưới 30 %, tắt khi trên 60 %.

### Chèn lỗi (fault injection)

| Loại lỗi | Mô tả | Tần suất mặc định | Pipeline phải xử lý |
| --- | --- | --- | --- |
| spike | Giá trị nhảy ±5σ trong 1 bản ghi | 0,1 % bản ghi | Kiểm tra khoảng hợp lệ, z-score, rồi cảnh báo hoặc đánh dấu |
| stuck | Giá trị đứng yên 10 phút | 1 lần/ngày/zone | Rule "độ lệch chuẩn = 0 trong 10 phút" báo cảm biến hỏng |
| dropout | Thiết bị im lặng 2–5 phút | 1 lần/ngày/zone | Số bản ghi trong cửa sổ thấp báo mất kết nối, giảm completeness |
| duplicate | Gửi lại nguyên bản tin (cùng `device_id`, `boot_id`, `message_id`) | 0,5 % bản ghi | Loại trùng theo ba trường đó trong watermark |
| late | `event_time` trễ 30 s – 5 phút, đến sai thứ tự | 1 % bản ghi | Trễ ≤ 2 phút vẫn được gộp; trễ hơn chỉ vào bronze, batch tính lại |
| malformed | JSON hỏng, thiếu trường, sai đơn vị | 0,05 % bản ghi | Đẩy sang `iot.sensor.deadletter` |
| pump\_fault | Bơm bật nhưng lưu lượng = 0 | Theo kịch bản demo | Rule chéo bơm–lưu lượng báo nguy hiểm |

Đã chạy ([ADR-0008](../adr/0008-simulator-fault-injection.md)): tỷ lệ như bảng; stuck mặc định 15 phút để luật cửa sổ 10 phút thấy được; malformed nằm trong bronze kèm `error_reason` (chưa có topic deadletter riêng); thêm lỗi `leak`; chèn bằng lệnh MQTT `sim/fault/inject`. Mọi lỗi được chèn đều ghi vào topic `iot.sim.ground_truth`. Đây là nhãn đúng để đo precision/recall của cảnh báo và phát hiện bất thường (mục 8).

### Quy mô và chế độ thời gian

| Profile | Nhà kính × zone | Hệ số tốc độ gửi | Ước tính | Dùng cho |
| --- | --- | --- | --- | --- |
| demo | 3 × 4 | ×1 | ≈ 17 msg/s, 1,44 triệu bản ghi/ngày | Phát triển, demo |
| medium | 10 × 8 | ×5 | ≈ 550 msg/s | Kiểm thử tích hợp |
| load | 50 × 10 | ×10 | ≈ 6.900 msg/s | Load test ngắn 10–15 phút |

- **Realtime:** `event_time` là giờ thật.
- **Backfill:** `simulator/backfill.py` sinh N ngày lịch sử với `event_time` trong quá khứ và ghi thẳng vào Kafka (bỏ qua MQTT cho nhanh). 30 ngày ở profile demo là khoảng 43 triệu bản ghi, đủ cho batch và ML (mô hình cần ít nhất 14 ngày).

  Đã chạy ([ADR-0011](../adr/0011-backfill.md)):
  - Bên sinh là `greenhouse_sim/backfill.py`; `mqtt_bridge.backfill` ghi vào topic riêng `backfill.<run_id>.*` (không vào `iot.sensor.raw`), kèm manifest.
  - Job Spark `backfill_ingest.py` nạp vào `/iot/backfills/<run_id>/` rồi đối chiếu số lượng.
  - Lượt 14 ngày ở profile demo: 20,25 triệu bản, sinh 11,5 phút, nạp 11,7 phút.

### Replay dataset Intel Berkeley Lab

- [Intel Berkeley Research Lab dataset](http://db.csail.mit.edu/labdata/labdata.html) gồm 54 cảm biến Mica2Dot đo từ 28/02 đến 05/04/2004, khoảng 2,3 triệu bản ghi. Các cột gồm nhiệt độ, độ ẩm, ánh sáng và điện áp. File gzip nặng 34 MB, giải nén ra 150 MB.
- `ingestion/replay_dataset.py` ánh xạ mỗi mote thành một zone (`greenhouse_id = lab`, `zone_id = m{moteid}`) và điện áp thành `battery`. Script phát lại theo thứ tự thời gian với tốc độ nhân cấu hình được.
- Dữ liệu đo thật có nhiễu và mất mẫu, nên đây là phép thử tốt cho khâu validate và phân tích tương quan.

### Wokwi ESP32 (demo firmware)

- **Mạch ảo:** ESP32 + DHT22 (nhiệt độ, độ ẩm) + quang trở (ánh sáng) + DS18B20 (nhiệt độ đất) + HC-SR04 (mực nước) + biến trở giả lập độ ẩm đất, pH, EC, CO₂.
- **Firmware:** Arduino dùng thư viện PubSubClient, gửi đúng schema mục 5. Firmware nhận lệnh `cmd/pump` và bật LED thay cho relay bơm.
- **Kết nối:** Wokwi ra internet qua Wi-Fi ảo nên cần broker công khai. Dùng profile hybrid với HiveMQ Cloud (TLS cổng 8883), xem mục 10.
- **Mã nguồn:** đặt ở `bigdata/firmware/wokwi-esp32/`. Khi có ESP32 thật chỉ cần đổi thông tin Wi-Fi rồi nạp.

### Khi có thiết bị thật

- ESP32 hoặc Yolo:Bit dùng cùng firmware với Wokwi, đổi địa chỉ broker.
- Thiết bị thật publish MQTT theo topic và schema chuẩn ở mục 5. Không còn đường nhận dữ liệu từ Adafruit IO.

## 5. Thu nhận dữ liệu

Thiết bị gửi MQTT QoS 1 theo cây topic phân cấp. Bridge bọc nguyên bản tin trong envelope `raw_envelope.v1` rồi ghi Kafka `iot.sensor.raw` với key = `device_id`, nên mọi bản ghi của một thiết bị luôn vào cùng partition và giữ đúng thứ tự.

### Cây topic MQTT

| Hướng | Topic | Payload | Ghi chú |
| --- | --- | --- | --- |
| Lên: cảm biến | `greenhouse/{gh}/{zone}/sensor/{sensor_type}` | 1 bản ghi theo schema bên dưới | QoS 1 |
| Lên: trạng thái thiết bị | `greenhouse/{gh}/{zone}/status` | `online` / `offline` | Last Will, retained |
| Lên: trạng thái bơm | `greenhouse/{gh}/{zone}/actuator/pump/state` | `pump_state.v1`, chỉ `on`/`off` | Retained |
| Lên: kết quả lệnh | `greenhouse/{gh}/{zone}/actuator/pump/result` | `pump_command_result.v1` | QoS 1, không retained |
| Xuống: lệnh bơm | `greenhouse/{gh}/{zone}/cmd/pump` | `pump_command.v1` | QoS 1, không retained |

`water_level` (scope nhà kính) dùng `_greenhouse` ở vị trí zone; cách biểu diễn ở từng lớp xem ADR-0002 mục 6.
Bridge dùng một subscriber bền vững `greenhouse/+/+/sensor/+`; shared subscription chỉ bật sau khi kiểm chứng broker giữ tin khi mọi bridge cùng offline (kế hoạch mục 5.4).

### Schema bản ghi cảm biến (phiên bản 1)

Định nghĩa: [`sensor_event.v1`](../../packages/contracts/schemas/sensor_event.v1.schema.json), fixture ở `packages/contracts/fixtures/sensor_events.json`.

- Bắt buộc: `schema_version`, `message_id` (ổn định qua retry; khóa loại trùng là `(device_id, boot_id, message_id)`), `device_id` (`{gh}-{zone}-{sensor_type}`, scope nhà kính là `{gh}-{sensor_type}`; không khớp các trường kia hoặc MQTT topic thì `identity_mismatch`), `greenhouse_id`, `zone_id` (null khi scope nhà kính), `scope`, `sensor_type`, `value`, `unit` (khớp catalog), `event_time` (ISO-8601 có timezone), `seq` (tăng dần trong `(device_id, boot_id)`), `boot_id`.
- Tùy chọn: `dataset_id`, `battery`, `rssi`, `fw`, `source` (`simulator | replay | wokwi | device`).
- `ingest_time` không nằm trong payload: bridge ghi vào envelope, không tin giá trị do thiết bị gửi.

### MQTT ↔ Kafka bridge

- **Uplink:** nhận MQTT, bọc nguyên byte payload trong [`raw_envelope.v1`](../../packages/contracts/schemas/raw_envelope.v1.schema.json) (thêm `ingest_time`, `ingest_channel`, topic, thông tin parse tối thiểu), ghi Kafka với key = `device_id`; payload hỏng thì key suy từ topic. Bridge không validate nghiệp vụ; Spark làm việc đó.
- **Producer:** `confluent-kafka`, `acks=all`, `enable.idempotence=true`, `linger.ms=20`, `compression.type=zstd`, `message.timeout.ms=0`.
- **Ngữ nghĩa giao nhận:** at-least-once. MQTT v5 session bền (`clean_start=False` + session expiry), manual ACK: PUBACK chỉ gửi sau khi Kafka xác nhận (ADR-0002). Có thể trùng; Spark loại trùng theo `(device_id, boot_id, message_id)`. Chi tiết và giới hạn: [bigdata/ingestion/README.md](../../bigdata/ingestion/README.md).
- **Downlink:** đọc `iot.actuator.commands` rồi publish MQTT `cmd/pump`; `…/pump/state` → `iot.actuator.state`, `…/pump/result` → `iot.actuator.results`.
- **Backfill và replay** ghi thẳng vào Kafka với cùng envelope, `ingest_channel = replay | backfill`.

### Kafka topics

| Topic | Partitions | Key | Retention | Ghi bởi → Đọc bởi | Nội dung |
| --- | --- | --- | --- | --- | --- |
| iot.sensor.raw | 6 | device\_id | 7 ngày | bridge, backfill, replay → Spark | Envelope `raw_envelope.v1` chứa bản ghi cảm biến |
| iot.sensor.deadletter | 1 | — | 14 ngày | Spark → người vận hành | Bản ghi lỗi kèm `error_reason` |
| iot.alerts | 3 | greenhouse\_id | 7 ngày | Spark → data\_processor | Cảnh báo |
| iot.actuator.commands | 3 | `{gh}-{zone}` | 1 ngày | data\_processor → bridge | Lệnh bơm (`pump_command.v1` nguyên văn) |
| iot.actuator.state | 3 | `{gh}-{zone}` | compacted | bridge → Spark, data\_processor | Trạng thái bơm mới nhất mỗi zone (`on`/`off`) |
| iot.actuator.results | 3 | `{gh}-{zone}` | 7 ngày | bridge → data\_processor | Kết quả xử lý lệnh (`pump_command_result.v1`) |
| iot.irrigation.events | 1 | `{gh}-{zone}` | 30 ngày | data\_processor → Spark | Sự kiện tưới: bắt đầu, kết thúc, lượng nước |
| iot.sim.ground\_truth | 1 | device\_id | 30 ngày | simulator → Spark batch | Nhãn các lỗi đã chèn |

- **Replication factor** = 1 khi self-host một broker, = 3 trên cloud.
- **6 partition** cho topic chính bằng số core Spark dự kiến dành cho stream, mỗi partition là một task. Khi scale thì tăng partition, nhưng việc này làm đổi ánh xạ key → partition.
- **Log compaction** cho `iot.actuator.state`: Kafka chỉ giữ bản ghi mới nhất mỗi key, nên topic hoạt động như một bảng trạng thái.
- **Dung lượng:** khoảng 300 byte/bản ghi JSON trước nén, tức khoảng 430 MB/ngày ở profile demo và khoảng 3 GB cho 7 ngày retention.

## 6. Xử lý luồng với Spark Structured Streaming

Một ứng dụng `spark/streaming/stream_processor.py` đọc `iot.sensor.raw` và chạy 6 streaming query song song, phần lớn với micro-batch 5 giây. Checkpoint nằm trên HDFS, nên khi khởi động lại ứng dụng đọc tiếp từ offset cũ, không mất dữ liệu và không tạo bản ghi trùng ở các sink.

### Các bước xử lý chung

1. **Đọc Kafka** với `maxOffsetsPerTrigger` để giới hạn kích thước batch khi đang bắt kịp backlog.
2. **Parse JSON** theo schema cố định (`from_json`). Bản ghi không parse được hoặc thiếu trường bắt buộc đi vào `iot.sensor.deadletter` kèm `error_reason`.
3. **Validate:** `sensor_type` phải có trong catalog, `value` nằm trong khoảng hợp lệ, `event_time` không vượt quá hiện tại 1 phút. Sai thì gắn `quality = invalid`: vẫn lưu bronze, không đưa vào tổng hợp.
4. **Enrich:** broadcast join với catalog để lấy ngưỡng và tính `status` (normal / warning / critical). Tính thêm `latency_ms = ingest_time − event_time`, `date` và `hour`.
5. **Loại trùng:** `withWatermark("event_time", "2 minutes").dropDuplicatesWithinWatermark(["event_key"])` (có từ Spark 3.5); `event_key` gói `(device_id, boot_id, message_id)`.
6. **Tỏa ra 6 query** ở bảng dưới.

```python
raw = (spark.readStream.format("kafka")
       .options(**kafka_options())          # đọc từ biến môi trường: self-host hoặc cloud
       .option("subscribe", "iot.sensor.raw")
       .option("startingOffsets", "earliest")
       .option("maxOffsetsPerTrigger", 200_000)
       .load())

clean = (validated.filter("quality = 'valid'")
         .withWatermark("event_time", "2 minutes")
         .dropDuplicatesWithinWatermark(["event_key"]))

agg_1m = (clean.groupBy(F.window("event_time", "1 minute"),
                        "greenhouse_id", "zone_id", "sensor_type")
          .agg(F.avg("value").alias("avg_value"), F.min("value").alias("min_value"),
               F.max("value").alias("max_value"), F.stddev("value").alias("stddev_value"),
               F.count("*").alias("count")))
```

### Các streaming query

| Query | Đầu vào | Xử lý | Output mode, trigger | Sink |
| --- | --- | --- | --- | --- |
| Q1 Bronze | Mọi Kafka record (cả hỏng, invalid, trùng), kèm offset và nguyên byte | Không gộp | append, 60 s, ứng dụng Spark riêng `spark_bronze` | HDFS Parquet `/iot/bronze/sensor_readings`, partition `date`, `sensor_type` (đã chạy, [ADR-0006](../adr/0006-hdfs-lake-and-q1-bronze.md)) |
| Q2 Raw time-series | Clean | Không gộp | append, 5 s, `foreachBatch` | Cassandra `sensor_readings` (TTL 30 ngày) (đã chạy, [bigdata/spark](../../bigdata/spark/README.md)) |
| Q3 Aggregate 1 phút | Clean | Cửa sổ tumbling 1 phút theo gh, zone, sensor: avg, min, max, stddev, count | **append** (ADR-0004: dedup + aggregate chỉ nối được ở append), 5 s, `foreachBatch` | Cassandra `sensor_agg_1m`, chỉ cửa sổ đã chốt (đã chạy) |
| Q4 Alerts | Bản ghi (cả invalid) + stream `iot.actuator.state` | Rule ở bảng dưới, `applyInPandasWithState` theo thiết bị, chỉ phát khi trạng thái đổi (ADR-0004) | append, 5 s | Kafka `iot.alerts` (alert.v1) + Cassandra `alerts` (đã chạy) |
| Q5 Serving | Clean | Bản ghi mới nhất mỗi (gh, zone, sensor) trong batch, dùng `max_by` theo `(event_time, seq)`; Lua chỉ ghi khi mới hơn | update, 5 s, `foreachBatch` | Redis hash `gh:{gh}:z:{zone}:latest:{sensor_type}` (đã chạy, [bigdata/spark](../../bigdata/spark/README.md)) |
| Q6 Archive events | `iot.sim.ground_truth`; lệnh bơm, kết quả, trạng thái bơm (`iot.actuator.*`) | Parse, không gộp, giữ cả bản hỏng | append, 5 phút, trong `spark_bronze` | HDFS `/iot/bronze/ground_truth`, `/iot/bronze/irrigation_events` (đã chạy, [ADR-0009](../adr/0009-q6-archive.md); `iot.irrigation.events` chưa có nguồn) |

Speed layer không tính lại bản ghi trễ quá watermark. Batch job B0 (mục 8) đọc toàn bộ bronze và tính lại chính xác, đây là điểm bù trừ giữa hai layer của kiến trúc Lambda.

### Rule cảnh báo

| Rule | Điều kiện | Mức | Cách tính |
| --- | --- | --- | --- |
| threshold | `status` chuyển sang warning hoặc critical theo ngưỡng mục 3 | warning / critical | Từng bản ghi |
| out\_of\_range | Giá trị ngoài khoảng hợp lệ (nghi cảm biến lỗi) | warning | Từng bản ghi |
| stuck\_sensor | ≥ 10 bản ghi và độ lệch chuẩn = 0 trong cửa sổ trượt 10 phút | warning | Cửa sổ |
| device\_silent | Không nhận bản ghi nào quá 3 lần chu kỳ gửi | warning | Timeout của trạng thái |
| pump\_no\_flow | Bơm ON và trung bình `water_flow` 1 phút < 0,5 L/min | critical | Join với `iot.actuator.state` |
| leak | Bơm OFF và trung bình `water_flow` 1 phút > 0,5 L/min | warning | Join với `iot.actuator.state` |

- **Chống spam:** `applyInPandasWithState` giữ mức cảnh báo gần nhất theo `(device_id, rule)` và chỉ phát khi mức đổi. Timeout của chính trạng thái này phát hiện `device_silent`, vì một cửa sổ không có bản ghi nào thì sẽ không sinh ra dòng nào để so.
- **Trạng thái bơm:** trong `foreachBatch`, Spark đọc topic compacted `iot.actuator.state` dạng batch thành bảng trạng thái mới nhất, rồi join với aggregate lưu lượng 1 phút.
- **alert\_id** là hash xác định của `(device_id, rule, thời điểm bắt đầu)`, nên ghi lại nhiều lần vẫn ra cùng một cảnh báo.

### Độ tin cậy

- **Kafka source + checkpoint:** mỗi offset được xử lý đúng một lần phía Spark. Mỗi query có checkpoint riêng `/iot/checkpoints/{query}`.
- **File sink (bronze):** exactly-once nhờ metadata log `_spark_metadata`.
- **foreachBatch (Cassandra, Redis):** bản chất at-least-once, nhưng ghi idempotent (upsert theo primary key) nên kết quả cuối không trùng.
- **Kafka sink (alerts):** at-least-once; phía đọc loại trùng theo `alert_id`.

### Tham số vận hành

| Tham số | Giá trị | Lý do |
| --- | --- | --- |
| Trigger Q2–Q5 | 5 s | Cân bằng độ trễ với chi phí mỗi micro-batch |
| Trigger Q1, Q6 | 60 s | Giảm số file nhỏ trên HDFS |
| Watermark | 2 phút | Nhận bản ghi trễ ≤ 2 phút, giới hạn bộ nhớ state |
| `maxOffsetsPerTrigger` | 200.000 | Tránh batch quá lớn khi bắt kịp backlog |
| `spark.sql.shuffle.partitions` | 12 (mặc định 200) | Mỗi batch nhỏ; 200 task gây tốn chi phí lập lịch |
| State store | RocksDB | State lớn khi nhiều thiết bị, không chiếm heap JVM |
| Tài nguyên (self-host) | 2 executor × 2 core × 1 GB | Vừa máy 15 GB RAM |

**Giám sát:** `StreamingQueryListener` (PySpark ≥ 3.4) đẩy `inputRowsPerSecond`, `processedRowsPerSecond`, thời gian batch và số bản ghi bị watermark loại vào Redis `iot:pipeline:metrics`. Trang Big Data trên web đọc chỉ số này.

## 7. Thiết kế lưu trữ

Dữ liệu nằm ở 3 kho, chia theo tần suất truy cập. Redis giữ giá trị mới nhất (đọc theo giây). Cassandra giữ time-series vài ngày đến vài tháng, truy vấn theo khóa. HDFS giữ toàn bộ lịch sử cho phân tích batch.

### HDFS data lake (kiến trúc medallion)

```
/iot
├── bronze/
│   ├── sensor_readings/date=2026-10-29/sensor_type=soil_moisture/part-*.parquet
│   ├── irrigation_events/date=…/
│   └── ground_truth/date=…/
├── silver/
│   └── sensor_readings/date=…/greenhouse_id=…/
├── gold/
│   ├── daily_stats/  hourly_features/  features_5m/
│   ├── correlation/  anomalies/  anomaly_evaluation/  _reports/b2/
├── models/soil_moisture/{version}/   (Pipeline LR/RF/GBT, predictions/, report.json)
└── checkpoints/{query}/
```

| Lớp | Nội dung | Partition | Ghi bởi | Giữ |
| --- | --- | --- | --- | --- |
| bronze | Bản ghi thô, kể cả invalid và trùng | `date`, `sensor_type` | Q1, Q6 (streaming) | 1 năm |
| silver | Đã loại trùng toàn phần, bỏ invalid, gộp file khoảng 128 MB | `date`, `greenhouse_id` | B0 (batch) | Vĩnh viễn |
| gold | Bảng phân tích và feature cho ML | Theo từng bảng | B1–B3 (batch) | Vĩnh viễn |

- **Định dạng:** Parquet nén snappy. Partition theo `date` giúp batch chỉ đọc đúng ngày cần (partition pruning).
- **Replication:** `dfs.replication = 1` khi chạy 1 datanode trên laptop, = 3 trên cụm thật.
- **File nhỏ:** micro-batch sinh nhiều file nhỏ làm NameNode nặng. Giảm bằng trigger bronze 60 s và job B0 gộp file hằng ngày.
- **Dung lượng ước tính:** khoảng 30–50 byte/bản ghi sau nén Parquet, tức khoảng 60 MB/ngày ở profile demo. Số thật sẽ đo ở giai đoạn P3.

### Cassandra (keyspace `iot`)

Thiết kế theo truy vấn (query-first): mỗi bảng phục vụ một kiểu câu hỏi và chấp nhận lặp dữ liệu. Partition key luôn kèm `day` để mỗi partition không phình vô hạn theo thời gian.

Định nghĩa: [packages/contracts/cql/schema.cql](../../packages/contracts/cql/schema.cql), gồm 5 bảng: `sensor_readings`, `sensor_agg_1m`, `alerts`, `sensor_daily_stats`, `soil_moisture_forecast`. Điểm chính:

- `sensor_readings`: partition `(greenhouse_id, zone_id, sensor_type, day)`, clustering `(event_time DESC, message_id)`. Có `message_id` trong khóa nên ghi lại cùng bản tin cho cùng kết quả, và hai sự kiện cùng millisecond không đè nhau. TTL 30 ngày, TimeWindowCompactionStrategy theo ngày.
- `sensor_agg_1m`: partition `(greenhouse_id, sensor_type, day)`, clustering `(window_start, zone_id)`, TTL 90 ngày.
- Cảm biến scope nhà kính dùng `zone_id = '_greenhouse'` ở mọi bảng (ADR-0002).

| Câu hỏi của dashboard | Bảng | Điều kiện truy vấn |
| --- | --- | --- |
| Biểu đồ một cảm biến của một zone hôm nay | sensor\_readings | `greenhouse_id, zone_id, sensor_type, day` (+ khoảng `event_time`) |
| So sánh các zone theo từng phút | sensor\_agg\_1m | `greenhouse_id, sensor_type, day AND window_start > ?` |
| Cảnh báo hôm nay của một nhà kính | alerts | `greenhouse_id, day` |
| Báo cáo 30 ngày | sensor\_daily\_stats | `greenhouse_id, sensor_type AND day >= ?` |
| Dự báo độ ẩm đất mới nhất | soil\_moisture\_forecast | `greenhouse_id, zone_id LIMIT 1` |

**Kích thước partition.** Một partition `sensor_readings` là 1 loại cảm biến × 1 zone × 1 ngày. Với chu kỳ 5 s đó là 17.280 dòng, khoảng 1–2 MB. Ở hệ số ×10 của profile load là 172.800 dòng, khoảng 10–20 MB, vẫn dưới ngưỡng 100 MB thường khuyến nghị. Nếu vượt thì thêm bucket theo giờ vào partition key.

**Compaction.** `TimeWindowCompactionStrategy` gộp SSTable theo ngày, hợp với dữ liệu ghi theo thời gian và hết hạn bằng TTL: cả SSTable hết hạn được xóa một lần.

### Redis (serving layer)

Định nghĩa: [packages/contracts/redis_keys.json](../../packages/contracts/redis_keys.json).

| Khóa | Kiểu | Nội dung | Ghi bởi |
| --- | --- | --- | --- |
| `gh:{gh}:z:{zone}:latest:{sensor_type}` | hash | `event_time`, `value`, `unit`, `status`, `quality`, `source`, `message_id`, `seq`, `boot_id`, `served_at` | Q5 |
| `gh:{gh}:water_level:latest` | hash | Như trên, scope nhà kính | Q5 |
| `gh:{gh}:active_zones` | set | Zone đã gửi dữ liệu | Q5 |
| `gh:{gh}:z:{zone}:actuator:pump:state` | hash | Trạng thái bơm `on`/`off` do thiết bị xác nhận | consumer `iot.actuator.state` |
| `cmd:{command_id}` | hash | Vòng đời lệnh `pending → applied/rejected/expired/failed`, TTL 1 ngày | data\_processor |
| `pipeline:metrics:latest` | hash | Tốc độ vào/xử lý, độ trễ p95, lag | StreamingQueryListener |

Key latest không có TTL. Mỗi cảm biến có độ mới riêng (`stale_after_s = max(3 × period_s, 15 s)` trong catalog), nên client tự đánh dấu dữ liệu cũ khi pipeline dừng thay vì hiển thị số đứng yên; TTL chung cho cả hash không phân biệt được cảm biến 2 s với cảm biến 60 s.

## 8. Phân tích batch và Machine Learning

Có 4 job batch chạy bằng `spark-submit`, đọc HDFS bronze/silver và ghi kết quả vào HDFS gold cùng Cassandra. Mặc định lập lịch bằng `scripts/run_batch.sh` gọi từ cron; có thể thay bằng Airflow sau mà không sửa job.

| Job | Lịch chạy | Đầu vào | Đầu ra | Kỹ thuật Spark |
| --- | --- | --- | --- | --- |
| B0 `compact_and_clean.py` | Mỗi 15 phút trước B1, xét lại 3 ngày gần nhất, bỏ qua ngày bronze không đổi | bronze ngày D | silver/sensor\_readings | Loại trùng toàn phần theo `(device_id, boot_id, message_id)`, bỏ invalid, `repartition` gộp file (đã chạy, [ADR-0007](../adr/0007-b0-silver-and-b1-source.md)) |
| B1 `daily_stats.py` | Hôm nay mỗi 15 phút (số tạm), chốt hôm qua sau 00:10 | silver ngày D | Cassandra `sensor_daily_stats` (chưa ghi gold) | `groupBy`, `percentile_approx`, % thời gian trong ngưỡng, completeness (đã chạy, ADR-0005, ADR-0007) |
| B2 `correlation_anomaly.py` | 01:00 hằng ngày, cho hôm qua | silver 7 ngày gần nhất | gold/hourly\_features, gold/correlation, gold/anomalies, gold/anomaly\_evaluation | Pivot dài → rộng, `corr` theo cặp, `KMeans`, z-score theo window function (đã chạy, [ADR-0010](../adr/0010-b2-correlation-anomaly.md)) |
| B3 `train_soil_moisture.py` | Thủ công (`make b3`), hằng tuần sau A06-07 | silver ≥ 14 ngày (backfill) | gold/features\_5m, models/soil\_moisture/{version}: 3 Pipeline, dự báo trên test, báo cáo | MLlib Pipeline: `Imputer`, `VectorAssembler`, `StandardScaler`, `LinearRegression`/`RandomForestRegressor`/`GBTRegressor`; chọn tham số trên validation theo ngày (đã chạy, [ADR-0012](../adr/0012-b3-soil-moisture-forecast.md)) |

**Completeness** = số bản ghi thực nhận / số bản ghi kỳ vọng theo chu kỳ gửi ở mục 3. Chỉ số này cho thấy ảnh hưởng của lỗi dropout.

### B2: tương quan và phát hiện bất thường

- **Ma trận tương quan:** pivot dữ liệu theo giờ thành bảng rộng 10 cột mỗi zone, rồi tính Pearson 10 × 10. Quan hệ kỳ vọng: ánh sáng ↔ nhiệt độ dương, nhiệt độ ↔ độ ẩm không khí âm, ánh sáng ↔ CO₂ âm. Với dữ liệu giả lập, ma trận phản ánh mô hình; chạy lại trên dataset Intel Lab để có kết quả trên dữ liệu đo thật.
- **Bất thường theo điểm:** z-score của từng giá trị so với trung bình và độ lệch chuẩn trượt 1 giờ cùng thiết bị; |z| > 4 là bất thường.
- **Bất thường theo trạng thái zone:** chuẩn hóa vector đặc trưng theo giờ mỗi zone, phân cụm KMeans (k chọn bằng silhouette trong 4–8). Điểm có khoảng cách tới tâm cụm lớn hơn phân vị 99 là bất thường.
- **Đánh giá:** so với nhãn trong `bronze/ground_truth` (mục 4) để tính precision, recall và F1 cho cả rule cảnh báo realtime lẫn hai phương pháp trên.

Đã chạy ([ADR-0010](../adr/0010-b2-correlation-anomaly.md)), có điều chỉnh sau khi đo trên dữ liệu thật:

- **Z-score so với trung bình 1 giờ** đánh dấu cả lúc bơm bật/tắt, lúc đang tưới và lúc mây đổi ánh sáng (precision với spike khoảng 0,28). Cách chính là `zscore_local`: so với hai bản kề, chia cho độ lệch chuẩn của sai phân trong 1 giờ trước (precision 0,88, recall 0,99). Cách cũ giữ làm mốc.
- **Tương quan** tính theo cặp trên các giờ có cả hai giá trị, không dùng `Correlation` của MLlib (cần dòng đủ mọi cột).
- **KMeans:** cụm quá nhỏ không làm chuẩn. Theo giờ, KMeans chưa bắt được lỗi 3–15 phút; các lỗi này do luật realtime bắt.

### B3: dự báo độ ẩm đất 30 phút tới

Mục tiêu là dự báo `soil_moisture` của mỗi zone sau 30 phút, để hệ thống tưới bật bơm trước khi đất xuống dưới 30 %.

1. **Chuẩn bị dữ liệu:** resample silver theo 5 phút mỗi zone, pivot thành 10 cột, lưu `gold/features_5m`.
2. **Nhãn:** `label = lead(soil_moisture, 6)` theo window mỗi zone sắp xếp thời gian (6 bước × 5 phút = 30 phút).
3. **Đặc trưng:**
   - Độ ẩm đất hiện tại, lag 5/15/30 phút và độ dốc 30 phút.
   - temperature, humidity, light, co2, soil\_temperature, soil\_ec.
   - `hour_sin`, `hour_cos` cho chu kỳ ngày.
   - Tỷ lệ thời gian bơm chạy trong 30 phút (từ `water_flow` > 0,5) và số phút kể từ lần tưới gần nhất.
4. **Chia tập theo thời gian:** 80 % số ngày đầu để train, 20 % cuối để test. Không xáo trộn ngẫu nhiên vì sẽ làm lộ thông tin tương lai vào tập train.
5. **Mô hình so sánh:** baseline giữ nguyên giá trị hiện tại (persistence), LinearRegression, RandomForestRegressor, GBTRegressor.
6. **Chỉ số báo cáo:** RMSE, MAE, R² trên tập test và mức cải thiện so với baseline, kèm feature importance của GBT.
7. **Lưu model** lên HDFS theo phiên bản. Phần mở rộng: stream processor nạp model, dự báo mỗi 5 phút rồi ghi `soil_moisture_forecast` để `data_processor` dùng khi ra quyết định tưới.

Đã chạy ([ADR-0012](../adr/0012-b3-soil-moisture-forecast.md)), có điều chỉnh:

- **Nhãn theo thời gian:** nhãn là bin bắt đầu đúng 30 phút sau, lấy bằng khung `rangeBetween` trên giây của bin.
  `lead(6)` lấy nhầm bin khi thiếu bin ở giữa.
- **Chia tập:** train/validation/test theo ngày (test 20 % số ngày cuối, validation 15 %), purge 3 giờ trước và
  35 phút sau mỗi dòng ở biên tập. Không dùng `TrainValidationSplit` vì nó chia ngẫu nhiên.
- **Model học mức thay đổi 30 phút**, rồi cộng lại giá trị hiện tại. Học thẳng mức độ ẩm thì cây hồi quy sai hơn
  persistence lúc không tưới.
- **Đặc trưng:** thêm tỷ lệ bơm trong bin 5 phút hiện tại; bỏ `water_level`, `soil_ph`.
- **Kết quả:** trên dữ liệu giả lập, RF và GBT có RMSE thấp hơn persistence khoảng một nửa. Phần lớn chênh lệch nằm ở
  khoảng 2 % thời gian quanh lúc tưới; xem ADR-0012 về RMSE/MAE tách theo nhóm.

Dữ liệu huấn luyện lấy từ chế độ backfill của simulator (30 ngày, khoảng 43 triệu bản ghi), nên không phải chờ hệ thống chạy thật đủ 2 tuần.

### Lập lịch

- **Mặc định:** `scripts/run_batch.sh <job> [date]` gọi `spark-submit` vào Spark master, đặt trong cron của container `batch-scheduler`. Chạy tay được cho demo.
- **Mở rộng:** Airflow với DAG `B0 → B1 → B2` hằng ngày và `B3` hằng tuần. Airflow tốn thêm khoảng 2 GB RAM, nên chỉ bật khi máy còn dư.

Đã làm ([ADR-0013](../adr/0013-batch-dag-lock.md)), thay cho cron và Airflow: tiến trình Python `batch/scheduler.py`
trong service `spark_batch`.

- **DAG:** B0 → B1 → B2 hằng ngày (B2 chỉ chạy khi B1 đã chốt ngày đó), B3 hằng tuần.
- **Retry và backoff:** thử lại trong chu kỳ, rồi chờ lâu dần giữa các chu kỳ.
- **Trạng thái:** lưu lại, khởi động lại không chạy lại việc đã xong.
- **Khóa:** một `flock` dùng chung với mọi job chạy tay, nên không có hai job batch chạy chồng.
- **Chạy lại một ngày:** `make rerun-day DATE=...`.

## 9. Tích hợp với hệ thống hiện tại

Web app cũ giữ nguyên giao diện và API. `data_processor` ban đầu có hai chế độ (`DATA_SOURCE=adafruit` mặc định và `DATA_SOURCE=bigdata`). Theo quyết định Q5=C (2026-12-09), chế độ Adafruit IO/Firebase đã bị xóa hẳn: core chỉ đọc Redis/Cassandra và gửi lệnh qua Kafka. Các lớp nghiệp vụ `DataManager`, `IrrigationManager` và `Scheduler` dùng port (`SensorSource`, `ActuatorGateway`, `DocumentStore`, `TimeSeriesRepository`) nên gần như không phải sửa.

### `data_processor`: nguồn dữ liệu Big Data

| Chức năng | Cách làm | File |
| --- | --- | --- |
| Đọc cảm biến | `BigDataDeviceAdapter` dùng `RedisLatestRepository` đọc `gh:{gh}:z:{zone}:latest:{sensor_type}` cho zone chính (`PRIMARY_GREENHOUSE_ID`, `PRIMARY_ZONE_ID`), trả dict `{id, value, created_at, source, ...}` cho collector | `src/adapters/bigdata/redis_latest_repository.py`, `src/adapters/bigdata/device_adapter.py`, `src/infrastructure/factory.py` |
| Điều khiển bơm | Publish Kafka `iot.actuator.commands`; trạng thái đọc từ Redis `iot:actuator:*` do thiết bị xác nhận | Cùng adapter trên, `src/adapters/bigdata/pump_commands.py` |
| Config, lịch tưới, lịch sử quyết định | `RedisDocumentStore` (`set/get/update/push/delete`) | `src/infrastructure/database/redis_document_store.py` |
| Lưu cảm biến dài hạn | Core không ghi; Spark đã lưu HDFS + Cassandra | `base_collector.py` |
| Sự kiện tưới | Kafka `iot.irrigation.events` + Redis list | `redis_document_store.py` |
| Độ mới snapshot | `environment:snapshot:latest` sống 3 s (F09) | `src/core/data/data_manager.py` |
| Khởi động | Chỉ Redis bắt buộc; thiếu Kafka/Cassandra thì API tương ứng trả 503; không đọc credential cloud nào | `main.py`, `connections.py` |

### `data_processor`: thêm 6 cảm biến

- **`src/core/data/models.py`:** thêm 6 giá trị `SensorType` và 6 lớp Reading. Logic ngưỡng gom vào một helper dùng chung.
- **Sửa lỗi có sẵn:** validator hiện kiểm tra `value > 35` (WARNING) trước `value > 40` (CRITICAL), nên nhiệt độ 45 °C chỉ ra WARNING. Humidity > 90 và soil\_moisture > 90 bị cùng lỗi.
- **`EnvironmentSnapshot`:** thêm 6 trường; `get_overall_status` duyệt đủ 10 cảm biến.
- **Collectors:** một `CatalogCollector` tham số hóa dùng cho cả 6 cảm biến mới, thay vì 6 file gần giống hệt nhau.
- **`config/device_feeds.py`** (trước là `adafruit_config.py`): feed key của 4 cảm biến gốc và bơm; `BigDataDeviceAdapter` có bảng tên cho đủ 10 cảm biến.
- **`EnvironmentAnalyzer`:** thêm một analyzer theo ngưỡng chung cho cảm biến mới.

### API mới `/api/bigdata/*`

Gateway chuyển nguyên prefix (`/api/v1/core-operations/x` → `/api/x` của `data_processor`), nên không phải sửa gateway.

| Method | Path trên `data_processor` | Nguồn | Trả về |
| --- | --- | --- | --- |
| GET | `/api/bigdata/zones` | Redis `gh:{gh}:active_zones` | Danh sách nhà kính và zone đang gửi dữ liệu |
| GET | `/api/bigdata/zones/{gh}/{zone}/latest` | Redis `gh:{gh}:z:{zone}:latest:*` + `gh:{gh}:water_level:latest` | 10 giá trị mới nhất kèm status; `water_level` giữ scope nhà kính |
| GET | `/api/bigdata/readings?gh=&zone=&sensor_type=&day=` | Cassandra `sensor_readings` | Chuỗi thời gian thô |
| GET | `/api/bigdata/aggregates?gh=&sensor_type=&from=&to=` | Cassandra `sensor_agg_1m` | Trung bình/min/max từng phút theo zone |
| GET | `/api/bigdata/alerts?gh=&day=&severity=` | Cassandra `alerts` | Danh sách cảnh báo |
| GET | `/api/bigdata/daily-stats?gh=&sensor_type=&days=30` | Cassandra `sensor_daily_stats` | Thống kê theo ngày |
| GET | `/api/bigdata/pipeline/metrics` | Redis `iot:pipeline:metrics` | msg/s, thời gian batch, độ trễ |
| GET | `/api/bigdata/forecast/{gh}/{zone}` | Cassandra `soil_moisture_forecast` | Dự báo gần nhất (phần mở rộng) |
| POST | `/api/bigdata/zones/{gh}/{zone}/pump/{on\|off}` | Kafka `iot.actuator.commands` | Điều khiển bơm của zone bất kỳ |

### Frontend

- **`src/utils/sensorTypes.js`:** thêm 6 cảm biến, đồng bộ tên và ngưỡng với catalog.
- **Trang mới `src/pages/BigData/BigDataDashboard.jsx` (route `/bigdata`):**
  - Bộ chọn nhà kính và zone.
  - Lưới 10 thẻ cảm biến, tự làm mới mỗi 5 s.
  - Biểu đồ aggregate 1 phút so sánh các zone (recharts, đã có trong dependencies).
  - Bảng cảnh báo và bảng thống kê ngày.
  - Thẻ chỉ số pipeline: msg/s, độ trễ p95, số bản ghi hôm nay.
- **Kèm theo:** `src/utils/bigDataService.js`, khối `API_ENDPOINTS.BIGDATA` trong `constants.js`, thêm mục vào `Sidebar`, thêm route vào `routers.jsx`.
- **Trang Home:** hiển thị thêm 6 thẻ cảm biến từ snapshot mở rộng.
- **Địa chỉ API:** chuyển `API_BASE_URL` đang hard-code `http://localhost:3000/api/v1` sang biến `VITE_API_BASE_URL`, để đổi giữa local và cloud.

### Các service khác

- **API Gateway, User & Auth:** không đổi.
- **AI Service:** không đổi trong đợt này. Về sau có thể đọc `gold/hourly_features` hoặc Cassandra thay cho bảng PostgreSQL `sensor_data` 4 cột hiện tại.

## 10. Triển khai: chuyển đổi giữa self-host và cloud

Đã làm phần cấu hình ([ADR-0014](../adr/0014-cloud-services.md), [runbook](../runbooks/cloud-deployment.md)): Cloudflare R2, Azure
Event Hubs, Cosmos DB, Managed Redis, bật bằng `CLOUD=...`. Tên biến và cách bật/tắt container theo ADR; các bảng dưới là thiết kế
ban đầu.

Mọi thành phần chỉ đọc thông tin kết nối từ biến môi trường. Vì vậy đổi giữa self-host và cloud chỉ là đổi file `env/*.env` và bật/tắt container tương ứng. Mã nguồn Spark, simulator, bridge và `data_processor` giữ nguyên, và có thể chuyển từng thành phần riêng lẻ.

### Nguyên tắc

1. **Cấu hình qua biến môi trường:** không hard-code host, cổng hay mật khẩu. Danh sách biến ở phụ lục.
2. **Dùng lớp trừu tượng sẵn có:**
   - Data lake qua Hadoop FileSystem: `LAKE_URI` là `hdfs://`, `s3a://`, `gs://` hoặc `abfss://`.
   - Kafka: option bảo mật dựng từ `KAFKA_SECURITY_PROTOCOL`.
   - Cassandra: kết nối dựng từ `CASSANDRA_MODE`.
   - Redis: `REDIS_URL` dạng `redis://` hoặc `rediss://` (TLS).
3. **Docker Compose profiles:** mỗi hạ tầng self-host gắn một profile. Thành phần nào dùng cloud thì bỏ profile đó khỏi `COMPOSE_PROFILES`.
4. **Bí mật:** `env/*.env` và thư mục `secrets/` (bundle Astra, chứng chỉ) nằm trong `.gitignore`; chỉ commit `env/*.env.example`.

### Bảng ánh xạ thành phần

| Thành phần | Self-host (Docker) | Cloud (managed) | Biến chuyển đổi | Lưu ý khi lên cloud |
| --- | --- | --- | --- | --- |
| MQTT broker | Eclipse Mosquitto 2 | HiveMQ Cloud, EMQX Cloud, AWS IoT Core | `MQTT_HOST`, `MQTT_PORT`, `MQTT_TLS`, `MQTT_USERNAME`, `MQTT_PASSWORD` | TLS cổng 8883; AWS IoT Core dùng chứng chỉ X.509 thay cho user/password |
| Kafka | Apache Kafka 3.8 (KRaft) | Confluent Cloud, Amazon MSK, Azure Event Hubs (Kafka endpoint) | `KAFKA_BOOTSTRAP_SERVERS`, `KAFKA_SECURITY_PROTOCOL`, `KAFKA_SASL_MECHANISM`, `KAFKA_SASL_USERNAME`, `KAFKA_SASL_PASSWORD` | SASL\_SSL + PLAIN với API key/secret; tạo topic trước vì cloud thường tắt auto-create |
| Spark | Spark 3.5 standalone (master + worker) | Databricks, AWS EMR, Google Dataproc | `SPARK_MASTER`, `KAFKA_JAAS_MODULE` | Databricks shade Kafka client: JAAS phải dùng `kafkashaded.org.apache.kafka.common.security.plain.PlainLoginModule` |
| Data lake | HDFS 3.4 (namenode + datanode) | Amazon S3, Google Cloud Storage, Azure ADLS Gen2 (hoặc HDFS trên cụm EMR/Dataproc) | `LAKE_URI`, `CHECKPOINT_URI` + credentials của nhà cung cấp | Cần jar `hadoop-aws` hoặc GCS connector; checkpoint trên object store chậm hơn HDFS do không có rename nguyên tử |
| Cassandra | Apache Cassandra 4.1 | DataStax Astra DB, Amazon Keyspaces, Azure Cosmos DB for Apache Cassandra | `CASSANDRA_MODE`, `CASSANDRA_HOSTS`, `CASSANDRA_USERNAME`, `CASSANDRA_PASSWORD`, `CASSANDRA_SECURE_BUNDLE` | Astra: kết nối bằng secure connect bundle, username `token`, password là token `AstraCS:…`; keyspace tạo trên giao diện Astra. Keyspaces: TLS cổng 9142, TTL phải bật riêng |
| Redis | Redis 7 | Redis Cloud, Upstash, AWS ElastiCache | `REDIS_URL` | Dùng `rediss://` |
| Web app | Docker Compose | Một VM (EC2, Compute Engine); frontend trên Vercel hoặc Netlify | `VITE_API_BASE_URL` | Frontend phải bỏ URL hard-code (mục 9) |

### Ba profile triển khai

| Profile | Chạy tại máy (Docker) | Dùng cloud | `COMPOSE_PROFILES` | Khi nào dùng |
| --- | --- | --- | --- | --- |
| local | Toàn bộ | — | `mqtt,kafka,hdfs,cassandra,redis,spark,bridge,stream,simulator,app` | Phát triển, demo trên một laptop |
| hybrid | Kafka, Spark, HDFS, Cassandra, Redis, bridge, app | MQTT broker (HiveMQ Cloud) | `kafka,hdfs,cassandra,redis,spark,bridge,stream,simulator,app` | Wokwi hoặc thiết bị ở nơi khác gửi vào qua internet |
| cloud | Simulator, bridge, app (hoặc đặt trên một VM) | MQTT, Kafka, Spark, data lake, Cassandra, Redis | `bridge,simulator,app` | Demo quy mô lớn, không phụ thuộc laptop |

Có thể trộn tùy ý, ví dụ chỉ đưa Cassandra lên Astra còn lại để local: bỏ `cassandra` khỏi `COMPOSE_PROFILES` và điền các biến `CASSANDRA_*`.

### File cấu hình mẫu

```bash
# env/local.env
DEPLOY_PROFILE=local
COMPOSE_PROFILES=mqtt,kafka,hdfs,cassandra,redis,spark,bridge,stream,simulator,app
MQTT_HOST=mosquitto
MQTT_PORT=1883
MQTT_TLS=false
KAFKA_BOOTSTRAP_SERVERS=kafka:9092
KAFKA_SECURITY_PROTOCOL=PLAINTEXT
SPARK_MASTER=spark://spark-master:7077
LAKE_URI=hdfs://namenode:8020/iot
CHECKPOINT_URI=hdfs://namenode:8020/iot/checkpoints
CASSANDRA_MODE=local
CASSANDRA_HOSTS=cassandra
REDIS_URL=redis://redis:6379/0
```

```bash
# env/cloud.env
DEPLOY_PROFILE=cloud
COMPOSE_PROFILES=bridge,simulator,app
MQTT_HOST=<cluster-id>.s1.eu.hivemq.cloud
MQTT_PORT=8883
MQTT_TLS=true
MQTT_USERNAME=<user>
MQTT_PASSWORD=<password>
KAFKA_BOOTSTRAP_SERVERS=<bootstrap-endpoint>:9092
KAFKA_SECURITY_PROTOCOL=SASL_SSL
KAFKA_SASL_MECHANISM=PLAIN
KAFKA_SASL_USERNAME=<api-key>
KAFKA_SASL_PASSWORD=<api-secret>
LAKE_URI=s3a://<bucket>/iot
CHECKPOINT_URI=s3a://<bucket>/iot/checkpoints
CASSANDRA_MODE=astra
CASSANDRA_SECURE_BUNDLE=/secrets/secure-connect-iot.zip
CASSANDRA_USERNAME=token
CASSANDRA_PASSWORD=AstraCS:<token>
REDIS_URL=rediss://default:<password>@<host>:<port>
```

### Code đọc cấu hình trong Spark

```python
# spark/common/config.py
import os

LAKE_URI = os.getenv("LAKE_URI", "hdfs://namenode:8020/iot")

def kafka_options() -> dict:
    opts = {"kafka.bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"]}
    protocol = os.getenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    if protocol != "PLAINTEXT":
        module = os.getenv("KAFKA_JAAS_MODULE",
                           "org.apache.kafka.common.security.plain.PlainLoginModule")
        opts.update({
            "kafka.security.protocol": protocol,
            "kafka.sasl.mechanism": os.getenv("KAFKA_SASL_MECHANISM", "PLAIN"),
            "kafka.sasl.jaas.config": (
                f'{module} required username="{os.environ["KAFKA_SASL_USERNAME"]}" '
                f'password="{os.environ["KAFKA_SASL_PASSWORD"]}";'),
        })
    return opts

def cassandra_conf() -> dict:
    if os.getenv("CASSANDRA_MODE", "local") == "astra":
        return {
            "spark.cassandra.connection.config.cloud.path": os.environ["CASSANDRA_SECURE_BUNDLE"],
            "spark.cassandra.auth.username": os.getenv("CASSANDRA_USERNAME", "token"),
            "spark.cassandra.auth.password": os.environ["CASSANDRA_PASSWORD"],
        }
    return {
        "spark.cassandra.connection.host": os.getenv("CASSANDRA_HOSTS", "cassandra"),
        "spark.cassandra.connection.port": os.getenv("CASSANDRA_PORT", "9042"),
    }
```

### Quy trình chuyển sang cloud

1. Chép `env/cloud.env.example` thành `env/cloud.env` rồi điền credentials.
2. Chuẩn bị tài nguyên cloud:
   - Topic Kafka: `scripts/create_topics.sh --env env/cloud.env`, cùng script với local.
   - Bảng Cassandra: chạy `packages/contracts/cql/schema.cql`. Với Astra, tạo keyspace `iot` trên giao diện rồi bỏ lệnh `CREATE KEYSPACE`.
   - Bucket cho data lake.
3. Kiểm tra kết nối: `python scripts/check_connectivity.py --env env/cloud.env`, thử từng thành phần và báo lỗi rõ ràng.
4. Khởi động phần còn chạy tại chỗ: `docker compose --env-file env/cloud.env up -d`.
5. Chạy Spark:
   - Trên nền tảng managed: nộp cùng file `.py` kèm biến môi trường (Databricks job, `gcloud dataproc jobs submit pyspark`, EMR step).
   - Hoặc giữ Spark local nhưng trỏ tới Kafka, S3 và Astra trên cloud.
6. Build frontend với `VITE_API_BASE_URL` trỏ về gateway trên cloud.

Quay về self-host chỉ cần chạy lại với `--env-file env/local.env`.

**Chi phí:** phần lớn dịch vụ trên có free tier hoặc credit dùng thử, nhưng điều khoản thay đổi thường xuyên. Kiểm tra trang giá trước khi dùng, đặt cảnh báo ngân sách, chạy load test trên cloud trong thời gian ngắn và tắt tài nguyên sau demo.

## 11. Cấu trúc thư mục và cấu hình

> Mục này giữ layout của bản thiết kế gốc. Layout đang dùng nằm ở [PROJECT_UPGRADE_PLAN.md](../PROJECT_UPGRADE_PLAN.md) mục 4
> (ví dụ catalog ở `packages/contracts/`, CQL ở `packages/contracts/cql/schema.cql`, một `compose.yaml` ở root).

Toàn bộ phần Big Data nằm trong thư mục mới `bigdata/` và khởi động bằng một file Compose riêng. Trong các service cũ, chỉ `data_processor` và `Frontend` bị sửa.

| Đường dẫn | Nội dung |
| --- | --- |
| `bigdata/docker-compose.yml` | Hạ tầng và pipeline, chia theo compose profiles |
| `bigdata/env/` | File mẫu cho 3 profile: local, hybrid, cloud |
| `bigdata/secrets/` | Bundle Astra, chứng chỉ TLS (gitignored) |
| `bigdata/sensor_catalog.json` | Nguồn chuẩn cho 10 cảm biến: đơn vị, khoảng hợp lệ, ngưỡng, chu kỳ |
| `bigdata/simulator/` | Thiết bị ảo, mô hình vật lý, chèn lỗi, backfill, cấu hình quy mô |
| `bigdata/ingestion/` | Bridge MQTT ↔ Kafka, replay dataset |
| `bigdata/firmware/wokwi-esp32/` | Sketch Arduino cho Wokwi |
| `bigdata/spark/` | Dockerfile (Spark 3.5 + pandas, pyarrow, connector), thư mục `common`, `streaming`, `batch`, `ml` |
| `bigdata/cassandra/schema.cql` | Keyspace và 5 bảng ở mục 7 |
| `bigdata/hadoop/`, `bigdata/mosquitto/` | File cấu hình HDFS và Mosquitto |
| `bigdata/scripts/` | Tạo topic, chạy batch, chèn lỗi (`inject.sh`), load test, kiểm tra kết nối |
| `bigdata/tests/` | Unit test và kiểm thử end-to-end |
| `data_processor/` (sửa) | Chế độ bigdata, 6 cảm biến mới, API `/api/bigdata` |
| `Frontend/` (sửa) | Danh mục cảm biến, trang Big Data, biến `VITE_API_BASE_URL` |

### Compose profiles

| Profile | Service | Ghi chú |
| --- | --- | --- |
| mqtt | mosquitto | MQTT broker |
| kafka | kafka, kafka-init, kafka-ui | kafka-init tạo topic ở mục 5 rồi thoát |
| hdfs | namenode, datanode, hdfs-init | hdfs-init tạo cây thư mục `/iot` |
| cassandra | cassandra, cassandra-init | cassandra-init chạy `schema.cql` khi Cassandra sẵn sàng |
| redis | redis | Dùng chung với web app |
| spark | spark-master, spark-worker | Cụm Spark standalone |
| bridge | mqtt-bridge | Uplink và downlink |
| stream | stream-processor, batch-scheduler | `spark-submit` job streaming; cron cho batch |
| simulator | simulator | Profile quy mô chọn bằng `SIM_PROFILE` |
| app | data\_processor | Chỉ còn đường Big Data (Redis; Kafka/Cassandra khi bật pipeline) |

Luồng chạy local mặc định: `cd bigdata && docker compose --env-file env/local.env up -d`. Frontend và các service còn lại vẫn chạy theo hướng dẫn cũ.

### Giới hạn tài nguyên (profile local)

| Service | Giới hạn RAM | Cấu hình chính |
| --- | --- | --- |
| spark-worker | 3 GB | 2 executor × 2 core × 1 GB |
| cassandra | 2 GB | `MAX_HEAP_SIZE=1G`, `HEAP_NEWSIZE=200M` |
| kafka | 1 GB | `KAFKA_HEAP_OPTS=-Xmx512m` |
| stream-processor (driver) | 1 GB | `spark.driver.memory=768m` |
| namenode, datanode | 0,75 GB mỗi service |  |
| spark-master, kafka-ui | 0,5 GB mỗi service | kafka-ui tắt được khi thiếu RAM |
| simulator, bridge, data\_processor, redis, mosquitto | Tổng khoảng 1,1 GB |  |

Tổng khoảng 10,5 GB, nên WSL2 cần được cấp ít nhất 12 GB (`memory=12GB` trong `.wslconfig`). Máy hiện có 15 GB cho WSL2, đủ chạy nhưng nên tắt ứng dụng nặng khác khi load test.

## 12. Kế hoạch triển khai và tiêu chí nghiệm thu

Công việc chia 8 giai đoạn, mỗi giai đoạn chỉ xong khi chạy thật đạt tiêu chí nghiệm thu. Thứ tự: P1 → P2 → P3, sau đó P4, P5, P7 làm song song; P6 sau P5; P8 sau cùng.

| Giai đoạn | Nội dung | Tiêu chí nghiệm thu | Phụ thuộc | Trạng thái |
| --- | --- | --- | --- | --- |
| P1 Ingestion | Compose (mqtt, kafka, kafka-ui), `sensor_catalog.json`, simulator realtime, bridge uplink/downlink, tạo topic | Kafka UI thấy đủ 10 sensor\_type × 12 zone trong `iot.sensor.raw`; khoảng 17 msg/s; tắt bridge 1 phút rồi bật lại không mất bản ghi (đối chiếu `seq`) | — | Chưa bắt đầu |
| P2 Storage | HDFS, Cassandra, Redis, `schema.cql`, hdfs-init | `hdfs dfs -ls /iot` có đủ thư mục; `DESCRIBE KEYSPACE iot` có đủ 5 bảng | — | Chưa bắt đầu |
| P3 Streaming | `stream_processor.py` với Q1–Q6, rule cảnh báo, listener chỉ số | Bronze tăng theo partition; `sensor_agg_1m` có dữ liệu ≤ 1 phút sau khi cửa sổ đóng; chèn `pump_fault` thì có cảnh báo trong ≤ 1 phút; Redis latest (`gh:…:latest:…`) cập nhật ≤ 10 s; dừng rồi chạy lại không mất, không trùng bản ghi trong Cassandra | P1, P2 | Chưa bắt đầu |
| P4 Batch & ML | Backfill 30 ngày, job B0–B3, `run_batch.sh` | `sensor_daily_stats` có 30 ngày; có ma trận tương quan 10 × 10; GBT có RMSE thấp hơn baseline; có precision/recall so với ground truth | P3 | Chưa bắt đầu |
| P5 data\_processor | Chế độ bigdata, 6 cảm biến mới, `/api/bigdata/*`, sửa lỗi ngưỡng | Khởi động với `DATA_SOURCE=bigdata` không cần Adafruit/Firebase; `/api/sensors/snapshot` trả đủ 10 cảm biến; bật bơm qua API thì `water_flow` > 0 và `soil_moisture` tăng; unit test ngưỡng pass | P3 | Chưa bắt đầu |
| P6 Frontend | `sensorTypes.js`, trang Big Data, `VITE_API_BASE_URL` | `npm run build` và `npm run lint` pass; trang hiển thị đủ 10 cảm biến, biểu đồ, cảnh báo, chỉ số pipeline | P5 | Chưa bắt đầu |
| P7 Cloud | Env hybrid và cloud, `check_connectivity.py`, firmware Wokwi | Hybrid: Wokwi ESP32 qua HiveMQ Cloud xuất hiện thành zone mới; cloud: ít nhất Kafka (Confluent) và Cassandra (Astra) chạy với cùng code | P3 | Chưa bắt đầu |
| P8 Benchmark & tài liệu | Thí nghiệm E1–E5 (mục 13), README, số liệu cho báo cáo | Có bảng số liệu throughput và độ trễ; người khác chạy được từ máy sạch theo README | P4–P7 | Chưa bắt đầu |

## 13. Kiểm thử, đo hiệu năng và kịch bản demo

Kiểm thử chia 4 mức từ unit đến chịu lỗi. 5 thí nghiệm đo hiệu năng tạo số liệu cho báo cáo, và kịch bản demo 10 bước đi qua đủ các tầng trong khoảng 15 phút.

### Các mức kiểm thử

| Mức | Nội dung | Công cụ |
| --- | --- | --- |
| Unit | Mô hình vật lý của simulator luôn trong khoảng hợp lệ; ngưỡng catalog; status của `data_processor` đúng ở các biên 10/15/35/40 °C | pytest |
| Logic Spark | Chạy hàm transform trên DataFrame nhỏ (`local[2]`) gồm bản ghi lỗi, trùng, trễ | pytest + pyspark |
| End-to-end | `tests/e2e_check.py` gửi 1.000 bản ghi có `message_id` biết trước, kiểm tra có mặt ở bronze, Cassandra và Redis; số bản ghi deadletter bằng đúng số bản ghi hỏng đã gửi | Python + docker compose |
| Chịu lỗi | Dừng container `stream-processor`, `datanode` hoặc `kafka` trong lúc chạy rồi bật lại; đếm bản ghi mất và trùng | Script + `docker stop` |

### Thí nghiệm đo hiệu năng

| Thí nghiệm | Biến thay đổi | Đại lượng đo | Cách đo |
| --- | --- | --- | --- |
| E1 Throughput tối đa | Tốc độ gửi từ 100 đến 10.000 msg/s | `inputRowsPerSecond` so với `processedRowsPerSecond`, consumer lag | Spark UI, Kafka UI, `iot:pipeline:metrics` |
| E2 Độ trễ end-to-end | Trigger 1 s, 5 s, 10 s | p50 và p95 của (thời điểm ghi Redis − `event_time`) | Trường `latency_ms` + script tổng hợp |
| E3 Scale ngang | 1, 2, 3 Spark worker; 3, 6, 12 partition | Throughput tối đa | Lặp lại E1 |
| E4 Lưu trữ | 1 ngày dữ liệu | Dung lượng JSON trên Kafka so với Parquet trên HDFS; thời gian truy vấn Cassandra so với quét Parquet | `kafka-log-dirs`, `hdfs dfs -du`, `nodetool tablestats` |
| E5 Phục hồi | Dừng stream 2 phút rồi chạy lại | Thời gian bắt kịp lag, số bản ghi mất và trùng | Kafka UI + đếm trong Cassandra |

### Kịch bản demo

1. **Kafka UI:** bản ghi chảy vào `iot.sensor.raw`; giải thích key, partition và offset.
2. **Spark UI, tab Structured Streaming:** tốc độ vào, tốc độ xử lý, thời gian mỗi batch.
3. **Trang Big Data trên web:** 12 zone, 10 cảm biến cập nhật realtime.
4. **Chèn lỗi:** `scripts/inject.sh pump_fault gh01 z2`; cảnh báo nguy hiểm hiện trên web và trong topic `iot.alerts`.
5. **Vòng lặp kín:** bật bơm `gh01/z1` trên web; `water_flow` tăng ngay, `soil_moisture` tăng dần trên biểu đồ.
6. **Chịu lỗi:** `docker stop stream-processor` 1 phút rồi bật lại; pipeline bắt kịp, số bản ghi trong Cassandra không thiếu.
7. **HDFS UI:** thư mục bronze partition theo ngày và loại cảm biến; chạy `run_batch.sh daily_aggregation` và xem bảng thống kê.
8. **ML:** RMSE của GBT so với baseline, feature importance, ma trận tương quan.
9. **Load test:** nâng lên profile `load` (khoảng 6.900 msg/s), xem lag và throughput.
10. **(Tùy chọn) Wokwi:** ESP32 ảo gửi qua HiveMQ Cloud và xuất hiện thành một zone mới trên web.

## 14. Rủi ro và phương án xử lý

Rủi ro lớn nhất là RAM laptop và việc Spark cần internet để tải connector lần đầu; cả hai đã có cách xử lý trong thiết kế.

| Rủi ro | Ảnh hưởng | Phương án |
| --- | --- | --- |
| Stack cần khoảng 10,5 GB RAM | Container bị OOM kill, WSL2 treo | Giới hạn heap từng service (mục 11); tắt kafka-ui khi cần; chạy batch khi đã dừng load test; chỉnh `.wslconfig` |
| Spark tải connector qua `--packages` lần đầu | Job không chạy khi mất mạng | Đóng sẵn jar vào image Spark lúc build; cache ivy vào volume |
| Nhiều file nhỏ trên HDFS | NameNode nặng, batch đọc chậm | Trigger bronze 60 s; job B0 gộp file hằng ngày |
| Dữ liệu giả lập "quá đẹp" | Kết quả ML và tương quan kém thuyết phục | Thêm nhiễu, lỗi, thời tiết ngẫu nhiên; đối chiếu bằng dataset Intel Lab đo thật |
| Partition Cassandra phình khi tăng tần suất | Đọc chậm, compaction nặng | Đã partition theo ngày; vượt 100 MB thì thêm bucket theo giờ |
| Lệch đồng hồ giữa các thiết bị | Bản ghi rơi sai cửa sổ | `event_time` theo UTC; bridge ghi `ingest_time`; loại bản ghi ở tương lai quá 1 phút |
| Free tier cloud hết hạn hoặc phát sinh phí | Gián đoạn demo, mất tiền | Profile local luôn chạy được; cảnh báo ngân sách; tắt tài nguyên sau demo |
| Chế độ adafruit cũ không kiểm thử được (máy không có credentials Adafruit/Firebase) | Lỗi hồi quy không phát hiện | Đã đóng: chế độ cũ bị xóa hẳn (Q5=C, 2026-12-09); test chặn core nạp lại SDK cloud |
| Trùng cổng 8080 giữa Spark UI và AI Service | Service không khởi động | Spark master UI đổi sang 8090 (phụ lục) |
| Ngưỡng ánh sáng báo động ban đêm | Spam cảnh báo | Chỉ xét ngưỡng ánh sáng 07:00–17:00; cảnh báo chỉ phát khi đổi trạng thái |

## 15. Phụ lục

### Biến môi trường

| Biến | Ví dụ self-host | Ví dụ cloud | Dùng bởi |
| --- | --- | --- | --- |
| `DEPLOY_PROFILE` | `local` | `cloud` | Tất cả |
| `COMPOSE_PROFILES` | `mqtt,kafka,hdfs,…,app` | `bridge,simulator,app` | Docker Compose |
| `MQTT_HOST` / `MQTT_PORT` / `MQTT_TLS` | `mosquitto` / `1883` / `false` | `<cluster>.hivemq.cloud` / `8883` / `true` | simulator, bridge |
| `MQTT_USERNAME` / `MQTT_PASSWORD` | (trống) | Tài khoản broker | simulator, bridge |
| `KAFKA_BOOTSTRAP_SERVERS` | `kafka:9092` (trong Docker), `localhost:9094` (từ máy host) | Endpoint Confluent / MSK | bridge, simulator, Spark, data\_processor |
| `KAFKA_SECURITY_PROTOCOL` / `KAFKA_SASL_MECHANISM` | `PLAINTEXT` / — | `SASL_SSL` / `PLAIN` | Như trên |
| `KAFKA_SASL_USERNAME` / `KAFKA_SASL_PASSWORD` | — | API key / secret | Như trên |
| `KAFKA_JAAS_MODULE` | Mặc định | `kafkashaded.…PlainLoginModule` trên Databricks | Spark |
| `SPARK_MASTER` | `spark://spark-master:7077` | Do nền tảng quản lý | Spark |
| `LAKE_URI` / `CHECKPOINT_URI` | `hdfs://namenode:8020/iot` / `…/iot/checkpoints` | `s3a://<bucket>/iot` / `…/checkpoints` | Spark |
| `CASSANDRA_MODE` | `local` | `astra` hoặc `keyspaces` | Spark, data\_processor |
| `CASSANDRA_HOSTS` / `CASSANDRA_PORT` | `cassandra` / `9042` | — | Như trên |
| `CASSANDRA_USERNAME` / `CASSANDRA_PASSWORD` | `cassandra` / `cassandra` | `token` / `AstraCS:…` | Như trên |
| `CASSANDRA_SECURE_BUNDLE` | — | `/secrets/secure-connect-iot.zip` | Như trên |
| `CASSANDRA_KEYSPACE` | `iot` | `iot` | Như trên |
| `REDIS_URL` | `redis://redis:6379/0` | `rediss://default:<pw>@<host>:<port>` | Spark, data\_processor |
| `PRIMARY_GREENHOUSE` / `PRIMARY_ZONE` | `gh01` / `z1` | `gh01` / `z1` | data\_processor |
| `SIM_PROFILE` / `SIM_TIME_SCALE` | `demo` / `1` | `load` / `1` | simulator |
| `VITE_API_BASE_URL` | `http://localhost:3000/api/v1` | URL gateway trên cloud | Frontend |

`data_processor` hiện đọc `REDIS_HOST` và `REDIS_PORT`; sẽ hỗ trợ cả `REDIS_URL` lẫn hai biến cũ.

### Cổng dịch vụ (profile local)

| Dịch vụ | Cổng trên máy host | Ghi chú |
| --- | --- | --- |
| Mosquitto MQTT | 1883 |  |
| Kafka | 9094 | Trong Docker dùng `kafka:9092` |
| Kafka UI | 8085 |  |
| Spark master UI | 8090 | Tránh trùng AI Service 8080 |
| Spark master RPC | 7077 |  |
| Spark driver UI (stream-processor) | 4040 | Tab Structured Streaming |
| HDFS NameNode UI | 9870 |  |
| HDFS NameNode RPC | 8020 |  |
| HDFS DataNode UI | 9864 |  |
| Cassandra CQL | 9042 |  |
| Redis | 6379 | Dùng chung với web app |
| data\_processor | 8001 | Giữ như compose cũ |
| API Gateway | 3000 | Theo `config.yaml` và Frontend |
| Frontend (Vite) | 5173 |  |
