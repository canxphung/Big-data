# ADR-0011: Backfill lịch sử tách khỏi realtime

- Trạng thái: chấp nhận (2026-12-06, A06-01; phần sinh dữ liệu của A02-06). Contract: `lake.json` 1.4.0 (mục
  `backfills/{run_id}`: cây thư mục, topic, manifest, luật).
- Phạm vi:
  - bên sinh: `bigdata/simulator/greenhouse_sim/backfill.py`, và `faults.close`, `Simulation(dataset_id=...)`;
  - ghi Kafka: `bigdata/ingestion/mqtt_bridge/backfill.py`, service `backfill`;
  - nạp: `bigdata/spark/batch/backfill_ingest.py`;
  - B2 `--backfill`.

## Bối cảnh

Kế hoạch (A06-01) cần quy trình backfill:

- có seed, `dataset_id`, khoảng thời gian, số lượng và manifest;
- chạy nhỏ trước (1 ngày, ít zone), rồi 14–30 ngày;
- không bắt mọi máy tạo ngay 43 triệu bản.

Quy tắc backfill của kế hoạch:

- topic, consumer, checkpoint và thư mục lake riêng cho từng lượt (`backfill.<run_id>.*`, `/iot/backfills/<run_id>/`);
- job có điểm dừng, đọc hết lượt;
- không ghi Redis latest, không mở cảnh báo live, không điều khiển bơm từ lịch sử cũ;
- không đè dữ liệu phục vụ live.

A06 cần backfill vì hai lý do:

- B2 (ADR-0010) mới có khoảng 4 giờ có nhãn, mỗi loại lỗi kéo dài 1 lần;
- B3 cần ít nhất 14 ngày dữ liệu.

## Quyết định

1. **Sinh bằng chính simulator, theo giờ mô phỏng.**
   - `greenhouse_sim/backfill.py` chạy `Simulation` (mô hình, thiết bị, chèn lỗi theo seed) từ 00:00 giờ địa phương
     của `start_day` qua `days` ngày, nhanh hết mức CPU.
   - Không có bản thứ hai của mô hình, nên dữ liệu backfill và dữ liệu live cùng phân phối, cùng loại lỗi.
   - `boot_id` = `dataset_id` = `backfill-{run_id}`; `run_id` của ground truth = `run_id`. Cùng spec (run_id, ngày,
     số ngày, topology, seed, cấu hình lỗi) cho cùng bản tin và cùng `message_id` (có test).
   - Không zone nào nhận lệnh từ core: bộ điều khiển cục bộ tưới mọi zone. Không nhận lệnh chèn lỗi.
   - Hết khoảng thời gian thì `FaultInjector.close`: gửi bản tin còn giữ kèm nhãn, đóng lỗi kéo dài đang chạy. Mọi
     nhãn có bản tin, mọi lỗi có `end`.
2. **Ghi Kafka vào topic riêng của lượt, bỏ qua MQTT** (`mqtt_bridge.backfill`, image bridge).
   - Image bridge có thêm gói `greenhouse_sim` qua build context phụ, nên envelope là đúng `build_envelope` của bridge:
     `ingest_channel = backfill`, `bridge_id = backfill-{run_id}`.
   - Topic `backfill.{run_id}.sensor.raw` (3 partition), `.sim.ground_truth`, `.manifest`. Q1–Q6 không đọc các topic
     này, nên lịch sử không chạm Redis, cảnh báo hay bơm.
   - Trạng thái bơm không ghi (chỉ đếm), vì lịch sử tưới suy được từ `water_flow`.
   - Topic đã có dữ liệu thì dừng, để không trộn hai lần sinh vào một lượt.
   - Producer idempotent, `acks=all`. Lỗi giao bất kỳ thì thoát 1 và không ghi manifest.
3. **Manifest của bên sinh là "lượt đã xong".** Đó là bản cuối của topic manifest, ghi sau khi Kafka xác nhận mọi bản
   tin. Nội dung:
   - spec, seed, cấu hình lỗi, khoảng thời gian UTC, topology;
   - số bản theo loại cảm biến, nhãn theo loại/pha, invalid kỳ vọng theo lý do, bản sao của lỗi duplicate;
   - số dòng silver kỳ vọng mỗi ngày UTC;
   - offset từng partition, sha256 của code sinh, thời gian chạy.

   Số dòng silver kỳ vọng = bản tin hợp lệ khác nhau = bản tin cảm biến − malformed − spike vượt khoảng − bản sao.
   Nhãn của một bản tin luôn nằm cùng lô với bản tin hoặc bản sao của nó, nên bên sinh đếm được mà không cần nhớ hàng
   chục triệu `message_id`. Có test so cách đếm này với cách đếm vét cạn.
4. **Nạp bằng job Spark có điểm dừng** (`backfill_ingest.py`). Job từ chối lượt không có manifest. Các bước:
   - đọc hết topic (earliest → latest);
   - bronze dùng đúng `bronze_rows`/`ground_truth_rows` của Q1/Q6, ghi đè cả thư mục của lượt, nên nạp lại cho cùng
     kết quả;
   - silver qua B0 cho mọi ngày UTC của lượt.

   Không shuffle `raw_value`: Kafka source chia theo khoảng offset (`minPartitions`, khoảng 400 nghìn bản mỗi task). Đối
   chiếu với manifest:
   - offset mỗi partition bắt đầu ở 0 và đủ số bản (kiểm trên cột `kafka_*` của bronze, không đọc lại Kafka);
   - số dòng bronze, invalid theo lý do, số nhãn;
   - số dòng silver từng ngày, số bản trùng B0 đã bỏ;
   - `dataset_id`, `ingest_channel`.

   Kết quả ghi vào `/iot/backfills/{run_id}/_manifest.json`; thoát 0 chỉ khi mọi kiểm tra đạt.
5. **B1 không chạy cho backfill.** B1 ghi `iot.sensor_daily_stats`, bảng phục vụ của live.
6. **B2 chạy được trên lượt** (`correlation_anomaly.py --backfill RUN_ID`, `make backfill-b2`).
   - Cùng cây gold dưới gốc của lượt, mọi ngày của lượt.
   - Không có luật realtime, vì Q4 không xử lý backfill.
   - Chỉ chạy khi lượt nạp đạt mọi kiểm tra.
   - Báo cáo gộp cộng số đếm qua các ngày rồi mới tính tỷ lệ; không lấy trung bình các tỷ lệ.
7. **Lake là bản bền.** Kafka giữ topic backfill theo `--retention-days` (mặc định 7). Xóa topic hay thư mục lượt là
   việc của người vận hành, không có job tự xóa.

8. **B2 của lượt chạy mỗi ngày một `spark-submit`.**
   - `make backfill-b2` gọi `correlation_anomaly.py --backfill` bằng `python3`, không có JVM.
   - Tiến trình đó lấy ngày từ `--list-days` (dòng có tiền tố `B2_DAY`, vì log py4j cũng ra stdout), chạy từng ngày,
     rồi `--summary-only`.
   - Lý do: một JVM chạy liền nhiều ngày 1,4 triệu bản tăng RAM tới khi container 2 GB bị kill sau ngày thứ hai.
9. **Giảm RAM của B2 cho một ngày đủ dữ liệu.** Đo trên một ngày 1,44 triệu bản, đỉnh cgroup ban đầu là 2.007 MiB trên
   giới hạn 2.048: JVM 1.319, driver Python 369, worker Python 307. Ba thay đổi:
   - khoảng cách KMeans tính trong JVM (`vector_to_array`, `zip_with`/`aggregate`/`transform`), không dùng Python
     UDF;
   - chỉ gom về driver những nhãn chạm ngày đang chấm;
   - các bảng nhỏ (tham số cảm biến, lưới zone, catalog) dựng bằng literal trong JVM thay vì `createDataFrame` từ
     list Python.

   Sau khi sửa, đỉnh cgroup còn 1.572 MiB, kết quả không đổi. Thay đổi này áp dụng cho cả B2 live (một ngày live đủ 24
   giờ cũng có 1,44 triệu bản).

## Bằng chứng (stack thật, 2026-12-06)

Toàn bộ là dữ liệu giả lập. Profile demo: 3 nhà kính × 4 zone, 111 thiết bị. Tỷ lệ lỗi mặc định:

- spike 0,1%, duplicate 0,5%, late 1%, malformed 0,05% mỗi bản;
- stuck 1 lần/ngày/zone, dropout 1 lần/ngày/node;
- không có pump_fault và leak, vì hai lỗi này chỉ chèn bằng lệnh.

- **Lượt nhỏ trước (`bf-1d-small`, rồi `bf-1d` sau khi sửa biên):**
  - 1 ngày (16/11), 1 nhà kính × 2 zone: 245.319 bản cảm biến, 4.044 nhãn;
  - sinh 9 s (khoảng 27 nghìn bản/s), nạp 29 s;
  - 10/10 kiểm tra đạt;
  - B2: `zscore_local` bắt 230/232 spike, precision 0,99. KMeans bỏ qua vì chỉ có 48 zone-giờ.
- **Lượt 14 ngày (`bf-14d`, 17/11–30/11 giờ VN, seed 42):**
  - **Sinh:** 688 s (29.922 bản/s), 20.253.920 bản cảm biến, 334.132 nhãn:
    - 202.066 late, 100.987 duplicate, 20.291 spike, 10.020 malformed;
    - 183 stuck, 201 dropout, mỗi lỗi có đủ start/end.

    Topic cảm biến chiếm 1,03 GB trên đĩa Kafka (zstd), trong khi envelope gốc trung bình 756 B/bản.
  - **Nạp:** 699 s (bronze 352 s, B0 327 s).
    - Bronze: 918 file, 3,16 GB (156 B/dòng, gồm `raw_value`).
    - Silver: 45 file (15 ngày UTC × 3 nhà kính), 1,06 GB (53 B/dòng).
    - 10/10 kiểm tra đạt:
      - offset 3 partition (8,81/5,42/6,02 triệu, lệch do băm key của 111 thiết bị);
      - invalid đúng từng lý do: 3.318 `invalid_json`, 3.322 `invalid_schema`, 2.017 `out_of_range`,
        3.380 `unit_mismatch`;
      - 334.132 nhãn;
      - silver khớp từng ngày của cả 15 ngày UTC, tổng 20.140.896 dòng;
      - 100.987 bản trùng đã bỏ.
  - **B2 cả 14 ngày:** 156–209 s mỗi ngày.

    | Phương pháp | Đối tượng | Nhãn | Phát hiện | Cờ | Cờ khớp | Precision | Recall |
    | --- | --- | --- | --- | --- | --- | --- | --- |
    | zscore_local | spike trong khoảng | 18.274 | 18.229 | 18.285 | 18.229 | 0,997 | 0,998 |
    | zscore_local | mọi nhãn | | | 18.285 | 18.230 | 0,997 | |
    | zscore_level | spike trong khoảng | 18.274 | 17.749 | 30.737 | 17.749 | 0,577 | 0,971 |
    | kmeans | zone-giờ có lỗi kéo dài | 502 | 6 | 43 | 6 | 0,14 | 0,012 (FPR 0,011) |
    | kmeans | stuck / dropout | 214 / 302 | 2 / 4 | | | | 0,009 / 0,013 |

    - `zscore_local` chỉ có 55 cờ không khớp nhãn nào trên 20,1 triệu bản đã chấm.
    - `zscore_level` có 30.737 cờ.
    - KMeans có k 4–7 theo silhouette. Với mẫu lớn (502 zone-giờ có lỗi), KMeans theo giờ vẫn không bắt được lỗi
      3–15 phút, khớp kết luận của ADR-0010 trên mẫu nhỏ.
- **Lỗi tìm ra khi chạy và đã sửa:**
  - B2 nhiều ngày trong một JVM bị OOM (quyết định 8).
  - `--list-days` bắt nhầm dòng log py4j thành một ngày thừa (06/12). Ngày đó không có dữ liệu, các file của nó đã bị
    xóa khỏi thư mục của lượt, báo cáo gộp ghi lại cho đúng 14 ngày.
  - Biên cuối của lượt: simulator đóng dấu mọi bản tới hạn trong một bước 2 s bằng thời điểm cuối bước, nên các bản
    trong 2 s cuối bị đóng dấu đúng `end`. Với `bf-14d` là 37 bản lúc 2026-11-30T17:00Z, tức 00:00 ngày 01/12 giờ VN.
    Nay bên sinh chạy tới `end − 1 µs` (có test `max(event_time) < end`). `bf-14d` được giữ: 37 bản này nằm ngoài
    mọi ngày địa phương của lượt, và số đếm vẫn khớp manifest.
- **Live không bị ảnh hưởng:** trong và sau các lượt chạy, Redis latest vẫn mang giờ hiện tại, và luồng realtime
  (`spark_streaming`, `spark_bronze`, `mqtt_bridge`) chạy bình thường.
- **Test:**
  - 9 test thuần: khoảng thời gian, tái lập, đóng lượt, sự kiện trong khoảng, silver kỳ vọng so với đếm vét cạn,
    bộ ghi với producer giả, lỗi giao thì không có manifest;
  - 1 test điều phối B2;
  - 2 test Spark: nạp khớp manifest và nạp lại cho cùng kết quả; thiếu một bản thì báo lệch;
  - contract test cho quy ước topic và `run_id`.

## Hệ quả

- Có 14 ngày dữ liệu nhãn đầy đủ cho B3 (A06-05/06): silver theo ngày và gold/hourly_features dưới
  `/iot/backfills/bf-14d/`. Đây là dữ liệu giả lập, không phải đo thật.
- Backfill không có luật realtime: cảnh báo Q4 chỉ chấm trên live (ADR-0010).
- Giờ cuối của lượt luôn `complete = false`, vì không có dữ liệu sau nó. KMeans và tương quan bỏ 1 giờ mỗi lượt.
- **RAM của job nạp:** chạy B0 liền 15 ngày trong một JVM nên bộ nhớ ẩn danh tăng dần.
  - Đỉnh 1.808 MiB (JVM 1.799, heap 1 GB) trên giới hạn 2 GB.
  - `MALLOC_ARENA_MAX=2` (compose, `spark_batch`) đưa đỉnh xuống 1.622 MiB (JVM 1.614).
  - Cgroup vẫn chạm 2.048 MiB, nhưng phần vượt là page cache thu hồi được.
  - Ba lần nạp `bf-14d` (709, 672 s và lần đầu 699 s) cho cùng số đếm, 10/10 kiểm tra đạt.

  Máy còn khoảng 5 GB trống khi cả stack chạy, nên chưa nâng giới hạn. Nếu bị OOM thì chạy lại `backfill_ingest.py`,
  vì job ghi đè và cho cùng kết quả.
- **30 ngày (`bf-30d`, 01–30/10, seed 42, chạy 2026-12-07 cho B3, ADR-0012):**
  - 43.389.770 bản cảm biến, 713.848 nhãn; sinh 1.607 s (27.442 bản/s);
  - nạp 1.483 s, 10/10 kiểm tra đạt; silver 43.148.159 dòng đúng từng ngày UTC (31 ngày);
  - bronze 6,8 GB (1.953 file), silver 2,3 GB (93 file), Kafka 2,2 GB;
  - RAM ẩn danh đỉnh của job nạp 1.635 MiB, gần như bằng lượt 14 ngày (1.622): mỗi task Kafka cố định 400 nghìn bản,
    B0 chạy từng ngày, nên RAM không tăng theo số ngày.
- Topic và thư mục của lượt không tự xóa. Hiện có `bf-1d-small`, `bf-1d`, `bf-14d`, `bf-30d` (Kafka khoảng 3,3 GB
  tới khi hết retention, HDFS khoảng 12,8 GB).
