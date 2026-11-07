# Quy ước repo

Kế hoạch: [docs/PROJECT_UPGRADE_PLAN.md](docs/PROJECT_UPGRADE_PLAN.md). Trạng thái task: [docs/agents/task-board.md](docs/agents/task-board.md).

- Layout: `apps/web`, `services/{api-gateway,auth,core-operations,ai}`, `bigdata/`, `packages/contracts`, `infra/`, `deploy/`, `docs/`.
- Nguồn chuẩn cảm biến: `packages/contracts/sensor_catalog.json` (sinh bằng `packages/contracts/build_catalog.py`). Không giữ bản chỉnh tay khác.
- Chỉ A00 đổi contract/root layout; agent khác đề xuất kèm ví dụ.
- Không commit `.env`, secrets, credentials. Chỉ commit `*.example`.
- Commit đổi tên tách khỏi commit đổi nghiệp vụ. Không dùng `docker compose down -v`.
- Go module path giữ `github.com/canxphung/DA_CNPM_242/api_gateway` dù thư mục là `services/api-gateway`.
- Test contract: `python3 -m unittest discover -s tests/contracts`.
