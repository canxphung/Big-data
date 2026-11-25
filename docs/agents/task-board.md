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
| A01–A03, A06–A08 | TODO | Tiếp tục G0b và chuẩn bị G1. |
