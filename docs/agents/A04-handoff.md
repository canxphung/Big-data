# A04 — Bàn giao

- Base commit: `5b17894`; thay đổi hiện nằm trong workspace, chưa commit.
- Task: A04-02 và A04-05 `IN_PROGRESS`. Chưa đạt nghiệm thu G0b/G3.
- Big Data chọn RedisDocumentStore và adapter đọc primary zone, không khởi tạo Firebase hoặc Adafruit qua factory/lifecycle; chế độ legacy vẫn yêu cầu cấu hình cloud. Health kiểm tra Redis bằng ping và báo Adafruit skipped.
- Adapter đọc Redis hash theo contract, trả thiếu khi không có dữ liệu hợp lệ, đọc trạng thái bơm từ hash quan sát. Điều khiển bơm bị từ chối cho đến khi có command/ACK thực; không ghi trạng thái giả.
- RedisDocumentStore hỗ trợ cây path, update và push bằng WATCH/MULTI. Key thử nghiệm `core:document_store:v1` không có TTL. Mọi tài liệu nằm chung một JSON tree, chỉ phù hợp dataset nhỏ; chưa phù hợp lưu telemetry/history khối lượng lớn, cần thiết kế lại theo partition trước khi dùng với stream. Không tuyên bố đã bền: cần Redis AOF, volume, backup và test khôi phục. Không có migration từ key `doc:*` của prototype chưa commit trước đó.
- Kiểm tra: `python3 -m unittest discover -s tests/unit -v` (9 pass, dùng fake/mocked services); `python3 -m unittest discover -s tests/contracts -v` (10 pass); `DATA_SOURCE=bigdata PYTHONPATH=services/core-operations python3 -c 'import main'` pass; `git diff --check` pass.
- Chưa chạy: lifecycle với Redis thật, test tranh chấp WATCH và restart/AOF, regression legacy với fake client đầy đủ, kiểm tra cache/stale và scheduler. Docker daemon trả permission denied; không có bằng chứng chạy stack hoặc pipeline. ConfigLoader còn phụ thuộc working directory; unit test từ root cảnh báo thiếu `config/`.
- Cần tiếp: interface SensorSource/ActuatorGateway/DocumentStore/TimeSeriesRepository và inject đầy đủ; hiệu chỉnh collector/cache theo freshness, hỗ trợ scope/zone; persistence và đồng thời trên Redis thật; Kafka commands/events, ACK/status và tránh nhiều scheduler. A01 chuẩn bị Redis AOF/volume; A02/A03 cung cấp pipeline và state thực.
