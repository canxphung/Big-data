# Task board

| Task | Trạng thái | Evidence |
| --- | --- | --- |
| A00-01 | DONE | .gitignore UTF-8, .env gỡ khỏi index, .env.example; `git check-ignore` đã kiểm tra |
| A00-02 | DONE | commit rename-only 261 file; `docker compose config` chỉ lỗi thiếu env file service (không tồn tại từ trước) |
| A00-03 | DONE | Catalog, 3 JSON schemas, fixtures, Cassandra CQL schema (5 bảng), Redis keys contract, OpenAPI 3.0 spec; 10 contract tests pass. |
| A00-04 | DONE | ADR-0001 chấp nhận; 3 mục chờ spike (A03-01, A01-06, A02-04) ghi rõ trong ADR, theo dõi ở task tương ứng. |
| A00-05 | DONE | Task board này, mỗi task có evidence kiểm chứng được. |
| A04-01 | DONE | F02/F03/F04/F05/F14: public path khớp chính xác/ranh giới, chỉ nhận access token (`sub`,`type`), không log header & token; config loader tìm cả `./internal/config`, ports/URLs chuẩn hóa (8000/3001/8001/8080); `make test-gateway` pass. |
| A04-02 | IN_PROGRESS | Bước đầu tách mode Big Data khỏi cloud tại factory/lifecycle, đọc latest Redis hash và kiểm tra offline; chưa kiểm chứng startup thật, collector/scheduler, interface đầy đủ và legacy end-to-end. Xem `docs/agents/A04-handoff.md`. |
| A04-03 | IN_REVIEW | F07/F08/F09: 1 `_cache_reading`, critical thắng warning, snapshot cache TTL tự giảm xuống 3s khi `DATA_SOURCE=bigdata`; `tests/unit` pass. |
| A04-05 | IN_PROGRESS | RedisDocumentStore thử nghiệm, chưa chứng minh persistence, đồng thời và khả năng mở rộng với Redis thật; command/consumer chưa triển khai. |
| A05-01 | IN_PROGRESS | F11: đã xóa `apps/web/src/services/sensorService.js` thừa, xác nhận callers dùng `utils/sensorService`; base URL đọc `VITE_API_BASE_URL` qua port 8000 mặc định. |
| A01-01 | IN_PROGRESS | F50: AI `API_PORT` default '8080'; env.examples cho mọi service và deploy/env/; scripts/bootstrap.sh; compose.yaml config pass với `make config`. |
| A01–A03, A06–A08 | TODO | Tiếp tục G0b và chuẩn bị G1. |
