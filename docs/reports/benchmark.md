# Báo cáo Benchmark E1–E8 & Năng lực tải (A07-06, A02-06)

- **Script / Target tái hiện:** [`scripts/bench.py`](../../scripts/bench.py) · `make bench EXPERIMENT=E1|E2|E3|E4|ALL RUN_ID=...`
- **Commit đo:**
  - `E4` và thang đo `E1` 5 phút (`r100`–`r5000`): `f22925e`
  - Lượt xác nhận `E1` 15 phút (`r2000`), `E2` (1/5/10 s) và `E3` (`local[2]` vs `local[4]`): `446ed56` (bổ sung xử lý định dạng khoa học `1e+03kB` từ `docker stats` và log timestamp simulator)
  - `E5`: dùng lại kết quả `F3` trên commit `83446b2` (`af2cf08`)
- **Evidence JSON / CSV:**
  - `artifacts/bench/20261208-174000-bench/` (`E4.json`, `E4_queries.csv`, `E1_ladder.json`, `E1_steps.csv`, `E1_r5000_15m_failure.json`, `E2.json`, `E2_runs.csv`, `E3.json`, `E3_runs.csv`, `manifest.json`)
  - `artifacts/bench/20261208-184600-e1-15m/` (`E1_r2000.json`, `manifest.json`)
  - `artifacts/fault/20261208-132600-fault/F3.json` (`E5`)
- **Chính sách cô lập & tài nguyên:** `E4` chạy chỉ đọc trên `da_cnpm_242`; sau `E4`, `da_cnpm_242` được dừng bằng `make down` (`2026-12-08T17:41:46+07:00` → `17:41:50+07:00`, giữ nguyên volume) để `E1`–`E3` chạy độc lập trên các project `greenhouse-bench-*` không khởi động `spark_batch`.

---

## Tóm tắt điều hành

| Hạng mục | Kết quả đo được | Kết luận |
| --- | --- | --- |
| **Mức tải ổn định tối đa (`E1`)** | **`1.994,72 msg/s`** (`30×6×8`, xác nhận **15 phút** liên tục, `0` restart, `0` OOM, lag slope `0,0`, e2e `p50=4.720 ms` / `p95=6.929 ms`) | **Đạt ~2.000 msg/s** |
| **Mục tiêu `5.000 msg/s` (`E1`)** | Dừng ở bậc `r5000` (`40×6×15`, danh nghĩa `4.980 msg/s`): Kafka chỉ nhận **`2.973,37 msg/s` (`59,71% < 90%`)**, `simulator` MQTT QoS-1 bão hòa CPU (`142,1%`), e2e tăng vọt `p50=82.417 ms` / `p95=94.330 ms`, `spark_streaming` restart 2 lần ở lượt 15 phút | **KHÔNG ĐẠT `5.000 msg/s`** |
| **Độ trễ theo `TRIGGER_INTERVAL` (`E2`)** | `1 s`: `2.955 / 4.534 ms` (p50/p95 e2e); `5 s`: `4.528 / 7.081 ms`; `10 s`: `8.140 / 13.054 ms` | `5 s` cân bằng tốt CPU (`80,7%` vs `166,2%`) và độ trễ |
| **Scale `local[2]` vs `local[4]` (`E3`, ~2.000 msg/s, 6 partition)** | Cả hai `lag slope = 0,0`, nhưng `local[4]` giảm `24–30%` thời gian batch Q2/Q4 (`q4_alerts` max `6.267 ms → 4.783 ms`, không vượt `5 s`) | `local[4]` giữ biên an toàn trigger `5 s`; 3 & 12 partition `NOT_RUN` |
| **Lưu trữ & truy vấn (`E4`, ngày `2026-12-06`)** | Kafka `1.424.172` = Bronze `1.424.172` (`242,86 B/rec`) → Silver `1.419.207` (`57,63 B/rec`) = Cassandra `1.419.207` (`64,97 B/rec`); API p50 `17,34 → 15,84 ms` vs Spark SQL p50 `233,42 → 195,01 ms` | `0` thất thoát; API nhanh hơn Spark SQL ~`12–13×` ở cửa sổ 1 giờ |
| **Phục hồi `SIGKILL spark_streaming` (`E5 / F3`)** | **`40,62 s`** phục hồi hết `2.023` offset tồn (`4.064/4.064`, `0` mất/trùng, `111/111` key Redis không lùi) | **PASS** |

---

## E1 — Năng lực thông lượng & giới hạn tải (100 → 5.000 msg/s)

### 1.1. Kiểm tra trước bằng `--dry-run 62s`

| Cặp (`GH × Zone × TimeScale`) | Số luồng | Danh nghĩa (msg/s) | Đo thực `--dry-run` (60 s) | `dropped` |
| --- | ---: | ---: | ---: | ---: |
| `3 × 6 × 4` (`r100`) | `165` | `99,6` | `5.979 sensor_events` (`99,65 msg/s`) | `0` |
| `15 × 6 × 4` (`r500`) | `825` | `498,0` | `29.882 sensor_events` (`498,03 msg/s`) | `0` |
| `30 × 6 × 4` (`r1000`) | `1.650` | `996,0` | `59.766 sensor_events` (`996,10 msg/s`) | `0` |
| `30 × 6 × 8` (`r2000`) | `1.650` | `1.992,0` | `123.707` dòng stdout / 62 s (`≈ 1.995,3/s` gồm retained) | `0` |
| `40 × 6 × 15` (`r5000`) | `2.200` | `4.980,0` | `298.846 sensor_events` (`4.980,77 msg/s`) | `0` |

**Ảnh hưởng topology vượt catalog:** Các mức `3×6` → `40×6` tạo ID vượt `sensor_catalog` mặc định (`3×4`). Theo [transforms.py](../../bigdata/spark/common/transforms.py#L95-L120), `_validate` chỉ join `catalog` theo `sensor_type` (không chặn `greenhouse_id`/`zone_id`), nên toàn bộ bản ghi hợp lệ đều vào silver, Cassandra, Redis và Q4 alerts bình thường.

### 1.2. Thang đo thật trên stack cô lập (warm-up `2 phút` + đo `5 phút`, xác nhận `15 phút`)

| Bậc | Cấu hình | Danh nghĩa (msg/s) | Vào Kafka (msg/s) | Tỷ lệ phát | Spark `processing_rate` TB | Ingest p95 TB (ms) | E2E p50 / p95 TB (ms) | Max lag slope | `spark_streaming` CPU TB / RAM đỉnh | `spark_bronze` RAM đỉnh | Restart / OOM | Ổn định |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `E1_r100` (5m) | `3×6×4` | `99,6` | `98,69` | `99,09%` | `162,8` | `511,9` | `6.096,1` / `8.500,4` | `0,0` | `90,35%` / `99,77%` | `65,62%` | `0` / `0` | **CÓ** |
| `E1_r500` (5m) | `15×6×4` | `498,0` | `499,05` | `100,21%` | `1.365,6` | `558,8` | `4.900,2` / `7.190,3` | `0,0` | `190,45%` / `96,60%` | `70,27%` | `0` / `0` | **CÓ** |
| `E1_r1000` (5m) | `30×6×4` | `996,0` | `998,44` | `100,24%` | `2.982,5` | `630,5` | `4.260,6` / `6.509,8` | `0,0` | `220,95%` / `99,77%` | `75,67%` | `0` / `0` | **CÓ** |
| `E1_r2000` (5m) | `30×6×8` | `1.992,0` | `1.990,76` | `99,94%` | `6.087,5` | `912,4` | `4.829,5` / `7.050,9` | `0,0` | `377,45%` / `99,77%` | `76,67%` | `0` / `0` | **CÓ** |
| **`E1_r2000_15m`** (15m) | `30×6×8` | `1.992,0` | **`1.994,72`** | `100,14%` | `5.718,9` | `903,1` | **`4.720,3` / `6.928,6`** | `0,0` | `354,60%` / `99,93%` | **`83,40%`** | `0` / `0` | **CÓ** |
| `E1_r5000` (5m) | `40×6×15` | `4.980,0` | `2.973,37` | **`59,71%`** (`< 90%`) | `6.708,4` | **`88.616,0`** | **`82.417,1` / `94.330,4`** | `0,0` (Q1 `-0,100`) | `476,42%` / `99,97%` | **`89,27%`** | `0` / `0` | **DỪNG (`generator_limited`)** |
| `E1_r5000_15m` (15m) | `40×6×15` | `4.980,0` | — | — | — | — | — | — | `restart=2` (`spark_streaming`) | — | **`2`** / `0` | **THẤT BẠI** |

> [!NOTE]
> Ở lượt `E1_r5000_15m`, `spark_streaming` đã restart `2` lần trước khi `scripts/measure_resources.py` văng `ValueError` khi gặp chuỗi `' 1e+03kB'` của `docker stats` (đã vá tại commit `446ed56`); lượt xác nhận `15 phút` sạch được chạy lại riêng trên **`E1_r2000`** (`20261208-184600-e1-15m`) vì đây là bậc đạt `>= 90%` tải danh nghĩa cao nhất.

```mermaid
xychart-beta
    title "E1: Lưu lượng vào Kafka so với mức danh nghĩa (msg/s)"
    x-axis ["r100", "r500", "r1000", "r2000 (15m)", "r5000"]
    y-axis "msg/s" 0 --> 5200
    bar [99.6, 498.0, 996.0, 1992.0, 4980.0]
    line [98.7, 499.1, 998.4, 1994.7, 2973.4]
```

```mermaid
xychart-beta
    title "E1: Độ trễ E2E trung bình p50 và p95 theo bậc tải (ms)"
    x-axis ["r100", "r500", "r1000", "r2000 (15m)", "r5000"]
    y-axis "Độ trễ (ms)" 0 --> 100000
    bar [8500, 7190, 6510, 6929, 94330]
    line [6096, 4900, 4261, 4720, 82417]
```

### 1.3. Phân tích nút cổ chai tại `r5000` (`4.980 msg/s` danh nghĩa)

1. **Simulator đơn luồng qua MQTT QoS 1 bão hòa ở ~`2.930–2.973 msg/s` (`generator_limited = true`):**
   - Trong `--dry-run`, Python chỉ ghi chuỗi ra stdout nên đạt `4.980,8 msg/s`. Khi phát thật qua `paho-mqtt` QoS 1, `simulator` đạt **`142,10%` CPU TB (max `151,88%`)**, tiêu tốn `103,8 s` tường thực tế để sinh `1` phút tick mô phỏng (`299.157 sensor_events / 304.480 published` từ `11:42:20.588` → `11:44:04.421`, tức ~`2.932 msg/s` thực, khớp với `2.973,37 msg/s` tới Kafka).
   - Hệ quả phụ: khi 1 chu kỳ mô phỏng mất `> 1 s`, `event_time` chậm dần so với thời gian thực của pipeline, đẩy `ingest_p95` vọt lên `88.616 ms` và `e2e p95` lên `94.330 ms` (`103,7 s` ở cuối 5 phút).
2. **`spark_streaming` cạn đệm RAM & chạm trần CPU:** ở `r5000`, `spark_streaming` dùng `476,4%` CPU TB (max `788,5%`) và `99,97%` của `mem_limit: 3g` (`3.220.151.730 / 3.221.225.472 B`), còn `spark_bronze` chạm `89,27%` (`1,44 / 1,61 GB`); kéo dài `15 phút` làm `spark_streaming` restart `2` lần.
3. **Nút kế tiếp (`mqtt_bridge`, `cassandra`):** tại `r5000`, `mqtt_bridge` đơn tiến trình đạt `55,0%` CPU TB (max `96,87%` của 1 core Python) và `cassandra` tăng lên `47,9%` CPU TB (`210,9%` max, `108 MB` RW disk).
4. **Kết luận mục tiêu `5.000 msg/s`:** Kiến trúc đơn tiến trình `simulator` + `spark_streaming` (`3g`) **không đạt `5.000 msg/s`**. Ngưỡng ổn định tin cậy đã kiểm chứng là **`1.994,72 msg/s`** (~`2.000 msg/s`).

---

## E2 — Phân tích độ trễ theo `TRIGGER_INTERVAL` (`1 s`, `5 s`, `10 s`)

Đo ở chế độ demo (`3×4`, `SIM_SEED=42`, ~`16,7 msg/s`), warm-up `90 s` + đo `600 s` mỗi mức (`121` mẫu `/pipeline/metrics`, `600` vòng poll `1 s` `/api/bigdata/zones/gh01/z1/latest` → `5.980` quan sát cảm biến):

| `TRIGGER_INTERVAL` | In / Sim (msg/s) | Ingest p95 TB / p95 (ms) | Pipeline E2E p50 / p95 TB (ms) | `/latest` `served_at - event_time` (duy nhất) `n` | `served - event` p50 / p95 / p99 (ms) | Client poll `age_s` p50 / p95 (ms) | `spark_streaming` CPU TB / RAM đỉnh |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`1 seconds`** | `16,77` / `16,70` | `28,97` / `36,0` | **`2.954,9`** / **`4.534,2`** | `857` | **`2.849` / `4.155` / `5.108`** | `7.258` / `48.102` | `166,24%` / `99,50%` |
| **`5 seconds`** *(mặc định)* | `16,79` / `16,68` | `26,91` / `31,0` | **`4.528,0`** / **`7.080,5`** | `703` | **`4.050` / `7.063` / `7.116`** | `9.423` / `49.992` | `80,71%` / `98,97%` |
| **`10 seconds`** | `16,77` / `16,69` | `28,58` / `34,0` | **`8.140,4`** / **`13.053,7`** | `468` | **`6.851` / `11.045` / `13.051`** | `13.371` / `54.089` | `50,23%` / `99,47%` |

- **Đối chiếu Web UI & đồng hồ:**
  - Trong mã nguồn UI ([ZonesDashboard.jsx](../../apps/web/src/pages/Zones/ZonesDashboard.jsx#L26), [ZoneDetail.jsx](../../apps/web/src/pages/Zones/ZoneDetail.jsx#L22), [PumpControl.jsx](../../apps/web/src/pages/Zones/PumpControl.jsx#L30)), khoảng poll là **`REFRESH_MS = 5000 ms` (`5 s`)** (`15000 ms` cho alerts). Tổng độ trễ cảm nhận ở UI xấp xỉ `e2e + U(0..5 s)` (`p95 ≈ 7,1 s + 5 s ≈ 12 s` ở trigger `5 s`), giữ tốt dưới `stale_after_s = 15 s` cho cảm biến nhanh; với trigger `10 s`, e2e p95 `13,05 s` sát ngưỡng stale `15 s`.
  - **Lệch đồng hồ host/container:** đo `date +%s.%N` trên `simulator`, `spark_streaming`, `redis`, `data_processor` đều lệch `+58,5` đến `+80,4 ms` nằm trong RTT của `docker exec` (`145–190 ms`) — toàn bộ container dùng chung clock kernel Linux của host, không có drift giữa container.
  - **E2E mở trình duyệt thật:** **`NOT_RUN`** (chỉ đo qua API `/latest` 1 s và đối chiếu hằng số poll trong React app).

---

## E3 — Khả năng mở rộng (Rút gọn: `local[2]` vs `local[4]` trên 6 Kafka partitions)

Đo ở cùng tải **`30×6×8` (`≈ 1.992 msg/s` danh nghĩa, `SIM_SEED=42`)**, warm-up `2 phút` + đo `5 phút`:

| `spark_streaming` master | Partition Kafka | Sim / Kafka in (msg/s) | Processing rate TB (msg/s) | E2E p50 / p95 TB (ms) | `q2_raw_cassandra` batch TB / max (ms) | `q4_alerts` batch TB / max (ms) | `q3_agg_1m` batch TB / max (ms) | CPU TB / Đỉnh | RAM đỉnh | Lag slope / Restart |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **`local[2]`** | `6` | `1.993,1` / `2.001,5` | `5.413,1` | `4.906,3` / `7.143,4` | `3.746,0` / **`5.461`** | `4.844,0` / **`6.267`** | `2.213,6` / `3.397` | `297,6%` / `435,9%` | `3,21 GB` (`99,77%`) | `0,0` / `0` |
| **`local[4]`** *(mặc định)* | `6` | `1.992,9` / `1.992,0` | `5.298,1` | `5.218,8` / `7.447,1` | **`2.629,9`** / `3.239` | **`3.693,1`** / `4.783` | **`2.075,9`** / `3.018` | `380,0%` / `759,4%` | `3,22 GB` (`99,97%`) | `0,0` / `0` |

- **Nhận xét:** Dù cả hai đều theo kịp (`lag slope = 0,0`) trong 5 phút, `local[2]` đã để `q2_raw_cassandra` (max `5.461 ms`) và `q4_alerts` (max `6.267 ms`) vượt `TRIGGER_INTERVAL = 5.000 ms`, làm trễ micro-batch kế tiếp. Chuyển lên `local[4]` giảm `29,8%` thời gian batch Q2 và `23,8%` Q4, giữ mọi query dưới `4,8 s` để có biên an toàn lâu dài.
- **Kafka `3` và `12` partitions:** **`NOT_RUN`** (đề xuất **A01** nếu cần đối chiếu phân bố partition ở mức tải `>= 2.000 msg/s`).

---

## E4 — Lưu trữ, đối chiếu 4 tầng & độ trễ truy vấn (Chỉ đọc trên `da_cnpm_242`)

### 4.1. Đối chiếu số bản ghi & dung lượng/bản ghi trên ngày UTC đã khép `2026-12-06`

| Tầng lưu trữ | Đối tượng đo | Số bản ghi ngày `2026-12-06` | Giải thích chênh lệch | Dung lượng đo được | Byte / bản ghi |
| --- | --- | ---: | --- | ---: | ---: |
| **Kafka** | `iot.sensor.raw` (6 partitions) | **`1.424.172`** (`1.423.641` valid + `531` invalid) | Nguồn gốc ngày `2026-12-06` | `715.240.940 B` (5 ngày: `2.582.316` tin) | **`276,98 B`** |
| **HDFS Bronze** | `/iot/bronze/sensor_readings/date=2026-12-06` | **`1.424.172`** (`1.423.641` valid + `531` invalid) | Khớp **`0` chênh lệch** với Kafka | `345.881.135 B` | **`242,86 B`** |
| **HDFS Silver** | `/iot/silver/sensor_readings/date=2026-12-06` | **`1.419.207`** (`1.419.207` `message_id` duy nhất) | Bỏ `531` invalid + **`4.434` bản ghi trùng** hợp lệ bởi B0 (`1.423.641 - 4.434 = 1.419.207`) | `81.793.956 B` (3 file Snappy) | **`57,63 B`** |
| **Cassandra** | `iot.sensor_readings` (`day=2026-12-06`) | **`1.419.207`** (`gh01=473.156`, `gh02=473.005`, `gh03=473.046`) | Khớp **`0` chênh lệch** với Silver | `167.277.102 B` live (5 ngày: `2.574.567` dòng, nén `0,3617`) | **`64,97 B`** |

- **Chi tiết `531` bản ghi invalid ở Kafka/Bronze ngày `2026-12-06`:** `unit_mismatch=155`, `invalid_json=145`, `invalid_schema=138`, `out_of_range=89`, `future_event=1`, `invalid_utf8=1`, `naive_timestamp=1`, `unknown_sensor_type=1`.
- **Ghi chú dung lượng volume `da_cnpm_242_kafka_data` (`6,06 GB`):** tổng kích thước toàn bộ topic hiện tại là `4.111.596.065 B`, trong đó phần lớn đến từ dữ liệu test backfill trước đó (`backfill.bf-30d.*`: `2,29 GB`; `backfill.bf-14d.*`: `1,07 GB`), còn `iot.sensor.raw` chiếm `715,24 MB`.

### 4.2. Độ trễ truy vấn cùng bộ lọc (`gh01 / z1 / temperature`, 20 cửa sổ × 1 giờ trong `2026-12-06`)

Toàn bộ `20/20` cửa sổ trả về đúng số dòng giống nhau giữa API và Spark (`row_count_match = true`, `720` dòng/giờ ở phần lớn cửa sổ; `20` lần Pass 1 đầu tiên rồi lặp lại `20` lần Pass 2 không restart service):

| Engine | Khởi tạo JVM / Session | Lần 1 Cold (ms) | Pass 1 (20 cửa sổ) p50 / p95 / max (ms) | Pass 2 Warm (20 cửa sổ) p50 / p95 / max (ms) |
| --- | ---: | ---: | ---: | ---: |
| **API `/api/bigdata/readings` (Cassandra)** | — | **`21,36`** | **`17,34` / `21,36` / `22,65`** | **`15,84` / `17,84` / `17,90`** |
| **Spark SQL trên Silver (`local[2]`, 1g)** | `962,78 ms` | **`348,00`** | **`233,42` / `255,28` / `348,00`** | **`195,01` / `239,37` / `250,68`** |

---

## E5 — Phục hồi khi có sự cố (`SIGKILL spark_streaming`)

Dùng lại trực tiếp phép đo **`F3`** trong [`docs/reports/fault-matrix.md`](../../docs/reports/fault-matrix.md) (`artifacts/fault/20261208-132600-fault/F3.json`):
- `SIGKILL spark_streaming`, chờ `120 s` (`2.023` offset tồn), bật lại cùng checkpoint HDFS/local: phục hồi hết lag trong **`40,62 s`**, `verify_q2` khớp **`4.064 / 4.064`** (`0` thiếu, `0` trùng trên `9.042` mẫu đối chiếu), **`111 / 111`** key Redis `latest` không bị lùi `event_time`.

---

## Top điểm nghẽn & đề xuất cho A01 / A02 / A00 (không sửa code nghiệp vụ)

1. **`simulator` đơn tiến trình MQTT QoS 1 (nút cổ chai A02 để lên `5.000 msg/s`):** bão hòa ở `2.930–2.973 msg/s` (`CPU 142%`). Đề xuất **A02** cho phép shard đa tiến trình/container simulator theo dải `greenhouse_id` hoặc dùng client C/Go (`libmosquitto`/Go Paho) khi benchmark `>= 3.000 msg/s`.
2. **`spark_streaming` `mem_limit: 3g` (nút cổ chai A01):** chạm `96,6%–99,97%` của `3g` ngay từ mức `100` tới `2.973 msg/s` và restart 2 lần khi chạy `r5000` 15 phút. Đề xuất **A01/A00** nâng lên `4g` cho demo 3×4 và tối thiểu `6g–8g` cùng tách Q2/Q4 nếu scale trên `2.000 msg/s`.
3. **`spark_bronze` `mem_limit: 1536m`:** đạt `76,67%` ở `r2000` (5m), **`83,40%` (`> 80%`) ở `r2000_15m`** và `89,27%` ở `r5000`. Đề xuất nâng lên `2g`.
4. **`mqtt_bridge` đơn luồng (`96,9%` max CPU ở `2.973 msg/s`):** sẽ trở thành điểm nghẽn ngay sau simulator nếu simulator được mở rộng lên `5.000 msg/s`.

---

## Danh sách 108 volume test benchmark đã tạo & giữ lại (theo Q3)

Tổng dung lượng 108 volume thuộc 12 project cô lập: **`~13,42 GB`** (`docker system df -v`). Tên đầy đủ từng volume là `<Prefix project>_<Hậu tố>`:

| Prefix project (`12` project × `9` volume) | `cassandra_data` | `data_processor_logs` | `hdfs_datanode` | `hdfs_namenode` | `kafka_data` | `mosquitto_data` | `redis_data` | `simulator_data` | `spark_checkpoints` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `greenhouse-bench-20261208-174000-bench-e1-r100` | `67.21MB` | `130.7kB` | `8.47MB` | `1.049MB` | `173.6MB` | `8.091kB` | `4.98MB` | `164B` | `24.82MB` |
| `greenhouse-bench-20261208-174000-bench-e1-r500` | `115.7MB` | `130.4kB` | `40.04MB` | `1.049MB` | `47.93MB` | `37.26kB` | `23.89MB` | `164B` | `122.6MB` |
| `greenhouse-bench-20261208-174000-bench-e1-r1000` | `196.3MB` | `134.1kB` | `83.85MB` | `1.049MB` | `75.75MB` | `73.73kB` | `48.44MB` | `164B` | `242.2MB` |
| `greenhouse-bench-20261208-174000-bench-e1-r2000` | `325MB` | `130.4kB` | `150.6MB` | `1.049MB` | `132.8MB` | `73.73kB` | `53.57MB` | `164B` | `484.6MB` |
| `greenhouse-bench-20261208-184600-e1-15m-e1-r2000` | `636.5MB` | `376.9kB` | `366MB` | `1.049MB` | `273.6MB` | `73.73kB` | `61.19MB` | `164B` | `1.306GB` |
| `greenhouse-bench-20261208-174000-bench-e1-r5000` | `462.5MB` | `133.9kB` | `250.3MB` | `1.049MB` | `582.2MB` | `98.04kB` | `5.955MB` | `164B` | `776.8MB` |
| `greenhouse-bench-20261208-174000-bench-e1-r5000-15m` | `933.7MB` | `373.5kB` | `550.3MB` | `1.049MB` | `395.8MB` | `98.04kB` | `27.33MB` | `164B` | `1.72GB` |
| `greenhouse-bench-20261208-174000-bench-e2-t1s` | `67.21MB` | `241.2kB` | `3.689MB` | `1.049MB` | `24.78MB` | `5.829kB` | `5.19MB` | `164B` | `6.516MB` |
| `greenhouse-bench-20261208-174000-bench-e2-t5s` | `67.21MB` | `241.4kB` | `3.687MB` | `1.049MB` | `24.76MB` | `5.829kB` | `4.319MB` | `164B` | `8.51MB` |
| `greenhouse-bench-20261208-174000-bench-e2-t10s` | `67.21MB` | `241.2kB` | `3.625MB` | `1.049MB` | `24.78MB` | `5.829kB` | `2.996MB` | `164B` | `5.398MB` |
| `greenhouse-bench-20261208-174000-bench-e3-local2` | `327.7MB` | `133.9kB` | `152.5MB` | `1.049MB` | `133.9MB` | `73.73kB` | `54.38MB` | `164B` | `497.1MB` |
| `greenhouse-bench-20261208-174000-bench-e3-local4` | `325.2MB` | `130.4kB` | `155.6MB` | `1.049MB` | `133.4MB` | `73.73kB` | `53.57MB` | `164B` | `481.3MB` |

---

## E6 — Nhiều người dùng đồng thời trên site (chế độ cloud)

- **Cách đo:** [`scripts/bench_users.py`](../../scripts/bench_users.py), chỉ gọi `GET` sau khi đăng nhập. Mỗi người dùng ảo mở một trang (tỉ lệ trang chính 25%, dashboard 25%, chi tiết zone 40%, cảnh báo 10%) và làm mới theo đúng chu kỳ của web. Mỗi bậc giữ 60 s, tự dừng khi lỗi vượt 5%.
- **Điều kiện:** site thật, 3 nhà kính × 4 zone, simulator vẫn chạy ~15 msg/s. Máy đo cách site ~200 ms (`/health` do nginx trả, p50 199–205 ms ở mọi bậc), nên mọi độ trễ dưới đây đã gồm ~200 ms này.

| Người dùng | Trước `b7fc3ea` (26/12): req/s · lỗi · p50 / p95 ms | `b7fc3ea` (27/12) | `9038b83` (27/12) | `7ff7956` (27/12) |
| ---: | --- | --- | --- | --- |
| 10 | 6,81 · 0,73% · 539 / 5.202 | 13,53 · 0% · 250 / 1.287 | 14,22 · 0% · 254 / 858 | **14,78 · 0% · 255 / 342** |
| 50 | 19,73 · 6,96% · 5.503 / 10.636 (tự dừng sau 8 s) | 52,84 · 0% · 594 / 3.005 | 59,91 · 0% · 435 / 1.766 | **68,87 · 0% · 255 / 410** |
| 100 | không chạy | 43,31 · 0,58% · 4.013 / 6.973 | 41,95 · 0,08% · 4.247 / 7.074 | **120,32 · 0,01% · 288 / 580** |
| 200 | không chạy | 29,84 · 2,73% · 5.871 / 8.609 (tự dừng sau 27 s) | 30,24 · 1,65% · 5.738 / 9.927 (tự dừng) | **119,79 · 0,06% · 1.377 / 2.332** |

- Spark không bị ảnh hưởng: e2e p95 8,3–8,5 s và lag 0 ở mọi bậc của cả ba bản đo ngày 27/12.
- Khi API bão hòa, request còn chờ trong hàng đợi của máy đo trước khi được gửi; bảng không gồm phần chờ này nên người dùng thật sẽ thấy chậm hơn. Hai bản trước: p95 7 s ở bậc 100, 22–23 s ở bậc 200. `7ff7956`: không chờ ở bậc 100, còn trung vị 4,4 s và p95 5,5 s ở bậc 200.
- **Kết luận:** 100 người dùng đồng thời chạy tốt. Ở 200 người dùng lỗi vẫn thấp nhưng thông lượng đứng ở ~120 req/s.

**Đo riêng từng API trên site** (6 s mỗi mức):

| API × số kết nối | `b7fc3ea`: req/s · p50 ms | `9038b83`: req/s · p50 ms | `7ff7956`: req/s · p50 ms |
| --- | ---: | ---: | ---: |
| `/catalog` × 50 | 233,9 · 205 | 224,8 · 208 | 235,4 · 205 |
| `/latest` × 50 | 193,6 · 239 | 188,5 · 242 | 189,8 · 239 |
| `/alerts` × 30 | 16,2 · – | 61,7 · 453 | 60,0 · 470 |
| `/alerts` × 60 | 24,5 · 2.118 | 63,4 · 656, thêm 239 lỗi 503 | 77,3 · 672, 0 lỗi |
| `/aggregates` 24 giờ × 10 | 2,1 · 4.017 | 2,6 · 3.118 | 2,1 · 3.548 |
| `/zones` × 20 | 5,7 · 2.995 | 5,9 · 3.067 | 63,4 · 305 |
| `/control/status` × 8 | 2,6 · 2.755 (`/catalog` kèm theo 5.232) | 5,0 · 1.383 (`/catalog` kèm theo 280) | 24,1 · 330 (`/catalog` kèm theo 206) |

- **Nguyên nhân bão hòa từ 100 người dùng của `9038b83`:** `/zones` và `/control/status` đọc kho tài liệu `core:document_store:v1`, một key JSON phải tải và giải mã trọn vẹn mỗi lần. Luồng thu thập nền chép thêm ~1,9 MB số đo mỗi ngày vào đó. Giả lập key 13 MB (7 ngày) tốn 155 ms CPU mỗi lượt `/zones` và trần 62 req/s với 100 kết nối, sát mức đo trên site; bỏ phần chép thì 7,5 ms và 297 req/s. Kích thước key trên site là ước tính, chưa đọc trực tiếp.
- **503 của `/alerts`:** 8 truy vấn cùng lúc cho mỗi request chạm giới hạn lưu lượng của Cosmos DB ở 60 kết nối liên tục, cao hơn nhiều nhịp `/alerts` của 200 người dùng (~6 req/s đo được khi đã bão hòa). Đã thêm chờ và hỏi lại.
- Cả hai đã sửa trong `7ff7956`.
- **Trần còn lại (~120 req/s)** là CPU của tiến trình API duy nhất (suy ra từ CPU mỗi request đo cục bộ nhân với số request, chưa đo trực tiếp trên VM). `/aggregates` chiếm khoảng 30–40%, trong đó gần nửa là đóng gói JSON.

**Giới hạn:** 5 tài khoản dùng chung cho mọi người dùng ảo; tỉ lệ trang là giả định; mỗi bậc chỉ đo một lượt.

---

## E7 — Hai nhánh Lambda cùng chạy dưới tải người dùng

- **Cách đo:** `bench_users.py --steps 50 --hold-s 840 --watch-batch`, 27/12/2026 04:13–04:29 UTC, bản `b7fc3ea`. Giữ 50 người dùng 14 phút, trùm lên một chu kỳ batch hằng giờ.

| Giai đoạn | API p50 / p95 | Spark e2e p95 (trung vị / cao nhất) | Lag |
| --- | ---: | ---: | ---: |
| Trước batch | 492 / 2.730 ms | 8.417 / 8.696 ms | 0 |
| Trong lúc batch chạy (04:19:58 → 04:27:40) | 432 / 2.560 ms | 8.427 / 15.908 ms | 0 |
| Sau batch | 712 / 4.646 ms | 8.310 / 9.209 ms | 0 |

- **Nhánh phục vụ:** 40.899 request, 48,6 req/s, 11 lỗi (0,03%), tất cả là `/aggregates` quá 15 s.
- **Nhánh tốc độ:** p95 vượt lên 15,9 s trong khoảng 2 phút đầu của batch rồi về 8,4 s; không tồn đọng.
- **Nhánh lô:** ~7,7 phút từ sự kiện mới nhất đọc được tới lúc ghi kết quả, bằng chu kỳ trước đó không có tải (03:14:57 → 03:22:43, 7,8 phút). Kết quả batch thấy trên API trễ 505 s so với sự kiện mới nhất nó chứa.
- **Hai nhánh khớp nhau** (36 chuỗi: 12 zone × nhiệt độ, độ ẩm đất, CO₂; ngày địa phương đã khép):

| Ngày | Số bản ghi batch / speed | Chênh số lượng | Chênh trung bình (TB / lớn nhất) | Min, max khớp |
| --- | ---: | ---: | ---: | ---: |
| 25/12/2026 | 412.833 / 410.259 | −0,62% | 0,0064% / – | 36/36 |
| 26/12/2026 | 413.303 / 410.667 | −0,64% | 0,0070% / 0,0369% | 36/36 |

Nhánh tốc độ ít hơn khoảng 0,6% số bản ghi; batch tính lại từ hồ dữ liệu nên đủ hơn. Nguyên nhân từng bản chênh chưa được truy.

**Giới hạn:** một chu kỳ batch, một lượt đo; chưa tách được đỉnh 15,9 s là do batch hay do dao động khác của VM.

---

## E8 — Nhánh lô theo lượng lịch sử, dữ liệu thật NOAA USCRN

- **Cách đo:** [`scripts/fetch_uscrn.py`](../../scripts/fetch_uscrn.py) tải dữ liệu, [`scripts/bench_batch.py`](../../scripts/bench_batch.py) chạy từng mức: nạp Bronze, B0, B1. Spark `local[2]`, driver 1 GB, cgroup 2 GiB như `spark_batch`. Máy 4 lõi, đĩa cục bộ, nên số đo không gồm mạng tới R2, Kafka hay Cassandra.

| Mức | Số đo | Bronze / Silver | Bronze + B0 + B1 | Số đo/giây | B0 / B1 mỗi ngày (trung vị) | RAM ẩn danh đỉnh |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 tháng (6/2024) | 3.848.695 | 490 / 151 MB | 114,0 + 81,3 + 38,9 s | 16.433 | 2,55 / 1,15 s | 1.399 MB |
| 1 tháng, lặp lại | 3.848.695 | 491 / 151 MB | 100,8 + 76,2 + 34,6 s | 18.189 | 2,40 / 1,02 s | 1.419 MB |
| 3 tháng (4–6/2024) | 11.639.127 | 1.481 / 461 MB | 275,9 + 289,5 + 127,7 s | 16.793 | 3,10 / 1,25 s | 1.598 MB |
| 1 năm (2024) | 46.965.618 | 5.944 / 1.902 MB | 949,9 + 1.533,5 + 890,1 s (56,2 phút) | 13.922 | 4,10 / 2,40 s | 1.620 MB |
| 3 năm (2022–2024) | 138.452.959 | 17.544 / 5.602 MB | 2.852,7 + 6.924,3 + 5.815,2 s (259,9 phút) | 8.880 | 6,20 / 5,23 s | 1.599 MB |

- Số dòng Bronze bằng số đo đếm riêng từ file nguồn ở mọi mức; 0 lần chạm OOM.
- Số đo ngoài dải của catalog bị loại khỏi Silver: 7,04% (tháng 6), 6,15% (3 tháng), 3,98% (cả năm 2024), 4,08% (3 năm).
- Bước nạp Bronze giữ ~2,6 s mỗi ngày dữ liệu ở mức 1 năm và 3 năm. Thời gian B0 và B1 mỗi ngày tăng theo tổng lịch sử trong hồ dù lượng dữ liệu mỗi ngày gần như không đổi: dữ liệu gấp 36 lần, tổng thời gian gấp ~70 lần.
- Nguyên nhân nhiều khả năng là liệt kê tệp: `read_bronze` và `read_silver` mở cả thư mục rồi mới lọc theo ngày. Chưa đo tách riêng.

**Giới hạn:** số đo ngoài trời ở Mỹ, không phải nhà kính, không có số đo đất. Từ mức 3 tháng trở lên, cùng máy có lúc còn chạy test, máy phát tải của E6, E7 và biên dịch báo cáo.
