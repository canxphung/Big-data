# ADR-0013: Lịch batch có phụ thuộc, khóa và retry

- Trạng thái: chấp nhận (2026-12-07, A06-07). Contract không đổi: khóa, trạng thái và lịch sử là dữ liệu nội bộ của
  `spark_batch`, nằm trong volume compose mới `batch_state`.
- Phạm vi:
  - `bigdata/spark/batch/scheduler.py`, `bigdata/spark/batch/joblock.py`;
  - `--result-file` và ngưỡng ngày của B3 (`train_soil_moisture.py`);
  - Makefile (`batch`, `rerun-day`, `batch-status`, `b3`, `backfill`, `backfill-b2`);
  - service `spark_batch` và `infra/spark/Dockerfile`.

## Bối cảnh

Kế hoạch (A06-07):

- schedule B0 → B1 → B2 có phụ thuộc thành công, retry và khóa;
- B3 chạy hằng tuần hoặc thủ công;
- không dùng ba cron lệch nhau 15 phút rồi giả định job trước đã xong;
- có CLI chạy lại một ngày.

Scheduler trước đó (ADR-0005, ADR-0007, ADR-0010) là một tiến trình Python chạy lần lượt từng `spark-submit`:

- B0 lỗi thì bỏ B1 và B2 của chu kỳ, nhưng B2 không phụ thuộc B1;
- B1 thử lại ở chu kỳ sau; B2 thử lại mỗi 15 phút, không giới hạn;
- trạng thái chỉ nằm trong RAM: khởi động lại thì chốt lại hôm qua và chạy lại B2;
- B3 không có lịch;
- không có khóa giữa các tiến trình. `make batch`, `make b3`, nạp backfill chạy bằng `docker compose run`, tức một
  container khác với giới hạn 2 GB riêng. Hai job có thể ghi chồng cùng partition, và hai JVM batch cùng lúc ăn vào
  khoảng 4–5 GB RAM còn trống của máy.

Thiết kế để Airflow làm phần mở rộng, nhưng Airflow tốn thêm khoảng 2 GB RAM.

## Quyết định

1. **Khóa `flock` trên volume `batch_state`** (`joblock.BatchLock`, file `/var/lib/batch/batch.lock`).
   - Service `spark_batch` gắn volume này. `docker compose run spark_batch ...` dùng cùng định nghĩa service nên cũng
     gắn nó. Mọi container trên máy thấy cùng một inode, nên `flock` có tác dụng giữa các container.
   - Kernel nhả khóa khi tiến trình giữ nó chết, kể cả bị kill -9, nên không có khóa treo cần dọn.
   - Job con nhận fd khóa qua `pass_fds`. Nếu tiến trình cha bị kill giữa chừng, job vẫn giữ khóa tới khi xong.
     `release` chỉ đóng fd của cha, không `LOCK_UN`, vì `LOCK_UN` nhả cả phần của con.
   - Chủ khóa (job, pid, host, lúc lấy) được ghi vào file khóa. `holder()` chỉ trả về chủ khi khóa đang bị giữ.
   - Phạm vi: mọi job Spark batch, cả live lẫn backfill. Mỗi lúc chỉ một JVM batch, đúng với ngân sách RAM của máy.
   - Scheduler giữ khóa cho cả chu kỳ, nên không job tay nào chen vào giữa B0 và B1.
   - Job tay chờ khóa tối đa `BATCH_LOCK_WAIT_S` (2 giờ), mỗi 60 s ghi ai đang giữ; hết giờ thì thoát mã 75.
   - Scheduler không chờ: thấy khóa bận thì thử lại ở tick sau (30 s), ghi chủ khóa một lần vào log và vào
     `status.json`.
   - Không chọn file khóa trên HDFS. Tạo file "nếu chưa có" là nguyên tử, nhưng khi job chết thì khóa treo; phải có
     lease, heartbeat và cách giành lại an toàn mà HDFS không hỗ trợ sẵn (không có compare-and-delete).
   - Giới hạn: khóa chỉ có tác dụng trên một máy.
2. **DAG B0 → B1 → B2.** B2 cho ngày D chỉ chạy khi B0 của chu kỳ thành công và B1 đã chốt D.
   - Đánh đổi: Cassandra hỏng thì B1 lỗi, và B2 chờ theo, dù B2 không đọc kết quả B1. Khi cần, chạy
     `make rerun-day DATE=... JOBS=b0,b2`.
   - B3 chỉ cần B0 thành công trong chu kỳ.
3. **Retry.**
   - Trong chu kỳ: mỗi job thử thêm `BATCH_RETRIES` lần (mặc định 1), cách `BATCH_RETRY_DELAY_S` (60 s). Quá timeout
     thì không thử lại, vì lần sau nhiều khả năng cũng quá.
   - Giữa các chu kỳ, B2 và B3 chờ `DAILY_STATS_INTERVAL_S` × 2^(số lần lỗi − 1), tối đa `BATCH_MAX_BACKOFF_S`
     (4 giờ).
   - B0 lỗi được tính là một lần lỗi của B1/B2/B3, để chúng không chạy lại B0 mỗi 30 s.
4. **B3 hằng tuần** (`B3_RUN_AT`, mặc định `mon 02:00`): học trên `B3_WINDOW_DAYS` (14) ngày tới hôm qua.
   - Ít hơn `B3_MIN_DAYS_WITH_DATA` (14) ngày có dữ liệu thì job chỉ ghi `features_5m`, thoát mã 3 và ghi
     `insufficient_data` vào `--result-file`. Scheduler coi đó là xong cho tuần, không thử lại.
   - Máy tắt đúng lúc đến hạn thì chạy bù trong tuần.
5. **Trạng thái lưu lại** (`state.json`):
   - nội dung: ngày B1 đã chốt, hàng chờ B1 do dữ liệu trễ, kết quả B2 theo ngày, B3 theo tuần ISO;
   - mỗi tick đọc lại, và đọc lại lần nữa ngay sau khi lấy khóa;
   - ghi nguyên tử (file tạm rồi `os.replace`), vẫn dưới khóa;
   - `run-day` cũng ghi vào đây, nên scheduler không chốt lại hay chạy lại B2 cho ngày đã chạy tay;
   - mỗi job ghi một dòng vào `history.jsonl`, chu kỳ cuối nằm ở `status.json`;
   - chỉ sửa trạng thái khi giữ khóa: một lần tao sửa ngoài khóa đã bị chu kỳ đang chạy ghi đè (bằng chứng bên dưới).
6. **CLI** (`scheduler.py`):
   - `run-day NGÀY [--force] [--jobs b0,b1,b2]`: B0 cho các ngày UTC mà ngày địa phương chạm tới, rồi B1, rồi B2;
     dừng ở job lỗi đầu tiên;
   - `run [--name] [--wait] -- LỆNH`: một lệnh bất kỳ dưới khóa, trả mã thoát của lệnh, ghi lịch sử;
   - `status`: chủ khóa, trạng thái, chu kỳ cuối, các job gần nhất.

   Makefile cho mọi job batch chạy tay đi qua `run`/`run-day`. Thêm `make rerun-day`, `make batch-status`.

## Bằng chứng (stack thật, 2026-12-07)

Test không cần Spark: 17 test scheduler, gồm:

- DAG, backoff, B3 hằng tuần (chạy bù, bỏ qua vì thiếu dữ liệu, thử lại), trạng thái lưu và đọc lại;
- khóa: một chủ mỗi lúc; tiến trình giữ khóa bị kill -9 thì khóa nhả; job con giữ khóa sau khi cha nhả;
- retry, timeout không thử lại, B0 lỗi chặn job sau;
- `run-day` theo DAG và dừng ở job lỗi, khóa bận trả mã 75, `run` trả mã thoát của lệnh.

Stack thật, tạo lại `spark_batch` lúc 02:02 thứ Hai (giờ VN):

- **Chu kỳ đầu** (state mới):
  - B0 55 s; B1 chốt 06/12 và tính hôm nay 18 s; B2 06/12 165 s;
  - B3 tuần 2026-W50 đến hạn vì đã qua 02:00 thứ Hai; lake realtime mới có 2/14 ngày dữ liệu nên `insufficient_data`.
  - Bản đầu coi mã 3 là lỗi nên thử lại vô ích một lần (84 s). Đã sửa (`ok_codes`): lần chạy lại mất 13 s, một lần.
- **Job tay chờ scheduler:**
  - `make batch JOB=daily DATE=2026-12-05` bắt đầu lúc 19:02:33Z, khi chu kỳ đã giữ khóa từ 19:02:08Z;
  - mỗi 60 s log "Đang chờ khóa batch … giữ bởi scheduler";
  - chạy ngay khi chu kỳ xong, kết thúc 19:07:45Z.
- **Scheduler chờ job tay:**
  - `make b3 RUN_ID=bf-30d` giữ khóa từ 19:23:04Z;
  - 19:25:07Z scheduler có việc đến hạn, thấy khóa bận, ghi chủ khóa vào log và `status.json`;
  - job tay xong lúc 19:26:49Z; chu kỳ B0 → B1 chạy trong tick kế tiếp.
  - Lần B3 này chạy code mới: version `20261030-ebeb648d7a` thay cho `20261030-e965c33359`; dataset hash và metrics
    test của cả bốn mô hình giống hệt.
- **`make rerun-day DATE=2026-12-05`:** 67 s, gồm:
  - B0 bỏ qua hai ngày UTC 04 và 05 vì bronze không đổi;
  - B1 402.993 bản, như trước;
  - B2 46 s.

  Trạng thái ghi B2 05/12 xong.
- **Sửa trạng thái ngoài khóa thì mất:** tao xóa mục B3 W50 trong `state.json` bằng một container khác, đúng lúc chu
  kỳ đang chạy. Cuối chu kỳ, scheduler ghi lại trạng thái nó đã đọc lúc đầu, xóa mất thay đổi đó. Làm lại qua
  `scheduler.py run -- …` thì lệnh chờ khóa, thay đổi được giữ, và B3 chạy lại ở chu kỳ sau.
- Volume `batch_state` thuộc user `spark`. Khởi động lại container không chốt lại ngày đã chốt và không chạy lại B2/B3
  đã xong.

## Hệ quả

- **Job tay có thể phải chờ:**
  - một chu kỳ scheduler (B0 khoảng 1 phút, cộng B2 khoảng 3 phút lúc 01:00, cộng B3 lúc 02:00 thứ Hai);
  - hoặc một job tay khác (nạp backfill 30 ngày khoảng 25 phút).

  Scheduler cũng có thể bị trễ chừng đó; heartbeat vẫn được chạm nên healthcheck không báo hỏng.
- B3 hằng tuần trên lake realtime chỉ học khi đủ 14 ngày dữ liệu. Hiện là `insufficient_data` mỗi tuần, khoảng 15 s.
- **Còn nguyên như cũ:**
  - bản ghi trễ của ngày UTC hiện tại vẫn làm B1 tính lại hôm qua mỗi chu kỳ (cùng kết quả, khoảng 20 s), vì B0 phát
    hiện thay đổi theo ngày UTC;
- **Chưa có:** khóa cho nhiều máy dùng chung một lake.

## Bổ sung (2026-12-07, sau review)

1. **B2 chạy lại khi có dữ liệu trễ.** Ngày B2 đã xong được mở lại một lần khi B0 ghi lại một ngày UTC **đã khép**
   (trước ngày UTC hiện tại) chạm tới ngày đó, sau khi B1 tính lại thành công. Danh sách ngày trễ (`late_pending`)
   nằm trong `state.json`, nên một lần B1 lỗi không làm mất nó.
   - Ngày UTC hiện tại đổi ở mọi lần B0 vì dữ liệu mới của hôm nay. Trước 07:00 giờ VN, ngày UTC đó còn chạm hôm qua,
     nên không thể coi thay đổi của nó là dữ liệu trễ. Bản đầu (quét B0 mỗi 5 phút, tính cả ngày UTC hiện tại) cho
     B2 chạy lại 72 lần mỗi đêm trong mô phỏng; khóa gần như bị giữ liên tục từ 01:00 tới 07:00.
   - Hệ quả: khi ngày UTC chạm hôm qua khép lại (07:00), B0 thấy nó đổi lần cuối và B2 chạy lại hôm qua một lần
     (~3 phút). Không phân biệt được bản ghi trễ của hôm qua với dữ liệu mới của hôm nay trong cùng một ngày UTC.
   - B0 vẫn chạy đầu mỗi chu kỳ, theo nhịp B1 (15 phút); không có vòng quét riêng.
2. **Retention** (`batch/retention.py`) chạy mỗi ngày sau `RETENTION_RUN_AFTER` (03:00), dưới cùng khóa, theo ngày UTC
   của partition: bronze `BRONZE_RETENTION_DAYS` (365), silver `SILVER_RETENTION_DAYS` (0 = giữ, như contract). Giá trị
   khác 0 phải ≥ 30 ngày. Bronze là output của file sink Q1: xóa thư mục `date=` không sửa `_spark_metadata`, và
   `spark.read.parquet(bronze)` khi đó lỗi ngay (Spark suy schema từ footer của file cũ nhất). B0 và verify_q1 đọc
   bronze bằng `common.transforms.bronze_schema` và lọc `date`; test Spark kiểm B0 sau khi xóa ngày cũ nhất.
   `lake.json` (bronze: "chưa có job xóa") cần A00 cập nhật.
3. **Cảnh báo:** job lỗi sau lần thử cuối (cả job chạy tay qua `run`) gửi JSON tới `BATCH_ALERT_WEBHOOK_URL` nếu đặt;
   URL không được ghi vào log.
