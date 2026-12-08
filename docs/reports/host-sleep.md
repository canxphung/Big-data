# Báo cáo Spark khi host ngủ (`docker pause`) — A03-07

- **Script tái hiện:** `scripts/host_sleep_check.py --no-build`
- **Commit đo:** `e085d80e438719f0cc9a70d51d42f9b502aa3628` (`e085d80`)
- **Chính sách tài khoản:** phần xem dashboard live trên UI cần đăng nhập giữ nguyên **`NOT_RUN`** (chờ tài khoản trên stack chính).

## 1. Tái hiện với cấu hình hiện tại (`local[4]` và `local[2]`)

- **Run ID / Project:** `20261208-142500-sleep` / `greenhouse-bench-20261208-142500-sleep`
- **Thao tác:** `docker pause` 600 s (10 phút) rồi `unpause`, theo dõi 300 s (5 phút) cho từng service.
- **Evidence:** `artifacts/a07/20261208-142500-sleep/host-sleep.json`

| Service | Master | Trước pause | Sau unpause (quan sát 5 phút) | Kết quả |
| --- | --- | --- | --- | --- |
| `spark_streaming` | `local[4]` | `restart_count=0`, `total_ingested=611`, `started_at=07:25:33.414Z` | `Task 0 in stage 169.0 failed 1 times; aborting job` do `TimeoutException: Timeout of 60000ms expired before the position for partition iot.sensor.raw-* could be determined` → `q3_agg_1m`, `q2_raw_cassandra`, `q4_alerts` chết → container restart (`0 → 1`), `started_at` đổi thành `07:36:26.302Z`, đọc bù 10.314 bản ghi từ checkpoint | **Tái hiện được** |
| `spark_bronze` | `local[2]` | `restart_count=0` | `HeartbeatReceiver: Removing executor driver with no recent heartbeats: 605032 ms exceeds timeout 120000 ms` → `RpcEndpointNotFoundException` / `Exit as unable to send heartbeats to driver more than 60 times` → container restart (`0 → 1`) | **Tái hiện được** |

## 2. Thử nghiệm overlay `local[N,F]` (`local[4,4]` và `local[2,4]`)

- **Run ID / Project:** `20261208-145800-sleep-nf` / `greenhouse-bench-20261208-145800-sleep-nf`
- **Lệnh:** `python3 scripts/host_sleep_check.py --no-build --run-id 20261208-145800-sleep-nf --streaming-master "local[4,4]" --bronze-master "local[2,4]"`
- **Evidence:** `artifacts/a07/20261208-145800-sleep-nf/host-sleep.json`

| Service | Master thử nghiệm | Trước pause | Sau unpause (quan sát 5 phút) | Kết quả |
| --- | --- | --- | --- | --- |
| `spark_streaming` | `local[4,4]` | `restart_count=0`, `total_ingested=642`, `started_at=09:10:15.536Z` | `HeartbeatReceiver` gỡ executor (`606202 ms exceeds timeout 120000 ms`), RPC endpoint `CoarseGrainedScheduler` đóng (`RpcEndpointNotFoundException`), task vẫn `TimeoutException 60000ms`, `CassandraBulkWrite` hủy, container restart (`0 → 1`), `started_at` đổi sang `09:21:18.346Z` và `total_ingested` reset về 0 (335 ở mẫu sau restart) | **Vẫn chết & restart** |
| `spark_bronze` | `local[2,4]` | `restart_count=0` | `HeartbeatReceiver` gỡ executor (`605032 ms exceeds timeout 120000 ms`), `RpcEndpointNotFoundException`, `Exit as unable to send heartbeats to driver more than 60 times`, container restart (`0 → 1`) | **Vẫn chết & restart** |

## 3. Kết luận & giới hạn còn lại

1. **Không đổi `--master` trong `compose.yaml` và `infra/spark/Dockerfile`:** theo quy tắc kế hoạch, chỉ đổi sang `local[N,F]` khi lỗi phía executor hết và chạy demo 30 phút không lỗi mới. Thực nghiệm cho thấy `local[4,4]` và `local[2,4]` không ngăn được Spark `HeartbeatReceiver` (`spark.network.timeout = 120000 ms`) kết thúc local executor/driver sau khi ngủ 10 phút và không khắc phục được timeout phía Kafka/driver.
2. **Cơ chế phục hồi thực tế:** cả hai container đều tự khởi động lại (`restart: unless-stopped`), đọc tiếp từ checkpoint và không mất dữ liệu (nhưng bộ đếm `total_*` tích lũy trong RAM của driver reset về 0 theo `started_at` mới).
3. **Phần dashboard live của A03-07:** giữ **`NOT_RUN`** (cần tài khoản đăng nhập trên stack chính).

## 4. Volume test đã tạo và giữ lại (theo Q3)

| Volume | Dung lượng (`docker system df -v`) |
| --- | ---: |
| `greenhouse-bench-20261208-142500-sleep_cassandra_data` | `67.21MB` |
| `greenhouse-bench-20261208-142500-sleep_spark_checkpoints` | `12.2MB` |
| `greenhouse-bench-20261208-142500-sleep_redis_data` | `8.842MB` |
| `greenhouse-bench-20261208-142500-sleep_hdfs_datanode` | `8.258MB` |
| `greenhouse-bench-20261208-142500-sleep_hdfs_namenode` | `1.049MB` |
| `greenhouse-bench-20261208-142500-sleep_data_processor_logs` | `659.5kB` |
| `greenhouse-bench-20261208-142500-sleep_mosquitto_data` | `5.813kB` |
| `greenhouse-bench-20261208-142500-sleep_simulator_data` | `164B` |
| `greenhouse-bench-20261208-142500-sleep_kafka_data` | `1.519GB` (khi kết thúc lượt) |
| `greenhouse-bench-20261208-145800-sleep-nf_cassandra_data` | `67.21MB` |
| `greenhouse-bench-20261208-145800-sleep-nf_spark_checkpoints` | `11.91MB` |
| `greenhouse-bench-20261208-145800-sleep-nf_redis_data` | `8.785MB` |
| `greenhouse-bench-20261208-145800-sleep-nf_hdfs_datanode` | `8.314MB` |
| `greenhouse-bench-20261208-145800-sleep-nf_hdfs_namenode` | `1.049MB` |
| `greenhouse-bench-20261208-145800-sleep-nf_data_processor_logs` | `645.3kB` |
| `greenhouse-bench-20261208-145800-sleep-nf_mosquitto_data` | `6.795kB` |
| `greenhouse-bench-20261208-145800-sleep-nf_simulator_data` | `164B` |
| `greenhouse-bench-20261208-145800-sleep-nf_kafka_data` | `1.519GB` (khi kết thúc lượt) |
