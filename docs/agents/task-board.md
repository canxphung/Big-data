# Task board

| Task | Trạng thái | Evidence |
| --- | --- | --- |
| A00-01 | DONE | .gitignore UTF-8, .env gỡ khỏi index, .env.example; `git check-ignore` đã kiểm tra |
| A00-02 | DONE | commit rename-only 261 file; `docker compose config` chỉ lỗi thiếu env file service (không tồn tại từ trước) |
| A00-03 | IN_REVIEW | catalog, 3 schema, fixtures sensor, `tests/contracts` (7 pass kể cả validate fixture, chạy trong venv tạm có jsonschema). Còn thiếu: OpenAPI, Redis keys, CQL matrix, alert schema |
| A00-04 | IN_PROGRESS | ADR-0001 |
| A00-05 | IN_PROGRESS | file này |
| A04-01 | DONE | F02/F03/F04/F05/F14: public path khớp chính xác/ranh giới, chỉ nhận access token (`sub`,`type`), không log header & token; config loader tìm cả `./internal/config`, ports/URLs chuẩn hóa (8000/3001/8001/8080); `make test-gateway` pass. |
| A04-03 | IN_REVIEW | F07/F08/F09: 1 `_cache_reading`, critical thắng warning, snapshot cache TTL tự giảm xuống 3s khi `DATA_SOURCE=bigdata`; `tests/unit` pass. |
| A05-01 | IN_PROGRESS | F11: đã xóa `apps/web/src/services/sensorService.js` thừa, xác nhận callers dùng `utils/sensorService`; base URL đọc `VITE_API_BASE_URL` qua port 8000 mặc định. |
| A01-01 | IN_PROGRESS | F50: AI `API_PORT` default '8080'; env.examples cho mọi service và deploy/env/; scripts/bootstrap.sh; compose.yaml config pass với `make config`. |
| A01–A03, A06–A08 | TODO | Tiếp tục G0b và chuẩn bị G1. |
