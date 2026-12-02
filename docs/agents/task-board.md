# Task board

| Task | Trạng thái | Evidence |
| --- | --- | --- |
| A00-01 | DONE | .gitignore UTF-8, .env gỡ khỏi index, .env.example; `git check-ignore` đã kiểm tra |
| A00-02 | DONE | commit rename-only 261 file; `docker compose config` chỉ lỗi thiếu env file service (không tồn tại từ trước) |
| A00-03 | DONE | Catalog, 3 JSON schemas, fixtures, Cassandra CQL schema (5 bảng), Redis keys contract, OpenAPI 3.0 spec; 10 contract tests pass. |
| A00-04 | DONE | ADR-0001 chấp nhận; 3 mục chờ spike (A03-01, A01-06, A02-04) ghi rõ trong ADR, theo dõi ở task tương ứng. |
| A00-05 | DONE | Task board này, mỗi task có evidence kiểm chứng được. |
| A04-01 | DONE | F02/F03/F04/F05/F14: public path khớp chính xác/ranh giới, chỉ nhận access token (`sub`,`type`), không log header & token; config loader tìm cả `./internal/config`, ports/URLs chuẩn hóa (8000/3001/8001/8080); `make test-gateway` pass. |
| A04-02 | DONE | Ports `SensorSource/ActuatorGateway/DocumentStore/TimeSeriesRepository`; factory/lifecycle/health theo mode; scheduler, bơm, collector, DataManager, IrrigationDecisionMaker và SystemConfigManager đều nhận dependency qua constructor. Adapter Big Data trả dict như legacy, collector không cache reading 0.0 do lỗi parse. `tests/unit` 40 pass, 1 skip (thiếu Adafruit_IO/paho cho conformance legacy); smoke PASS 6/6 (`artifacts/smoke/20261124-163312-18515dd7`). Chưa có live legacy regression do thiếu credentials. |
| A04-03 | DONE | F07/F08/F09: 1 `_cache_reading`, critical thắng warning, `OptimizedDataManager` là alias của `DataManager` nên dùng chung snapshot TTL 3s ở Big Data; timestamp sự kiện/dữ liệu dùng UTC có timezone, timestamp naive cũ được quy về UTC; giờ địa phương của scheduler không đổi. `tests/unit` 40 pass, 1 skip. |
| A04-04 | DONE | Catalog sinh cấu hình sensor cho core; snapshot/collector/analyzer đủ 10 sensor, unit/scope/status theo catalog, giá trị non-finite bị từ chối. Big Data có 10 collector, legacy giữ 4 feed; `GET /api/sensors/snapshot` trả dữ liệu. 11 contract tests, 40 unit tests pass (1 skip); smoke PASS 6/6 (`artifacts/smoke/20261124-163312-18515dd7/report.json`). |
| A04-05 | IN_PROGRESS | RedisDocumentStore: đã kiểm chứng trên Redis 7 thật (`tests/integration`, cần `REDIS_TEST_URL`): 8×25 push và 16 update đồng thời không mất bản ghi, key không TTL, lịch sống sót qua restart AOF; smoke xác nhận config sống sót khi recreate redis+core. Chưa: command/consumer Kafka, ACK/status, chống trùng scheduler, backup/restore, mở rộng (một JSON tree chung). |
| A05-01 | IN_PROGRESS | F11: đã xóa `apps/web/src/services/sensorService.js` thừa, xác nhận callers dùng `utils/sensorService`; base URL đọc `VITE_API_BASE_URL` qua port 8000 mặc định. |
| A01-01 | IN_PROGRESS | F50: AI `API_PORT` default '8080'; env.examples cho mọi service và deploy/env/; scripts/bootstrap.sh; compose.yaml config pass với `make config`. |
| A01-03 | IN_PROGRESS | Mosquitto 2.0.20 (persistence, giới hạn queue) và Kafka 3.8.1 KRaft (listener INTERNAL `kafka:9092` / EXTERNAL `localhost:9094`, heap 512 MB) trong profile `pipeline`, volume `mosquitto_data`/`kafka_data`; `make up MODE=pipeline` healthy. Chưa: HDFS, Cassandra. |
| A01-04 | IN_PROGRESS | `infra/kafka/create-topics.sh` (`kafka_init`) tạo 7 topic theo design mục 5, `--if-not-exists`, exit 0; đã kiểm `iot.sensor.raw` 6 partition/7 ngày, `iot.actuator.state` compact. Chưa: init CQL, HDFS. |
| A02-01 | DONE | `bigdata/simulator` đọc catalog, 3×4 → 111 luồng ≈16,7 msg/s (đo trên broker: 335 msg/20 s); một trạng thái vi khí hậu mỗi zone, bồn chung mỗi nhà kính; bước mô hình (≤ chu kỳ nhỏ nhất) tách khỏi lịch publish; mỗi zone một kết nối MQTT có Last Will. |
| A02-02 | DONE | Mô hình ngày/đêm, nhiễu đo, độ ẩm đất, lưu lượng, bồn tự nạp; cùng seed + boot_id cho payload giống hệt trên clock giả. `make test-bigdata` 19 pass (schema, valid range, seq/ID, chu kỳ, tương quan ngày/đêm, bơm, bồn, giới hạn phát bù). |
| A02-05 | IN_PROGRESS | Phía simulator: nhận `pump_command.v1` cho `SIM_PRIMARY_ZONES`, kiểm field/expiry/duration, tự tắt hết hạn, chống trùng trong bộ nhớ; đã thử lệnh qua Mosquitto (on → ~8 L/min → off sau 20 s). Chưa: downlink bridge, dedup bền qua restart. `rejected`/`expired` gửi không retained, chờ A00 xác nhận. |
| A01, A02 (còn lại), A03, A06–A08 | TODO | Tiếp theo: bridge MQTT → Kafka (A02-04), fault injection (A02-03), Spark Q1/Q2/Q5 (A03). |
