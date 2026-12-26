# Spark streaming

Đọc Kafka `iot.sensor.raw` bằng các query độc lập (Q2–Q5 chung một ứng dụng, Q1 ứng dụng riêng):

- **Q5 serving**: giá trị mới nhất của từng cảm biến vào Redis. Core đọc Redis qua
  `RedisLatestRepository`, nên `/api/sensors/snapshot` có số liệu thật.
- **Q2 raw**: mọi bản ghi hợp lệ vào Cassandra `iot.sensor_readings` (lịch sử 30 ngày, nguồn cho API
  readings và batch).
- **Q3 aggregate**: cửa sổ 1 phút đã chốt vào `iot.sensor_agg_1m` (mỗi bản tin, tức mỗi `(device_id, boot_id, message_id)`, đếm một lần).
- **Q4 alerts**: luật cảnh báo theo thiết bị → Kafka `iot.alerts` (alert.v1) và Cassandra `iot.alerts`.
- **Metrics pipeline**: mỗi 10 s driver ghi Redis `pipeline:metrics:latest` (cửa sổ 1 phút: tốc độ, độ trễ, tồn Kafka
  từng query).
- **Batch B0 → B1 → B2** (service `spark_batch`): B0 đưa bronze thành silver (chỉ bản valid, mỗi bản tin một dòng,
  ít file); B1 tính thống kê theo ngày từ silver vào `iot.sensor_daily_stats`; B2 tính feature theo giờ, tương quan,
  bất thường (z-score, KMeans) vào `/iot/gold/` và chấm cả B2 lẫn luật cảnh báo Q4 theo ground truth.
- **Q1 bronze** (ứng dụng riêng, service `spark_bronze`): mọi Kafka record, kể cả hỏng, invalid, trùng, trễ → Parquet
  trên HDFS `/iot/bronze/sensor_readings`.
- **Q6 archive** (cùng `spark_bronze`): ground truth của simulator → `/iot/bronze/ground_truth`; lệnh bơm, kết quả lệnh,
  mọi lần đổi trạng thái bơm → `/iot/bronze/irrigation_events`.
- **Backfill** (job có điểm dừng, chạy tay): topic `backfill.{run_id}.*` → `/iot/backfills/{run_id}/` (bronze, silver
  qua B0, gold khi chạy B2 `--backfill`), đối chiếu với manifest của bên sinh.
- **B3** (chạy tay hoặc hằng tuần): dự báo độ ẩm đất 30 phút tới của từng zone từ bin 5 phút
  (`gold/features_5m`), so persistence, LinearRegression, RandomForest, GBT; model và báo cáo vào
  `models/soil_moisture/{version}`. [Bản web](#b3-trên-web) chạy GBT trong trình duyệt cho khu mô phỏng.

Execution plan và lý do: [ADR-0004](../../docs/adr/0004-spark-stateful-execution-plan.md); B1 và metrics:
[ADR-0005](../../docs/adr/0005-daily-stats-and-pipeline-metrics.md); HDFS và Q1:
[ADR-0006](../../docs/adr/0006-hdfs-lake-and-q1-bronze.md); B0 và silver: [ADR-0007](../../docs/adr/0007-b0-silver-and-b1-source.md);
Q6: [ADR-0009](../../docs/adr/0009-q6-archive.md); B2: [ADR-0010](../../docs/adr/0010-b2-correlation-anomaly.md);
backfill: [ADR-0011](../../docs/adr/0011-backfill.md); B3: [ADR-0012](../../docs/adr/0012-b3-soil-moisture-forecast.md).
Thiết kế gốc: [docs/design/bigdata-design.md](../../docs/design/bigdata-design.md) mục 6.

| Thư mục | Nội dung |
| --- | --- |
| `common/catalog.py` | Đọc `packages/contracts/sensor_catalog.json` thành bảng để broadcast join (không cần Spark) |
| `common/schemas.py` | Schema Spark của `raw_envelope.v1` và `sensor_event.v1` |
| `common/transforms.py` | `parse_readings`: kiểm tra, tính status, chuẩn hóa thời gian; `latest_per_key` (Q5); `cassandra_rows` (Q2); `bronze_rows` (Q1); `ground_truth_rows`, `irrigation_rows` (Q6) |
| `streaming/redis_latest.py` | Ghi Redis theo `redis_keys.json` bằng Lua có điều kiện (không cần Spark) |
| `streaming/stream_processor.py` | Entrypoint `spark-submit`, các query Q2–Q5 với scheduler FAIR và local pool riêng cho Q5 |
| `streaming/verify_q2.py` | Đối chiếu Kafka ↔ Cassandra: bản valid nào thiếu, bản tin nào có nhiều dòng |
| `streaming/alert_rules.py` | Luật cảnh báo Q4 theo thiết bị, Python thuần (test không cần Spark) |
| `streaming/alert_stream.py` | Bọc luật cho `applyInPandasWithState` (state JSON, timeout processing-time) |
| `streaming/bronze_stream.py` | Entrypoint của `spark_bronze`: Q1 và Q6 → file sink Parquet trên lake, checkpoint trên lake |
| `streaming/verify_q6.py` | Đối chiếu Q6 với Kafka theo offset; nhãn ground truth ↔ bản tin cảm biến trong bronze |
| `streaming/verify_q1.py` | Đối chiếu bronze ↔ Kafka theo (partition, offset) và byte; đo số file, byte/dòng |
| `streaming/pipeline_metrics.py` | Metrics cửa sổ 1 phút từ `recentProgress` + mẫu độ trễ của Q5 → Redis (không cần Spark) |
| `common/lake.py` | Đường dẫn lake theo `lake.json`, đọc/ghi/liệt kê/xóa file qua Hadoop FileSystem |
| `batch/compact_and_clean.py` | B0: bronze một ngày UTC → silver (valid, loại trùng, mỗi nhà kính một file), manifest, dọn file mồ côi |
| `batch/daily_stats.py` | B1: một ngày địa phương → `iot.sensor_daily_stats` (count, completeness, p95, tỷ lệ trong ngưỡng) |
| `batch/correlation_anomaly.py` | B2: feature theo giờ, tương quan, z-score/KMeans của một ngày địa phương → gold, báo cáo JSON |
| `batch/anomaly_eval.py` | Đối chiếu cờ B2 và cảnh báo Q4 với ground truth: nhãn, phạm vi, tolerance, precision/recall (không cần Spark) |
| `batch/backfill_ingest.py` | Nạp một lượt backfill: Kafka → bronze → B0 silver dưới `/iot/backfills/{run_id}`, đối chiếu manifest |
| `batch/train_soil_moisture.py` | B3: silver → `gold/features_5m`, mẫu t → t + 30 phút, chia theo ngày + purge, persistence/LR/RF/GBT, model + báo cáo |
| `batch/scheduler.py` | Lịch của `spark_batch`: DAG B0 → B1 → B2 hằng ngày, B3 hằng tuần, retry/backoff, trạng thái lưu lại; CLI `run-day`, `run`, `status` |
| `batch/joblock.py` | Khóa batch (`flock` trên volume `batch_state`) dùng chung giữa scheduler và mọi job chạy tay |
| [infra/spark](../../infra/spark/) | Image `spark:3.5.7-python3` + connector Kafka (sha256 ghim trong `connectors.txt`) |

## Chạy

```bash
make up MODE=pipeline                 # simulator → MQTT → bridge → Kafka → Spark → Redis
make up MODE=bigdata PIPELINE=1       # thêm web/gateway/auth/core
docker compose --profile pipeline logs -f spark_streaming
docker compose --profile pipeline exec redis redis-cli hgetall gh:gh01:z:z1:latest:temperature
```

Spark UI: `http://localhost:${SPARK_UI_PUBLISH_PORT:-4040}` (tab Structured Streaming).

## Batch B0 → B1 → B2

```bash
docker compose --profile pipeline logs -f spark_batch     # mỗi 15 phút: B0 rồi B1; chốt hôm qua sau 00:10; B2 sau 01:00
make batch-status                                          # khóa, trạng thái, chu kỳ cuối, 15 job gần nhất
make rerun-day DATE=2026-12-05 [FORCE=1 JOBS=b0,b1,b2]     # chạy lại một ngày địa phương theo DAG
make batch JOB=compact DATE=2026-12-05 [FORCE=1]           # B0 một ngày UTC; FORCE=1 ghi lại dù bronze không đổi
make batch JOB=daily DATE=2026-12-05                       # B1 một ngày địa phương (today/yesterday cũng được)
docker compose --profile pipeline exec namenode hdfs dfs -cat /iot/silver/_manifests/sensor_readings/date=2026-12-05.json
curl "localhost:8001/api/bigdata/daily-stats?gh=gh01&sensor_type=temperature&zone=z1&days=7"
```

**Lịch** ([ADR-0013](../../docs/adr/0013-batch-dag-lock.md)):

- B2 cho hôm qua chỉ chạy khi B0 của chu kỳ thành công và B1 đã chốt hôm qua. B3 chạy mỗi thứ Hai 02:00; chưa đủ
  14 ngày có dữ liệu thì tuần đó ghi `insufficient_data`.
- **Retry:** job lỗi được thử lại trong chu kỳ, rồi chờ 15 phút × 2^(lần lỗi − 1), tối đa 4 giờ.
- **Khóa:** scheduler và mọi `make batch`, `make b3`, `make rerun-day`, nạp backfill, B2 backfill dùng chung một khóa
  (`flock` trên volume `batch_state`). Job tay chờ khóa; scheduler thấy khóa bận thì thử lại sau 30 s.
- **Trạng thái:** lưu trong volume, nên khởi động lại không chạy lại việc đã xong, và lần chạy tay cũng được tính.

**B0** (ngày UTC, partition `date` của bronze): giữ bản valid, mỗi `(device_id, boot_id, message_id)` giữ lần nhận đầu tiên (`copies` = số
bản trong bronze), ghi đè động `(date, greenhouse_id)`, mỗi partition một file. Mỗi lần chạy xét lại
`B0_LOOKBACK_DAYS` ngày gần nhất để nhận bản tới trễ; ngày có tập file bronze không đổi so với manifest được bỏ qua.
Xóa file bronze ngoài `_spark_metadata` cũ hơn `B0_ORPHAN_MIN_AGE_S`. Scheduler chỉ chạy B1 khi B0 thành công, và tính
lại các ngày địa phương có dữ liệu tới trễ. Đối chiếu ngày 05/12: 568.665 dòng silver, 3 file, 31 MB (55 byte/dòng).

**B1** (ngày địa phương):

`day` là ngày theo `topology.timezone`. completeness = min(số bản valid khác nhau / floor(số giây đã tính /
period_s), 1); pipeline dừng thì completeness giảm theo. Upsert theo `((gh, sensor), day, zone)`: chạy lại cùng ngày
không cộng dồn. Nguồn mặc định là silver; `--source cassandra` đọc `iot.sensor_readings` để đối chiếu. Ngày 05/12, hai
nguồn cho cùng 111 dòng, khớp từng trường; gh01/z1/temperature 4.819, bằng số cqlsh đếm trên 2 partition UTC.

**B2** (ngày địa phương, cửa sổ `B2_WINDOW_DAYS` ngày):

```bash
make batch JOB=anomaly DATE=2026-12-06                     # hôm nay cũng chạy được (số tạm, is_partial)
docker compose --profile pipeline exec namenode hdfs dfs -cat /iot/gold/_reports/b2/day=2026-12-06.json
```

| Bảng gold | Nội dung |
| --- | --- |
| `hourly_features` | Mỗi (nhà kính, zone, giờ): mean/std/min/max/n/coverage của 10 cảm biến; mực nước join theo nhà kính; thiếu thì n = 0, mean null |
| `correlation` | Pearson theo cặp trên mean theo giờ, từng zone và gộp (`*`), kèm số giờ dùng được |
| `anomalies` | Cờ `zscore_local`, `zscore_level`, `kmeans` của ngày, kèm nhãn khớp (`gt_match`) |
| `anomaly_evaluation` | precision/recall/F1 (FPR cho zone-giờ) của ba phương pháp và của luật Q4 |

`zscore_local` so mỗi bản tin với hai bản kề (bước nhảy thật như bơm bật không bị đánh dấu); `zscore_level` là cách
của thiết kế (so với trung bình 1 giờ), giữ làm mốc. Chỉ chấm các lượt simulator có nhãn. Ngày 06/12 (tạm, 1.027.646
bản): luật Q4 bắt 51/51 đơn vị nhãn, precision 0,87 (8 cảnh báo sai là `device_silent` lúc deploy simulator);
`zscore_local` recall spike 204/206, 233 cờ đều khớp nhãn (spike precision 0,88); `zscore_level` spike precision 0,28;
KMeans theo giờ 0/6 zone-giờ có lỗi kéo dài (lỗi chỉ 3–15 phút). Chạy 147 s, RAM container đỉnh 1,39 GB.

## B3: dự báo độ ẩm đất 30 phút tới

Chạy tay (lịch hằng tuần thuộc A06-07), trên một lượt backfill hoặc trên các ngày đã xong của lake realtime:

```bash
make b3 RUN_ID=bf-30d                                      # mọi ngày của lượt; ~4 phút
make b3 TO=yesterday WINDOW=14                             # lake realtime: 14 ngày tới hôm qua
docker compose --profile pipeline exec namenode hdfs dfs -ls /iot/backfills/bf-30d/models/soil_moisture
```

- **`gold/features_5m`:** mỗi (nhà kính, zone, bin 5 phút) một dòng, mean/n của 10 cảm biến và số bản có nước
  chảy.
- **Mẫu:**
  - dự báo phát lúc cuối bin hiện tại; nhãn là độ ẩm của bin bắt đầu đúng 30 phút sau;
  - thiếu bin thì không có nhãn, không trượt sang bin khác;
  - feature chỉ từ quá khứ: lag 5/15/30 phút, khí hậu, giờ trong ngày, tỷ lệ bơm, số phút từ lần tưới gần nhất.
- **Chia tập và chọn mô hình:**
  - theo ngày: test 20 % số ngày cuối, validation 15 %; purge ở biên tập;
  - persistence, LinearRegression, RandomForest, GBT. Ba mô hình học Δ 30 phút trong một Pipeline có Imputer;
  - chọn tham số trên validation, fit lại train + validation, chấm test một lần.
- **Đầu ra** `models/soil_moisture/{version}`: Pipeline, dự báo trên test và `report.json`.

Trên `bf-30d` (giả lập, train 19 ngày, test 6 ngày), RMSE trên test:

| Mô hình | RMSE |
| --- | --- |
| persistence | 2,128 |
| LinearRegression | 1,768 |
| RandomForest | 1,016 |
| GBT | 0,992 |

MAE giảm từ 0,406 xuống 0,168. Phần lớn chênh lệch RMSE nằm ở khoảng 2 % thời gian quanh lúc tưới. Lúc không tưới,
MAE của cây bằng khoảng một nửa persistence, nhưng RMSE cao hơn (ADR-0012). Job chạy 240 s, RAM đỉnh 1.670 MiB.

### B3 trên web

Mở một khu mô phỏng ở `/zones/gh01/z2`, chọn **Xem dự báo**. Web tải [mô hình GBT](../../apps/web/src/models/soilMoisture.json)
khi mở dự báo, lấy số đo Q2 từ `/bigdata/readings` và tính trong trình duyệt. Mỗi lượt đọc 35 phút độ ẩm đất và lưu lượng,
cùng 5 phút gần nhất của sáu cảm biến môi trường. Mốc phát là cuối khoảng 5 phút đã khép theo giờ máy chủ, chờ thêm
30 giây để ghi dữ liệu. Ví dụ, với mốc 09:25, giá trị dự báo là độ ẩm trung bình từ 09:50 đến trước 09:55.
Khi đang mở, dự báo tự cập nhật theo mốc mới. Đóng khung hoặc đổi khu sẽ hủy yêu cầu cũ.

Mỗi khoảng 5 phút cần ít nhất 80% số mẫu theo chu kỳ của catalog. Mẫu trùng mã được đếm một lần.
Web ẩn dự báo khi số đo độ ẩm hoặc lưu lượng đã cũ, khu tạm ngừng, lịch sử bị thiếu hoặc có dữ liệu phát lại.
Kết quả chỉ để tham khảo. Lệnh bơm và gợi ý tưới theo quy tắc hoạt động độc lập.

**Phân biệt hai lần thử nghiệm.** Kết quả `bf-30d` phía trên và trong báo cáo thuộc lần đánh giá 30 ngày.
Bản web `20261014-2c16cf0ac0` là lần chạy riêng với `greenhouse_sim` và cùng quy trình B3, 1 nhà kính,
4 khu, seed 42, không chèn lỗi. Lần này dùng lịch sử 35 phút cho biến thời gian từ lần tưới gần nhất để giới hạn
dung lượng đọc. Từ 6.733.440 số đo trong 14 ngày, chia 9/2/3 ngày theo thứ tự thời gian, sau khi loại mẫu sát
ranh giới còn 10.316/2.252/3.404 mẫu. GBT gồm 50 cây sâu tối đa 4, được chọn trước cho web và phải vượt
phương án giữ nguyên trên tập thẩm định. RMSE trên tập kiểm thử tính theo điểm phần trăm độ ẩm.

| Phạm vi kiểm thử | Số mẫu | Giữ nguyên | GBT |
| --- | ---: | ---: | ---: |
| Toàn bộ | 3.404 | 1,915 | 0,591 |
| Quanh lúc tưới | 46 | 16,303 | 4,960 |
| Ngoài các khoảng trên | 3.358 | 0,274 | 0,132 |

Mở [biểu đồ kiểm thử ngoại tuyến](../../docs/reports/du-bao-do-am.html) trong trình duyệt, chọn khu và ngày rồi kéo thanh thời gian.
Dữ liệu kiểm thử này nằm riêng trong tài liệu. Mô hình phân phối cho web chỉ chứa tham số và thông tin đánh giá.
Mô hình chưa được kiểm chứng trên dữ liệu đất thực địa.

**Tạo lại mô hình từ thư mục gốc.** Dùng Python 3.10, Java, PySpark 3.5.7, NumPy 1.26, PyArrow và Node.js.
Chọn thư mục đầu ra mới. Script tạo dữ liệu mô phỏng cục bộ, ghi các cột Silver mà B3 cần dùng và gọi `train()`.
Có thể thêm `--reuse-silver` để huấn luyện lại với bộ mô phỏng đã tạo xong.

```bash
SPARK_LOCAL_IP=127.0.0.1 PYSPARK_SUBMIT_ARGS='--master local[3] --driver-memory 2g pyspark-shell' \
  python3 bigdata/spark/batch/train_web_forecast.py artifacts/forecast-web-rebuild
cat artifacts/forecast-web-rebuild/models/soil_moisture/*/report.json
```

Kiểm tra chỉ số, phiên bản và dự báo mẫu trước khi thay `apps/web/src/models/soilMoisture.json` bằng
`artifacts/forecast-web-rebuild/soilMoisture.json`. Khi thay mô hình, đối chiếu lại mẫu chuẩn của Spark
trong `apps/web/tests/soilForecast.test.mjs`, chạy `npm test` và `npm run build` trong `apps/web`.
Lịch huấn luyện trên HDFS chưa tự động thay mô hình của bản web.

## Xử lý mỗi micro-batch (5 s)

1. Parse envelope; chỉ parse payload khi `payload_encoding = text`.
2. Kiểm tra theo thứ tự, gắn lỗi đầu tiên vào `error_reason`, `quality = invalid`:
   `invalid_envelope`, lỗi parse của bridge (`invalid_json`, …), `invalid_schema` (thiếu field
   hoặc sai kiểu), `unsupported_schema_version`, `unknown_sensor_type`, `scope_mismatch`,
   `unit_mismatch`, `out_of_range`, `naive_timestamp`, `invalid_timestamp`, `future_event` (event_time
   sau `ingest_time` của bridge quá `MAX_FUTURE_S`, mặc định 60 s; so với ingest_time chứ không với giờ chạy, nên đọc
   lại cùng record lúc nào cũng cho cùng kết quả, ADR-0006).
3. Status theo catalog (critical → warning → normal). Ánh sáng ngoài khung 07:00–17:00 giờ
   nhà kính (`topology.timezone` của catalog) là `normal`. `water_flow` là `unknown`, vì quy tắc của nó cần trạng thái bơm cùng
   thời điểm, mà luồng này chưa có.
4. `max_by` lấy bản valid mới nhất mỗi (gh, zone, sensor) theo `(event_time, seq, message_id)`.
5. Ghi Redis: mỗi key một lệnh Lua, chỉ ghi khi `event_time` mới hơn, hoặc bằng nhau mà `seq` lớn hơn
   (quy tắc của contract). Thêm zone vào `gh:{gh}:active_zones`. Key không có TTL; độ mới do client
   tính theo `stale_after_s` của catalog.

Bản ghi invalid không vào Redis; số lượng theo `error_reason` có trong log mỗi batch.

## Q2: Cassandra `iot.sensor_readings`

Cùng `parse_readings`, rồi `cassandra_rows` lấy bản valid và ghi bằng Spark Cassandra Connector
(append = upsert). Khóa `((greenhouse_id, zone_id, sensor_type, day), event_time, message_id)` có
`message_id`, nên batch chạy lại hay bản tin trùng (at-least-once) chỉ ghi đè đúng dòng cũ với cùng giá
trị: không cần state dedup trong Spark. Cảm biến scope nhà kính lưu `zone_id = '_greenhouse'`, `day`
là ngày UTC của `event_time`, `source` lấy từ payload (ADR-0002).

```bash
docker compose --profile pipeline exec cassandra cqlsh -e \
  "SELECT event_time, value, status FROM iot.sensor_readings WHERE greenhouse_id='gh01' AND zone_id='z1'
   AND sensor_type='temperature' AND day='2026-12-05' LIMIT 5"
# Đối chiếu Kafka ↔ Cassandra (container riêng, thoát 0 khi thiếu = 0 và trùng = 0):
docker compose --profile pipeline run --rm --no-deps spark_streaming \
  /opt/spark/bin/spark-submit --master 'local[2]' /opt/app/streaming/verify_q2.py --window-min 60
```

Đã đo trên stack thật (2026-12-05): lần chạy đầu từ `earliest` ghi 217.997 bản ghi (đọc bù khoảng
16.000 dòng/s, batch 50.000); `verify_q2` trên 48 giờ: thiếu 0, trùng 0. Ghi lại toàn bộ 219.830 dòng
từ Kafka lần nữa (giả lập replay) chỉ làm bảng tăng đúng bằng dữ liệu mới đến trong lúc chạy; đối
chiếu lại vẫn thiếu 0, trùng 0. Restart container: Q2 đọc tiếp từ checkpoint (batch 27 → 28).

## Q3: `iot.sensor_agg_1m`

Bản valid → watermark 2 phút → `dropDuplicatesWithinWatermark(event_key)`, `event_key` gói
`(device_id, boot_id, message_id)`, → cửa sổ tumbling 1 phút (append mode)
→ avg/min/max/stddev/count, `is_final = true`.

- **Chỉ ghi cửa sổ đã chốt.** Độ trễ khoảng 1 phút + watermark; phút đang chạy xem ở raw/latest.
- **Bản ghi trễ hơn watermark** bị bỏ ở speed layer. Mỗi phút log một dòng `tiến độ q3_agg_1m: watermark …, bỏ vì trễ …`.
- **Lần chạy đầu** đọc từ `earliest`.
- **Đã đo:** 11 cửa sổ mẫu (thời gian thực, gần đây, hôm trước) khớp raw Q2 về count, avg, min, max.

## Q4: cảnh báo

Bản ghi cảm biến (cả invalid, từ `latest`) được union với trạng thái bơm (`iot.actuator.state`, từ `earliest`), rồi chạy `applyInPandasWithState` theo thiết bị.

| Rule | Điều kiện | Mức |
| --- | --- | --- |
| threshold | status warning/critical theo catalog, giữ ≥ 3 bản ghi liên tiếp mới đổi mức | theo status |
| out_of_range | bản ghi ngoài valid_range; phục hồi khi có bản hợp lệ | warning |
| stuck_sensor | ≥ 10 bản ghi trong 10 phút không đổi, nằm trong (valid_min, valid_max) | warning |
| device_silent | không có bản ghi trong `stale_after_s` (timeout processing-time, chạy cả khi không có dữ liệu) | warning |
| pump_no_flow | bơm ON ≥ 30 s, trung bình water_flow < 0,5 L/min | critical |
| leak | bơm OFF ≥ 30 s, trung bình water_flow > 0,5 L/min | warning |

- **Mỗi episode một `alert_id`** = hash(thiết bị, rule, lúc bắt đầu). Kafka nhận từng transition (`opened`, `changed`, `resolved`); Cassandra giữ trạng thái mới nhất của episode.
- **Trạng thái bơm** lấy theo event_time của từng bản ghi lưu lượng.

```bash
docker compose --profile pipeline exec kafka /opt/kafka/bin/kafka-console-consumer.sh \
  --bootstrap-server localhost:9092 --topic iot.alerts --from-beginning --max-messages 5
docker compose --profile pipeline exec cassandra cqlsh -e \
  "SELECT event_time, rule, severity, resolved, message FROM iot.alerts WHERE greenhouse_id='gh01' AND day='2026-12-05'"
```

**Đã đo trên stack thật:**
- Dừng simulator 45 giây: mở 75 `device_silent`; bật lại: đóng hết.
- Bơm báo ON mà không có nước: `pump_no_flow` critical sau 54 giây theo đồng hồ thật.
- 12 cảnh báo độ ẩm khớp schema `alert.v1`.
- `leak` mới được unit test (simulator chưa chèn lỗi rò, A02-03).

## Q1: bronze trên HDFS

Ứng dụng Spark riêng (service `spark_bronze`, `local[2]`, driver 1 GB), không chung với Q2–Q5: lake hỏng không dừng
phần phục vụ, và Q1 không tranh nhịp 5 s. Schema: `packages/contracts/lake.json`.

- Mỗi Kafka record ra đúng một dòng: không lọc, không loại trùng. Có `kafka_topic/partition/offset/timestamp/key`,
  `raw_value` (nguyên byte của record, gồm payload gốc), các cột parse sẵn và `quality`/`status`/`error_reason` theo
  cùng luật với Q2–Q5.
- Partition `date` = ngày UTC của event_time (bản trễ nằm đúng ngày của nó); event_time không dùng được (thiếu
  timezone, tương lai, JSON hỏng) thì theo ngày nhận. `sensor_type` = loại trong catalog, còn lại `_unknown`.
- File sink gốc: file chỉ tính là đã ghi khi có trong `_spark_metadata`; đọc bằng `spark.read.parquet`. Checkpoint
  `/iot/checkpoints/q1_bronze` nằm cùng lake.
- Lần đầu đọc từ `earliest` (lấy lại lịch sử còn trong Kafka), `failOnDataLoss = true`, trigger 60 s. Gom theo
  partition trước khi ghi: mỗi batch một file cho mỗi (date, sensor_type).

```bash
docker compose --profile pipeline logs -f spark_bronze         # mỗi batch: số record, thời gian, offset
docker compose --profile pipeline exec namenode hdfs dfs -ls /iot/bronze/sensor_readings
make verify-bronze LAST=50000                                    # JSON: offset trùng/thiếu, so byte với Kafka, file
```

Đối chiếu ngày 06/12: đọc bù 1.125.756 record trong 6 batch; so cả 1.125.756 offset với Kafka: 0 thiếu, 0 thừa, 0
khác byte, 0 offset trùng. 163 byte/dòng kể cả `raw_value` (segment Kafka khoảng 280 byte/record). Batch chết giữa lúc
ghi để lại file ngoài `_spark_metadata`; `verify_q1.py` đếm chúng là `orphan_files`, Spark không đọc chúng.

## Q6: archive ground truth và lịch sử tưới

Hai query trong `spark_bronze`, trigger 5 phút, đọc từ `earliest`, mỗi query một checkpoint trên lake:

- `q6_ground_truth`: `iot.sim.ground_truth` → `bronze/ground_truth` (partition `date` của `start_time`). Nhãn parse lỗi
  vẫn giữ (`raw_value`, `quality = invalid`); `details` lưu chuỗi JSON. `failOnDataLoss = true`.
- `q6_irrigation_events`: `iot.actuator.commands` (`kind = command`, core ghi thẳng `pump_command.v1`),
  `iot.actuator.results` (`result`), `iot.actuator.state` (`state`, mọi lần đổi trạng thái; Kafka compact nên chỉ lake
  còn lịch sử) → `bronze/irrigation_events` (partition `date`, `kind`). `failOnDataLoss = false` vì topic compacted.

```bash
make verify-archive [RUN_ID=<run_id simulator>]   # offset ↔ Kafka; nhãn ↔ bản tin cảm biến trong bronze
```

HDFS UI: `http://localhost:${HDFS_UI_PUBLISH_PORT:-9870}` (Utilities → Browse the file system). Spark UI của Q1:
`http://localhost:${SPARK_BRONZE_UI_PUBLISH_PORT:-4041}`.

## Bảo đảm

- Checkpoint offset Kafka ở volume `spark_checkpoints` (`/checkpoints/q5_serving`,
  `/checkpoints/q2_raw_cassandra`), mỗi query một thư mục. Restart đọc tiếp từ checkpoint; batch chạy
  lại hay bản tin trễ không làm latest lùi thời gian và không tạo dòng Cassandra trùng.
- `Q2_STARTING_OFFSETS=earliest` (lần chạy đầu) lấy lại lịch sử còn trong Kafka (7 ngày). Q2 dùng
  `failOnDataLoss=true`: offset đã hết retention nghĩa là mất lịch sử thật, nên query dừng để người vận
  hành biết; đặt `Q2_FAIL_ON_DATA_LOSS=false` nếu chấp nhận khoảng trống đó.
- Một query lỗi thì cả tiến trình thoát mã ≠ 0 và container khởi động lại; hai query đọc tiếp từ
  checkpoint riêng.
- `Q5_STARTING_OFFSETS=latest` chỉ có tác dụng ở lần chạy đầu (chưa có checkpoint): bỏ qua backlog,
  vì serving chỉ cần bản mới nhất. `failOnDataLoss=false` cùng lý do.
- Redis hoặc Cassandra lỗi thì batch lỗi, query dừng, container khởi động lại và chạy lại batch đó.
- Healthcheck dựa trên file heartbeat, file này được chạm mỗi 10 s khi query còn chạy. Kafka ngừng
  thì query vẫn chạy và chờ, nên container vẫn healthy; xem `/api/bigdata/pipeline/metrics`, log hoặc Spark UI.
- Máy host ngủ rồi thức: lời gọi Kafka đang dở (`position`, `listOffsets`) quá hạn ngay vì đồng hồ nhảy (timeout 60 s) và `HeartbeatReceiver` gỡ executor sau > 120 s im lặng (`RpcEndpointNotFoundException`), làm query dừng, container tự restart từ checkpoint và bộ đếm `total_*` về 0. Đã tái hiện bằng `docker pause` 10 phút trên stack test cô lập (`docs/reports/host-sleep.md`): cả mặc định `local[4]`/`local[2]` lẫn `local[4,4]`/`local[2,4]` đều restart (`restart_count` 0 → 1, `total_ingested` reset theo `started_at` mới) vì Spark vẫn hủy executor khi heartbeat quá `120.000 ms` và vẫn tắt query khi driver lỗi `listOffsets`. Giữ nguyên `local[4]` / `local[2]`; phục hồi sau ngủ là restart container + đọc tiếp checkpoint.
- Hai ứng dụng Spark streaming chạy scheduler FAIR; job của Q5 nằm ở pool riêng `q5_serving`.

## Cấu hình

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `KAFKA_BOOTSTRAP_SERVERS`, `KAFKA_SENSOR_TOPIC` | `kafka:9092`, `iot.sensor.raw` | Nguồn |
| `REDIS_HOST`/`PORT`/`DB`/`PASSWORD` | `redis`/`6379`/`0`/trống | Đích, cùng DB với core |
| `GREENHOUSE_TZ` | theo catalog | Ghi đè múi giờ khung hoạt động của ánh sáng; mặc định `topology.timezone` |
| `Q5_STARTING_OFFSETS` | `latest` | Lần chạy đầu: `latest` hoặc `earliest` |
| `TRIGGER_INTERVAL`, `MAX_OFFSETS_PER_TRIGGER` | `5 seconds`, `200000` | Micro-batch |
| `MAX_FUTURE_S` | `60` | Ngưỡng `future_event` |
| `CHECKPOINT_DIR` | `/checkpoints` | Thư mục checkpoint |
| `Q5_ENABLED`, `Q2_ENABLED` | `true` | Bật/tắt từng query |
| `CASSANDRA_HOST`/`PORT`, `CASSANDRA_KEYSPACE`, `CASSANDRA_READINGS_TABLE` | `cassandra`/`9042`, `iot`, `sensor_readings` | Đích của Q2 |
| `CASSANDRA_USERNAME`/`PASSWORD` | trống | PasswordAuthenticator; đặt cả hai hoặc bỏ trống cả hai. Dùng chung cho Q2–Q4, B1, B2 ([common/cassandra_conf.py](common/cassandra_conf.py)) |
| `CASSANDRA_SSL`, `CASSANDRA_SSL_CA_FILE` | `false`, trống | TLS tới Cassandra. CA dạng PEM được đổi sang truststore JKS bằng `keytool` lúc tạo SparkSession; trống = kho CA của JVM. Connector 3.5.1 không kiểm hostname (chỉ kiểm CA) và mặc định chỉ có cipher CBC đã bị JDK 11 tắt, nên code đặt sẵn danh sách TLS 1.3/ECDHE-GCM |
| `Q2_STARTING_OFFSETS` | `earliest` | Lần chạy đầu của Q2 |
| `Q2_MAX_OFFSETS_PER_TRIGGER` | `50000` | Kích thước batch tối đa khi đọc bù |
| `Q2_FAIL_ON_DATA_LOSS` | `true` | Dừng khi offset đã hết retention (Q3 dùng chung) |
| `Q3_ENABLED`, `Q3_STARTING_OFFSETS`, `Q3_WATERMARK` | `true`, `earliest`, `2 minutes` | Q3 aggregate |
| `Q4_ENABLED`, `Q4_STARTING_OFFSETS` | `true`, `latest` | Q4 alerts (trạng thái bơm luôn từ earliest) |
| `KAFKA_STATE_TOPIC`, `KAFKA_ALERTS_TOPIC` | `iot.actuator.state`, `iot.alerts` | Topic của Q4 |
| `DAILY_STATS_INTERVAL_S`, `DAILY_STATS_FINALIZE_AFTER` | `900`, `00:10` | Lịch B0 → B1 (service `spark_batch`) |
| `DAILY_STATS_SOURCE` | `silver` | Nguồn của B1: `silver` hoặc `cassandra` |
| `B0_LOOKBACK_DAYS`, `B0_ORPHAN_MIN_AGE_S` | `2`, `3600` | Số ngày UTC trước hôm nay B0 xét lại; tuổi tối thiểu để xóa file mồ côi |
| `B2_RUN_AFTER`, `B2_TIMEOUT_S`, `B2_WINDOW_DAYS` | `01:00`, `2400`, `7` | B2 cho hôm qua sau giờ này (`off` để tắt); cửa sổ feature/tương quan/KMeans |
| `B2_Z_THRESHOLD`, `B2_MIN_TRAILING`, `B2_SIGMA_FLOOR_FRAC` | `4`, `10`, `0.001` | Ngưỡng z; số bản tối thiểu trong 1 giờ trước; sàn độ lệch chuẩn theo độ rộng valid_range |
| `B2_K_MIN`, `B2_K_MAX`, `B2_KMEANS_QUANTILE`, `B2_KMEANS_MIN_ROWS`, `B2_KMEANS_MIN_CLUSTER_FRAC`, `B2_SEED` | `4`, `8`, `0.99`, `100`, `0.02`, `42` | KMeans: k theo silhouette, ngưỡng phân vị khoảng cách, cụm nhỏ không làm chuẩn |
| `B3_RUN_AT`, `B3_TIMEOUT_S` | `mon 02:00`, `3600` | Lịch tuần của B3 trong scheduler (`off` để tắt) |
| `B3_WINDOW_DAYS`, `B3_MIN_DAYS_WITH_DATA` | `14`, `14` | B3 trên lake realtime: số ngày tính tới `--to` (backfill: mọi ngày của lượt); ít ngày có dữ liệu hơn thì không học (mã thoát 3) |
| `BATCH_RETRIES`, `BATCH_RETRY_DELAY_S`, `BATCH_MAX_BACKOFF_S` | `1`, `60`, `14400` | Số lần thử lại trong chu kỳ và khoảng cách; trần backoff giữa các chu kỳ của B2/B3 |
| `BATCH_LOCK_WAIT_S`, `BATCH_STATE_DIR` | `7200`, `/var/lib/batch` | Thời gian job tay chờ khóa (hết thì mã 75); thư mục khóa, `state.json`, `status.json`, `history.jsonl` |
| `BATCH_ALERT_WEBHOOK_URL` | trống | Webhook nhận cảnh báo khi job batch lỗi; URL không được ghi vào log |
| `BRONZE_RETENTION_DAYS`, `SILVER_RETENTION_DAYS`, `RETENTION_RUN_AFTER` | `365`, `0`, `03:00` | Retention hằng ngày dưới khóa batch, theo ngày UTC của partition; `0` = giữ, khác 0 thì ≥ 30; chạy tay `make batch JOB=retention` |
| `B3_TEST_FRACTION`, `B3_VALIDATION_FRACTION` | `0.2`, `0.15` | Tỷ lệ số ngày cuối cho test, rồi validation (làm tròn, mỗi tập ≥ 1 ngày) |
| `B3_LOOKBACK_S`, `B3_IRRIGATING_FRACTION`, `B3_SEED` | `10800`, `0.5`, `42` | Trần `minutes_since_irrigation` và khoảng purge phía trước; bin đang tưới; seed RF/GBT |
| `LAKE_URI`, `LAKE_REPLICATION` | `hdfs://namenode:8020/iot`, `1` | Lake của Q1 (`s3a://`, `gs://` cũng được nếu image có connector); số bản sao HDFS khi ghi |
| `Q1_STARTING_OFFSETS`, `Q1_MAX_OFFSETS_PER_TRIGGER`, `Q1_TRIGGER_INTERVAL` | `earliest`, `200000`, `60 seconds` | Q1 bronze |
| `Q1_FAIL_ON_DATA_LOSS` | `true` | Dừng khi offset đã hết retention |
| `Q6_ENABLED`, `Q6_TRIGGER_INTERVAL` | `true`, `5 minutes` | Q6 archive |
| `KAFKA_GROUND_TRUTH_TOPIC`, `KAFKA_COMMAND_TOPIC`, `KAFKA_RESULT_TOPIC`, `KAFKA_STATE_TOPIC` | `iot.sim.ground_truth`, `iot.actuator.commands`, `iot.actuator.results`, `iot.actuator.state` | Nguồn của Q6 |

## Test

```bash
make test-bigdata   # phần không cần Spark; test Spark và Lua tự bỏ qua
make test-spark     # build image, chạy test transform Spark bên trong image
# Lua với Redis thật, dùng container tạm (test chạy FLUSHDB trên DB đó):
docker run --rm -d -p 127.0.0.1:16379:6379 --name redis-test redis:7.2.4
REDIS_TEST_URL=redis://127.0.0.1:16379/15 python3 -m unittest bigdata/tests/test_redis_latest.py -v
docker rm -f redis-test
```

## Chưa làm

- `iot.sensor.deadletter` và `iot.irrigation.events` chưa có producer/contract; forecast serving/API chờ A00 duyệt
  [đề xuất contract](../../docs/agents/proposals/forecast-dlq-irrigation-events.md).
- Retention bronze/silver đã có job và lịch, nhưng chưa chạy xóa thật trên HDFS; silver mặc định `0` = giữ vĩnh viễn.
  Bronze là output file sink: xóa thư mục không sửa `_spark_metadata`, nên chỗ đọc bronze nào cũng phải dùng
  `bronze_schema` và lọc `date` (B0, verify_q1 đã làm; test Spark kiểm B0 sau khi xóa ngày cũ nhất). Chưa giảm file nhỏ
  của chính bronze. Metrics Q1/Q6 đã ghi chung vào dashboard, chưa kiểm lại trên stack thật sau sửa.
- Khóa batch chỉ có tác dụng trên một máy (cùng volume); lake dùng chung giữa nhiều máy cần khóa ở mức lake.
- B2: KMeans theo giờ chưa bắt được lỗi 3–15 phút; chưa có bộ phát hiện cho stuck/dropout ngoài luật Q4.
- B3 đã chạy tay/theo lịch tuần nhưng chưa có serving (nạp model, ghi `soil_moisture_forecast`, forecast API).
- Aggregate tạm thời cho phút đang chạy (xem ADR-0004 vì sao chưa có).
- Status `water_flow` ở Q5 vẫn `unknown`; luật bơm của Q4 đã dùng trạng thái bơm.
- Chạy Spark cluster (master/worker) thay cho `local[4]` trong một container: 4 query đã dùng khoảng 4 s trong nhịp 5 s.
