# Báo cáo tài nguyên 3×4 (Idle & Demo 30 phút) — A01-07

- **Script tái hiện:** [`scripts/resource_study.py`](file:///home/canxphung/big-data/DA_CNPM_242/scripts/resource_study.py) (đóng gói trên nền `scripts/measure_resources.py`)
- **Commit đo:** `4f2fa87ba45351b1e88c6b2144fe3446127d47a8` (`4f2fa87`)
- **Chính sách limit:** giữ nguyên `mem_limit` trong `compose.yaml`; chỉ báo cáo ngưỡng vượt `> 80%` và đề xuất budget để **A01 / A00** phê duyệt trước khi đóng `A01-07`.

## 1. Cấu hình host & mốc vận hành stack chính

- **Host:** Linux x86_64, `20` CPU logical (`nproc`), `16.589.582.336` byte RAM (`≈ 15,45 GiB`), Docker stack 3×4 mặc định (`SIM_PROFILE=demo`, 3 nhà kính × 4 khu = 12 khu).
- **Cửa sổ dừng / bật lại stack chính (`da_cnpm_242`) để nhường tài nguyên cho lượt đo cô lập (không dùng `down -v`):**
  - Dừng `da_cnpm_242` (`make down`): `2026-12-08T13:25:51+07:00` → `13:25:56+07:00` (phục vụ Fault Matrix F1–F11, Host Sleep và Idle 3×4).
  - Bật lại `da_cnpm_242` (`make up MODE=bigdata PIPELINE=1`): `2026-12-08T16:54:55+07:00` → `16:56:05+07:00`, xác nhận `make doctor` `0 FAIL`, `http://localhost:5173/` HTTP `200`, `/api/v1/health` `healthy`, `gh01/z1` `is_stale=False`, batch lock trống, `pipeline_metrics` đã warmup (`lag=0`).

## 2. Tổng hợp Idle 3×4 vs Demo 30 phút 3×4

| Chế độ | Project / Container | Thời lượng & mẫu | Tổng RAM đỉnh | Tổng RAM p95 | % RAM host (đỉnh) | Tổng CPU TB | Tổng CPU đỉnh | Restart / OOM | Evidence |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **Idle 3×4 (không simulator)** | `greenhouse-bench-20261208-164500-res-idle` (15 container) | `600 s` (`84` mẫu) | `5.568.672.556 B` (`≈ 5,19 GiB`) | `5.508.255.707 B` (`≈ 5,13 GiB`) | `33,57%` | `61,97%` | `325,41%` | `0` / `0` | [`idle-report.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/resources/20261208-164500-res/idle-report.json) |
| **Demo 3×4 (có simulator)** | `da_cnpm_242` (16 container) | `1.800 s` (`242` mẫu) | `8.445.613.828 B` (`≈ 7,87 GiB`) | `7.720.130.306 B` (`≈ 7,19 GiB`) | `50,91%` | `129,35%` | `1079,69%` | `0` / `0` | [`demo-report.json`](file:///home/canxphung/big-data/DA_CNPM_242/artifacts/resources/20261208-164500-res/demo-report.json) |

- **Ghi chú so với đo 1×1 trước đây (`DEV_SMALL=1`, 60 s):** RAM đỉnh Idle tăng từ `4.869.207.354 B` lên `5.568.672.556 B` (`+14,4%`), RAM đỉnh Demo tăng từ `5.379.488.475 B` (60 s) lên `8.445.613.828 B` (30 phút kèm batch B0/B1 và Kafka/Spark buffer đầy đủ).
- **Ảnh hưởng batch trong cửa sổ 30 phút Demo:** có 2 chu kỳ `spark_batch` (`B0 → B1`) chạy ở mép cửa sổ (`16:55:45–16:56:30+07:00`: B0 `31,1 s`, B1 `14,0 s`; và `17:27:08–17:27:45+07:00`: B0 `24,1 s`, B1 `13,2 s`), tạo đỉnh CPU (`660,78%` riêng `spark_batch`, kéo tổng stack lên `1079,69%`) và đỉnh RAM tạm thời (`906,60 MB` cho `spark_batch`).

## 3. Chi tiết từng service

| Service | `mem_limit` | Idle CPU TB / Đỉnh (%) | Idle RAM Đỉnh (byte) | Idle % Limit | Demo CPU TB / Đỉnh (%) | Demo RAM TB / Đỉnh (byte) | Demo % Limit | Vượt `80%` | RW cuối (Demo) | Restart / OOM |
| --- | ---: | --- | ---: | ---: | --- | --- | ---: | --- | ---: | --- |
| `spark_streaming` | `3 GiB` (`3.221.225.472`) | `22,97` / `176,35` | `2.077.690.429` | `64,50%` | `66,02` / `266,95` | `3.074.397.932` / `3.206.193.086` | **`99,53%`** | **CÓ** | `1.340.000 B` | `0` / `0` |
| `spark_bronze` | `1,5 GiB` (`1.610.612.736`) | `0,89` / `8,58` | `590.662.860` | `36,67%` | `2,26` / `88,88` | `1.126.264.458` / `1.246.614.257` | `77,40%` | Không | `1.950.000 B` | `0` / `0` |
| `cassandra` | `2 GiB` (`2.147.483.648`) | `3,33` / `54,35` | `1.396.938.113` | `65,05%` | `4,26` / `54,19` | `1.438.277.172` / `1.469.952.557` | `68,45%` | Không | `38.500.000 B` | `0` / `0` |
| `spark_batch` | `2 GiB` (`2.147.483.648`) | `5,65` / `318,88` | `252.077.670` | `11,74%` | `14,95` / `660,78` | `43.166.493` / `906.598.809` | `42,22%` | Không | `12.300 B` | `0` / `0` |
| `datanode` | `768 MiB` (`805.306.368`) | `0,52` / `4,36` | `263.716.864` | `32,75%` | `0,62` / `15,48` | `325.260.908` / `356.935.270` | `44,32%` | Không | `77.800 B` | `0` / `0` |
| `namenode` | `768 MiB` (`805.306.368`) | `0,73` / `3,58` | `287.729.254` | `35,73%` | `0,85` / `23,85` | `340.986.948` / `346.449.510` | `43,02%` | Không | `77.800 B` | `0` / `0` |
| `kafka` | *(không đặt)* | `16,49` / `156,67` | `474.270.924` | — | `27,04` / `199,61` | `672.675.369` / `785.068.851` | — | — | `500.000 B` | `0` / `0` |
| `mongodb` | *(không đặt)* | `6,11` / `33,21` | `457.283.993` | — | `6,76` / `53,13` | `193.427.607` / `342.674.636` | — | — | `8.189 B` | `0` / `0` |
| `data_processor` | *(không đặt)* | `0,60` / `4,96` | `59.800.289` | — | `1,04` / `35,74` | `89.406.918` / `100.631.838` | — | — | `1.230.000 B` | `0` / `0` |
| `user_auth_service` | *(không đặt)* | `1,33` / `13,33` | `128.555.417` | — | `1,45` / `19,23` | `58.548.800` / `77.447.823` | — | — | `16.400 B` | `0` / `0` |
| `mqtt_bridge` | *(không đặt)* | `2,30` / `16,41` | `38.063.308` | — | `2,10` / `19,24` | `26.367.352` / `40.443.576` | — | — | `4.100 B` | `0` / `0` |
| `simulator` | *(không đặt)* | — | — | — | `0,73` / `2,00` | `23.617.397` / `23.886.561` | — | — | `4.100 B` | `0` / `0` |
| `redis` | *(không đặt)* | `0,45` / `1,87` | `4.907.335` | — | `0,52` / `3,32` | `11.375.120` / `21.328.035` | — | — | `4.100 B` | `0` / `0` |
| `web` | *(không đặt)* | `0,14` / `1,88` | `18.066.964` | — | `0,16` / `2,79` | `16.764.693` / `18.465.423` | — | — | `81.900 B` | `0` / `0` |
| `api_gateway` | *(không đặt)* | `0,13` / `1,65` | `4.825.546` | — | `0,15` / `2,05` | `3.716.906` / `4.783.603` | — | — | `4.100 B` | `0` / `0` |
| `mosquitto` | *(không đặt)* | `0,35` / `1,65` | `2.851.078` | — | `0,45` / `3,29` | `1.402.192` / `1.675.624` | — | — | `16.400 B` | `0` / `0` |

## 4. Ổn định pipeline trong 30 phút Demo

Quan sát từ `/api/bigdata/pipeline/metrics` mỗi `10 s` trong suốt `1.800 s` (`181/181` mẫu HTTP `200`, lưu ở `artifacts/resources/20261208-164500-res/demo-metrics-samples.json`):

- **`ingest_rate_1m`:** mean `16,04 msg/s` (min `15,20`, p50 `15,57`, p95 `16,87`, max `17,00`) — khớp mức danh nghĩa 3×4 (`≈ 16,7 msg/s`).
- **`processing_rate_1m`:** mean `29,89 msg/s` (min `26,55`, p50 `30,06`, p95 `31,29`, max `32,19`).
- **`p95_ingest_latency_ms`:** mean `28,30 ms` (min `10,0`, p50 `28,0`, p95 `36,0`, max `42,0`).
- **`p50_latency_ms` (e2e):** mean `5.541,4 ms` (min `5.232,0`, p50 `5.631,3`, p95 `5.914,9`, max `6.063,7`).
- **`p95_latency_ms` (e2e):** mean `7.793,7 ms` (min `7.351,0`, p50 `7.748,6`, p95 `8.092,4`, max `8.125,0`). Xu hướng: `slope_per_s = 0,135 ms/s`, `increasing_steps = 54/180`, **`steadily_increasing = false`**.
- **Lag 7 Spark queries (`q1_bronze`, `q2_raw_cassandra`, `q3_agg_1m`, `q4_alerts`, `q5_serving`, `q6_ground_truth`, `q6_irrigation_events`):** `query_lag_max = 0` và `query_lag_slopes_s = 0,0` trên cả 7 query suốt 30 phút.

## 5. Cảnh báo > 80% `mem_limit` & đề xuất budget cho A01 / A00

1. **`spark_streaming` chạm `99,53%` của `mem_limit: 3g` (`over_80_percent = true`):** trung bình suốt 30 phút đạt `3,07 GB` (`95,44%`), đỉnh `3.206.193.086 B` trên trần `3.221.225.472 B` — chỉ còn `≈ 15 MB` khoảng đệm. Dù chưa OOM ở tải 3×4, cấu hình hiện tại hầu như không còn dư địa khi tải tăng hoặc chạy dài ngày.
   - **Đề xuất:** nâng `mem_limit` của `spark_streaming` lên **`4g`** ở profile demo 3×4 (và giữ/kiểm tra `spark.driver.memory` ở ngưỡng phù hợp nếu scale lên tải cao).
2. **`spark_bronze` đạt `77,40%` của `1536m`:** tiệm cận ngưỡng 80% ngay ở tải 3×4.
   - **Đề xuất:** nâng `mem_limit` của `spark_bronze` lên **`2g`**.
3. **Các service chưa đặt `mem_limit`:** `kafka` dùng tới `785,07 MB` ở demo 3×4 (đang chạy không limit), kế đến `mongodb` (`342,67 MB` demo / `457,28 MB` idle), `data_processor` (`100,63 MB`), `user_auth_service` (`77,45 MB` demo / `128,56 MB` idle).
   - **Đề xuất cho A01 / A00:** đặt limit rõ cho `kafka` (`1g` ở demo, `1536m` nếu chạy load) và `mongodb` (`512m`), giữ `cassandra` ở `2g` (`68,45%`) và `datanode`/`namenode` ở `768m` (`44,32%` / `43,02%`). Tổng budget đề xuất cho chế độ demo 3×4 khoảng **`11–12 GiB`**, vừa an toàn trên máy dev `16 GB` RAM (`≈ 15,45 GiB` khả dụng).

## 6. Volume test & stack chính đã đo

### Volume test cô lập đã tạo & giữ lại (theo Q3)

| Volume (`greenhouse-bench-20261208-164500-res-idle`) | Dung lượng (`docker system df -v`) |
| --- | ---: |
| `greenhouse-bench-20261208-164500-res-idle_kafka_data` | `1.51GB` |
| `greenhouse-bench-20261208-164500-res-idle_mongodb_data` | `315.5MB` |
| `greenhouse-bench-20261208-164500-res-idle_cassandra_data` | `67.21MB` |
| `greenhouse-bench-20261208-164500-res-idle_hdfs_namenode` | `1.049MB` |
| `greenhouse-bench-20261208-164500-res-idle_redis_data` | `252.4kB` |
| `greenhouse-bench-20261208-164500-res-idle_spark_checkpoints` | `121.4kB` |
| `greenhouse-bench-20261208-164500-res-idle_data_processor_logs` | `25.15kB` |
| `greenhouse-bench-20261208-164500-res-idle_hdfs_datanode` | `3.427kB` |
| `greenhouse-bench-20261208-164500-res-idle_batch_state` | `2.45kB` |
| `greenhouse-bench-20261208-164500-res-idle_mosquitto_data` | `554B` |

### Volume của stack chính `da_cnpm_242` tại cuối lượt Demo 30 phút

| Volume (`da_cnpm_242`) | Dung lượng (`docker system df -v`) |
| --- | ---: |
| `da_cnpm_242_hdfs_datanode` | `14.67GB` |
| `da_cnpm_242_kafka_data` | `6.06GB` |
| `da_cnpm_242_mongodb_data` | `338MB` |
| `da_cnpm_242_cassandra_data` | `243.6MB` |
| `da_cnpm_242_data_processor_logs` | `58.95MB` |
| `da_cnpm_242_hdfs_namenode` | `54.28MB` |
| `da_cnpm_242_spark_checkpoints` | `12MB` |
| `da_cnpm_242_redis_data` | `2.137MB` |
| `da_cnpm_242_batch_state` | `25.18kB` |
| `da_cnpm_242_mosquitto_data` | `5.773kB` |
| `da_cnpm_242_simulator_data` | `938B` |
