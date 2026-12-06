# ADR-0005: Thống kê theo ngày (B1) và metrics pipeline

- Trạng thái: chấp nhận (2026-12-06, A03-07, A04-06, A06-03). Contract: CQL 1.2.0, `redis_keys` 1.3.0, OpenAPI 1.5.0.
- Cập nhật 2026-12-06: B1 đọc silver (B0) thay cho `iot.sensor_readings`, xem
  [ADR-0007](0007-b0-silver-and-b1-source.md). Quyết định 1 bên dưới chỉ còn đúng với `--source cassandra`.
- Phạm vi: `bigdata/spark/batch/`, `bigdata/spark/streaming/pipeline_metrics.py`, `GET /api/bigdata/daily-stats`,
  `GET /api/bigdata/pipeline/metrics`, dashboard `/bigdata`.

## Bối cảnh

Kế hoạch (mục 7) cần `daily-stats` có completeness, số mẫu thực/kỳ vọng, timezone, dataset; và `pipeline/metrics`
có cửa sổ đo, không hiện số cũ như số hiện tại. Contract cũ chỉ có khung: bảng `sensor_daily_stats` không có TTL hay
dấu thời điểm tính, key `pipeline:metrics:latest` không nói ai ghi, ghi gì, bao lâu một lần. Bronze (Q1/HDFS), nguồn
dự kiến của batch, chưa có.

## Quyết định

1. **B1 đọc `iot.sensor_readings` (Q2) cho tới khi có bronze.** Dataset gọi là `live`, giữ trong 30 ngày (TTL của
   raw). Mỗi ngày địa phương đọc đúng các partition `(gh, zone, sensor, ngày UTC)` phủ ngày đó. Với UTC+7, mỗi ngày
   địa phương phủ 2 ngày UTC. Bộ lọc IN trên đủ cột partition key được connector đẩy xuống Cassandra, nên không quét
   cả bảng. Khi có bronze, B1 đổi nguồn; bảng đích và API giữ nguyên.
2. **`day` của `sensor_daily_stats` là ngày theo `topology.timezone`** (Asia/Ho_Chi_Minh). Các bảng khác vẫn dùng
   `day` = ngày UTC làm bucket.
3. **Công thức:**
   - `count`: số bản valid khác nhau, đếm theo `message_id`.
   - `expected_count = floor(số giây đã tính / period_s)`. Số giây đã tính là cả ngày với ngày đã qua, và tới lúc
     chạy với hôm nay (`is_partial = true`).
   - `completeness = min(count / expected_count, 1)`.
   - `pct_in_range`: tỷ lệ status `normal` trên số bản có status normal/warning/critical. Theo đúng luật catalog, kể
     cả giờ hoạt động của ánh sáng; null với `water_flow`.
   - Nhà kính không có bản nào trong ngày thì không ghi dòng nào: chưa triển khai, hoặc pipeline dừng cả ngày.
     Thiết bị im lặng trong nhà kính có dữ liệu được ghi `count = 0`.
   - Thời gian pipeline dừng (máy ngủ, rebuild) làm completeness giảm. Đây là chủ ý: completeness đo dữ liệu thực
     sự có trong kho.
4. **Lịch chạy tối thiểu:** service `spark_batch` dùng chung image Spark.
   - Tính hôm nay mỗi 15 phút (số tạm), chốt hôm qua sau 00:10 giờ địa phương.
   - Mỗi lần chạy là một `spark-submit` riêng, nên lúc chờ không giữ JVM.
   - Ngày cũ chạy tay: `make batch JOB=daily DATE=YYYY-MM-DD`.
   - DAG B0→B1→B2 có khóa và phụ thuộc vẫn là việc của A06-07.
5. **Metrics do driver Spark streaming ghi.**
   - Vòng lặp chính, mỗi 10 giây, đọc `query.recentProgress` và ghi lại cả hash `pipeline:metrics:latest`, cửa sổ
     60 giây.
   - Tốc độ vào và độ trễ lấy từ Q5; không cộng các query cùng đọc một topic.
   - Mẫu độ trễ (event_time, ingest_time) lấy trong cùng Spark job đếm chất lượng của Q5, nên không thêm job cho mỗi
     batch.
   - Redis lỗi chỉ ghi log, không dừng stream.
   - Không dùng `StreamingQueryListener`: callback py4j khó test, mà progress đã có sẵn trong driver.
6. **Không TTL trên key metrics.** API trả `status = stale` khi `updated_at` cũ hơn 30 giây. Dashboard làm mờ số
   liệu và ghi giờ cập nhật cuối.

## Hệ quả

- `sensor_daily_stats` cũ cần migration: `cassandra_init` chạy `packages/contracts/cql/migrations/*.cql` sau
  `schema.cql`. Migration dùng `ADD IF NOT EXISTS`, có từ Cassandra 4.1.
- p95 dùng `percentile_approx` với accuracy 10000.
- Metrics cho thấy độ trễ đầu-cuối thực tế: chờ trigger 5 giây cộng thời gian batch Q5 khoảng 3 giây, vì 4 query
  chia nhau `local[4]`. Muốn giảm: chia pool FAIR scheduler cho Q5, hoặc tách Spark ra nhiều executor.
