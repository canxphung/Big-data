# A04 — Bàn giao

> Cập nhật 2026-12-09: chế độ legacy Adafruit IO/Firebase đã bị xóa hẳn (quyết định Q5=C). `BigDataAdafruitAdapter` nay là `BigDataDeviceAdapter` (`src/adapters/bigdata/device_adapter.py`); các mục legacy bên dưới chỉ còn giá trị lịch sử.

- Base commit: `b4e1365`; thay đổi hiện nằm trong workspace, **chưa commit**.
- Task: A04-02 `DONE`; A04-03 `DONE`; A04-04 `DONE`; A04-05 `IN_PROGRESS`. Chưa đạt nghiệm thu G3.

## Hành vi đã thực hiện
- `src/core/ports.py`: Protocol `SensorSource`, `ActuatorGateway`, `DocumentStore`, `TimeSeriesRepository` (+ `SensorPoint`, `ReadingsPage`, `DependencyUnavailable`). Tên phương thức giữ nguyên với client legacy nên collector/bơm không phải viết lại.
- `ServiceFactory`: `create_sensor_source/actuator_gateway/document_store/time_series_repository`, `override()` để inject, `initialize_data_plane()` và `check_dependencies()` (Big Data chỉ cần Redis, `adafruit: skipped`; legacy cần thêm Adafruit). `create_firebase_client/create_adafruit_client` giữ làm alias deprecated.
- `main.py` không còn rẽ nhánh theo `DATA_SOURCE`. `/health` = readiness (503 khi dependency bắt buộc lỗi), thêm `/health/live` và `/health/ready`. Hình dạng response `/health` giữ nguyên.
- `IrrigationScheduler`, `WaterPumpController`, `BaseCollector` (+4 collector), `DataManager` nhận dependency qua constructor (mặc định lấy từ factory). Singleton `__new__` nhận `*args`; tham số chỉ có tác dụng ở lần khởi tạo đầu.
- `RedisLatestRepository` đọc latest theo `packages/contracts/redis_keys.json`; `water_level` là scope nhà kính. `query_readings` kiểm tra tham số rồi ném `DependencyUnavailable` (Cassandra thuộc A04-06), không trả rỗng.
- `BigDataAdafruitAdapter`: zone/greenhouse cấu hình được (`PRIMARY_GREENHOUSE_ID`/`PRIMARY_ZONE_ID`, mặc định gh01/z1), sửa thứ tự khớp tên (`soil_temperature` không còn bị khớp thành `temperature`), có bảng tên cho cả 10 sensor.
- Catalog builder sinh thêm `services/core-operations/config/sensor_catalog.py`; `CatalogSensorReading` lấy unit/scope/status từ catalog. Snapshot, collector và analyzer Big Data hỗ trợ đủ 10 sensor; legacy vẫn giữ 4 feed cũ.
- Collector dùng `feed_key` khi cần override, từ chối giá trị thiếu/không phải số/NaN/Infinity thay vì tạo số đo `0.0`. API `GET /api/sensors/snapshot` đã trả snapshot, smoke kiểm tra đủ 10 slot nullable khi chưa có telemetry.

## Lỗi đã sửa (phát hiện khi viết test)
1. Adapter Big Data trả `FeedData` (không có `.get`), trong khi `process_raw_data` đọc dict. Khi đó collector rơi vào nhánh `except` và tạo reading `value=0.0`; validator tính lại status nên reading này thành **CRITICAL**, timestamp = bây giờ, rồi bị cache như số đo mới. Nay adapter trả dict giống legacy; `BaseCollector` bỏ reading mang `metadata['error']` (không cache, không lưu).
2. Test cũ cho adapter khẳng định `.value == '0'`; nay là dict và giá trị đi qua float (`'0.0'`), test đổi sang so sánh số.

## Lệnh kiểm tra và kết quả thực tế
- `make test-all` — 40 unit tests pass, 1 skip (`Adafruit_IO`/paho chưa cài, nên chưa kiểm chứng `AdafruitIOClient` thỏa Protocol); 11 contract tests pass; Go gateway tests pass.
- `make config` — pass. `git diff --check` — pass.
- Live Redis (container tạm `redis:7-alpine`, AOF `always`, đã xóa sau khi chạy): `REDIS_TEST_URL=redis://127.0.0.1:16379/0 python3 -m unittest discover -s tests/integration -v` — 4 pass. Ghi lịch, `docker restart`, đọc lại: dữ liệu còn nguyên. Không có `REDIS_TEST_URL` thì 4 test skip.
- `DOCKER_BUILDKIT=0 make smoke` — PASS 6/6, evidence `artifacts/smoke/20261124-163312-18515dd7/report.json` (thư mục được ignore). Kiểm tra sáu service healthy, gateway/web, snapshot 10 sensor, register/login và access token, Redis AOF/config sau recreate, không lộ password/JWT trong log. Docker host thiếu Buildx nên lần chạy này dùng legacy builder; project cô lập, `down` không `-v`, volume được giữ nguyên.

## Interface/config đã đổi
- `IrrigationDecisionMaker` và `SystemConfigManager` nhận dependency qua constructor như các thành phần khác.
- `OptimizedDataManager` là alias tương thích của `DataManager`; không còn cache/singleton riêng. Timestamp dữ liệu/sự kiện dùng UTC, dữ liệu naive cũ được quy về UTC; scheduler vẫn so giờ địa phương.
- Env tùy chọn `PRIMARY_GREENHOUSE_ID`, `PRIMARY_ZONE_ID` đã có trong cả hai file cấu hình mẫu của core.
- `make test-integration` mới (skip nếu thiếu `REDIS_TEST_URL`).

## Lỗi còn mở
- Điều khiển bơm ở Big Data vẫn bị từ chối cho đến khi có command/ACK (A04-07). Log "Could not get pump state from Adafruit" vẫn xuất hiện ở mode Big Data (chỉ là câu chữ).
- RedisDocumentStore dùng một JSON tree chung, chưa phù hợp telemetry/history lớn; chưa có backup/restore. Chưa test tranh chấp với số worker lớn hơn 16 luồng.
- Chưa có regression legacy với Adafruit/Firebase thật (cần credentials, tách khỏi test mặc định).
- Một smoke stack cũ (`greenhouse-smoke-20261109-172138-5691d535`) vẫn chạy từ trước phiên này; không phải do phiên này tạo, chưa dừng.

## Dependency đang chờ
A04-05/A04-07 cần Kafka command/ACK từ A01/A02/A03; A04-06 cần Cassandra từ A01. A01 cần chuẩn bị Redis AOF/volume/backup cho profile chính thức.
