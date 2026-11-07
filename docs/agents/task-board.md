# Task board

| Task | Trạng thái | Evidence |
| --- | --- | --- |
| A00-01 | DONE | .gitignore UTF-8, .env gỡ khỏi index, .env.example; `git check-ignore` đã kiểm tra |
| A00-02 | DONE | commit rename-only 261 file; `docker compose config` chỉ lỗi thiếu env file service (không tồn tại từ trước) |
| A00-03 | IN_REVIEW | catalog, 3 schema, fixtures sensor, `tests/contracts` (7 pass kể cả validate fixture, chạy trong venv tạm có jsonschema). Còn thiếu: OpenAPI, Redis keys, CQL matrix, alert schema |
| A00-04 | IN_PROGRESS | ADR-0001 |
| A00-05 | IN_PROGRESS | file này |
| A04-01 | IN_REVIEW | F02/F03/F05-env: public path khớp chính xác/ranh giới, chỉ nhận access token (`sub`,`type`), không log header; `go test ./...` trong services/api-gateway pass (auth_test.go). Chưa làm: auth-service test, role 403, YAML/port (F04/F05) |
| A04-03 | IN_PROGRESS | F07/F08 xong (1 `_cache_reading`, critical thắng warning; `tests/unit` 3 pass). Còn: F09 DataManager, timezone |
| A01–A03, A05–A08 | TODO | G0b chưa đạt đủ |
