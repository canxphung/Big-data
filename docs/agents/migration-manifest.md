# Migration manifest (A00-02)

| Cũ | Mới |
| --- | --- |
| Frontend/ | apps/web/ |
| api_gateway/ | services/api-gateway/ |
| user_auth_service/ | services/auth/ |
| data_processor/ | services/core-operations/ |
| AI_service/ | services/ai/ |
| Hệ thống IoT Big Data ... .md | docs/design/bigdata-design.md |
| README.docker.md | docs/runbooks/local-development.md |
| docker-compose.yml | compose.yaml |

Commit đổi tên: xem `git log` ("move directories to target layout"). Quay lại: `git revert` commit đó và commit sửa tham chiếu. Env/credentials ignored (không được git theo dõi) trong thư mục cũ, nếu có, cần tự chuyển vào thư mục mới.
