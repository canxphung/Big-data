# ADR-0010: B2 feature theo giờ, tương quan, bất thường và đánh giá theo ground truth

- Trạng thái: chấp nhận (2026-12-06, A06-04). Contract: `lake.json` 1.3.0 (thêm `gold/hourly_features`,
  `gold/correlation`, `gold/anomalies`, `gold/anomaly_evaluation` và báo cáo `gold/_reports/b2/day={day}.json`).
- Phạm vi:
  - `bigdata/spark/batch/correlation_anomaly.py` (job B2) và `batch/anomaly_eval.py` (đối chiếu, Python thuần);
  - `batch/scheduler.py` (B2 hằng ngày);
  - simulator: `fault_id` duy nhất giữa các lượt chạy, sửa ADR-0008.

## Bối cảnh

Kế hoạch (A06-04) cần:

- feature, tương quan và phát hiện bất thường;
- mực nước bồn join ở cấp nhà kính;
- mô tả rõ cảm biến thiếu và mẫu số;
- không coi mọi outlier của z-score hay cluster là nhãn đúng;
- đối chiếu ground truth bằng event ID hoặc khoảng thời gian, với tolerance công bố.

Mục 10.3 của kế hoạch thêm các yêu cầu cho cách chấm:

- tolerance thời gian, xử lý lỗi kéo dài (episode) và mẫu âm;
- recall không được chỉ tính trên các lỗi đã phát hiện;
- báo cáo đủ nguồn dữ liệu, khoảng thời gian, số dòng sau lọc, dữ liệu thiếu, feature, seed, tham số, metrics và phiên
  bản.

Thiết kế mục 8 đề xuất:

- z-score so với trung bình và độ lệch chuẩn 1 giờ, ngưỡng |z| > 4;
- KMeans theo giờ, k chọn bằng silhouette trong 4–8, đánh dấu điểm có khoảng cách tới tâm cụm vượt phân vị 99;
- chấm theo `bronze/ground_truth` (ADR-0009).

## Quyết định

1. **Đơn vị thời gian là ngày địa phương, như B1.**
   - Cửa sổ: `B2_WINDOW_DAYS` ngày (mặc định 7), đọc từ silver.
   - Bảng gold partition theo `day` (ngày địa phương), khác `date` (ngày UTC) của bronze và silver.
   - Giờ địa phương và giờ UTC chung ranh giới, vì múi giờ lệch một số giờ nguyên.
2. **`gold/hourly_features`: mỗi (nhà kính, zone, giờ) một dòng.**
   - Với mỗi cảm biến của catalog: mean/std/min/max, `n`, và `coverage` = n / floor(covered_s / period_s).
   - Mực nước bồn được join vào mọi zone của nhà kính.
   - Lưới gồm mọi zone của topology trong các giờ nhà kính có dữ liệu. Cảm biến hay zone im lặng có n = 0,
     coverage = 0, mean = null; không điền 0.
   - `covered_s` tính tới event time mới nhất của silver. Giờ chưa thấy dữ liệu nào sau nó thì `complete = false`.
   - Mỗi lần chạy ghi lại mọi ngày của cửa sổ, nên bản tới trễ đã vào silver cũng có trong feature.
3. **Tương quan là Pearson theo từng cặp** (`F.corr`), không dùng `Correlation` của MLlib.
   - Lý do: MLlib cần dòng đủ mọi cột, thiếu một cảm biến là bỏ cả giờ. Theo từng cặp thì mỗi cặp dùng các giờ có cả
     hai giá trị và ghi số giờ đó vào `n_hours`.
   - Chỉ tính trên giờ complete, theo từng zone và gộp mọi zone (`*`).
4. **Hai cách tính z-score theo bản tin, cùng ngưỡng 4, cửa sổ trượt [t − 1 h, t) cùng thiết bị.** Cửa sổ không gồm
   chính bản đang chấm.
   - `zscore_level`: cách của thiết kế, giữ làm mốc so sánh.
   - `zscore_local` là cách chính. Một bản bị đánh dấu khi lệch khỏi **cả hai** bản kề, cùng chiều. Điểm là độ lệch
     nhỏ hơn trong hai độ lệch, chia cho độ lệch chuẩn của sai phân bậc một trong 1 giờ trước đó.
   - Lý do chọn `zscore_local`:
     - Đo trên dữ liệu thật trước khi viết job, z theo mức đánh dấu cả lúc bơm bật/tắt (lưu lượng 0 ↔ 8 L/min), lúc
       đang tưới (độ ẩm đất tăng) và lúc mây thay đổi ánh sáng. Precision với spike chỉ khoảng 18%.
     - Bước nhảy thật chỉ lệch về một phía nên `zscore_local` không đánh dấu.
     - Chia cho độ lệch chuẩn của sai phân thì xu hướng trong giờ (nhiệt độ theo ngày) không làm loãng điểm.
   - Độ lệch chuẩn có sàn: 0,1% độ rộng `valid_range`, ví dụ 0,03 L/min cho lưu lượng. Cảm biến đứng yên (lưu lượng
     0 khi bơm tắt, ánh sáng 0 ban đêm) có độ lệch chuẩn 0, nên không có sàn thì không chia được.
   - Hai bản kề phải cách nhau không quá `stale_after_s`; bản ngay sau một lỗ dữ liệu không có bản kề.
   - Cần ít nhất 10 bản trong 1 giờ trước.
   - Chỉ chấm ngày đang chạy, đọc thêm 1 giờ trước và 10 phút sau ngày đó.
5. **KMeans theo zone-giờ.**
   - Vector: mean/std/coverage của 10 cảm biến, chuẩn hóa bằng `StandardScaler` trên cửa sổ.
   - Chỉ dùng giờ complete có đủ cảm biến (n ≥ 2).
   - k chọn theo silhouette trong [4, 8], seed 42.
   - Đánh dấu khoảng cách tới tâm cụm > phân vị 0,99 của cửa sổ.
   - Cụm nhỏ hơn 2% số zone-giờ không làm chuẩn: điểm trong đó đo tới tâm cụm lớn gần nhất. Nếu không, một zone-giờ
     lạ chiếm riêng một tâm có khoảng cách gần 0 và không bị đánh dấu (có test). Dữ liệu thật ngày 06/12 có một cụm 1
     điểm.
   - Mô hình fit trên cả cửa sổ, gồm ngày đang chấm. Đây là phát hiện bất thường không giám sát; không có dự báo trên
     tập tách riêng.
   - Bỏ qua khi có ít hơn 100 zone-giờ dùng được.
6. **Đánh giá** (`anomaly_eval.py`, chạy trên driver vì cờ, nhãn và cảnh báo mỗi ngày chỉ vài nghìn):
   - **Phạm vi:** chỉ các lượt simulator (`boot_id`) có nhãn, tới event time cuối cùng đã vào silver. Lượt không có
     nhãn có thể là lượt tắt chèn lỗi hoặc lượt mất nhãn. Cờ ngoài phạm vi vẫn ghi, với `gt_match = out_of_scope`.
     Nhãn và cảnh báo sau mốc silver (B0 trễ tới 15 phút) không tính, cho cả hai phía.
   - **Định danh nhãn:** cặp (`boot_id`, `fault_id`). Các bản trùng at-least-once bị bỏ theo (`boot_id`, `fault_id`,
     `phase`). Lỗi kéo dài không có bản `end` kết thúc lúc lượt chạy của nó dừng.
   - **Theo bản tin (z-score):**
     - Khớp lỗi tức thời theo `message_id`.
     - Khớp lỗi kéo dài theo thiết bị bị tác động trong [start − 120 s, end + 120 s]. Với `pump_fault` và `leak`,
       thiết bị bị tác động chỉ là cảm biến lưu lượng của zone.
     - Recall chỉ tính trên spike trong khoảng hợp lệ có bản tin trong silver. Spike vượt khoảng là invalid, thuộc
       luật `out_of_range`.
     - Hai mức precision: `spike` (cờ khớp spike / mọi cờ) và `any_label` (cờ khớp bất kỳ nhãn nào).
   - **Theo zone-giờ (KMeans):**
     - Một giờ là dương khi giao một lỗi kéo dài của zone. Lỗi của node bồn nước tính cho mọi zone của nhà kính.
     - Chỉ chấm giờ có ít nhất nửa thời gian nằm trong phạm vi.
     - Đếm đủ TP/FP/FN/TN, có FPR, và recall theo từng loại lỗi.
   - **Luật realtime Q4** (Cassandra `iot.alerts`):
     - Recall theo đơn vị (nhãn, thiết bị kỳ vọng, luật kỳ vọng). Precision theo cảnh báo của 5 luật lỗi.
     - `threshold` không có ground truth nên đếm riêng.
     - Cảnh báo khớp nhãn khi cùng luật, thiết bị thuộc lỗi đó, và:
       - `out_of_range`: `started_at` trong [start − 5 s, start + 120 s];
       - luật của lỗi kéo dài: khoảng [started_at, resolved_at] giao [start, end + 120 s].
     - Không so `started_at` cho lỗi kéo dài, vì `started_at` của `device_silent` là lần cuối thấy thiết bị, của luật
       bơm là đầu cửa sổ 60 s. Sau một lần deploy, lần cuối thấy có thể nằm ở lượt chạy trước.
     - Cảnh báo `device_silent` của mọi cảm biến trong node dropout được tính là do lỗi đó. Recall chỉ tính các cảm
       biến trong `silent_expected`.
     - Cảnh báo không khớp trong khoảng một lượt chạy dừng thì ghi `explained = simulator_restart`, nhưng vẫn là cờ
       sai trong precision.
   - Ground truth chỉ dùng để chấm sau khi phát hiện, không làm feature.
7. **`fault_id` duy nhất giữa các lượt chạy.**
   - `fault_id` sinh từ RNG riêng, seed `{seed}:{boot_id}:fault_id`, như `message_id`.
   - Trước đây nó lấy từ RNG chèn lỗi `{seed}:faults`, nên mọi lượt cùng seed lặp lại cùng dãy `fault_id`. Nhãn của
     lượt sau trùng khóa với lượt trước.
   - RNG chèn lỗi không còn bị lấy số cho id, nên cùng seed vẫn cho cùng chuỗi lỗi (có test).
   - `verify_q6.py` cũng nhóm lỗi kéo dài theo (`boot_id`, `fault_id`).
8. **Lịch chạy:** scheduler chạy B2 cho hôm qua một lần sau `B2_RUN_AFTER` (01:00), sau B0 trong cùng chu kỳ.
   - B0 lỗi thì không chạy B2. B2 lỗi thì thử lại sau 15 phút.
   - B2 không phụ thuộc kết quả B1.
   - Chạy tay: `make batch JOB=anomaly DATE=...`. Hôm nay cũng chạy được, báo cáo ghi `is_partial`.
   - Chưa có khóa liên tiến trình (A06-07).
9. **Báo cáo JSON mỗi ngày gồm:**
   - cửa sổ và số zone-giờ mỗi ngày, mốc dữ liệu, zone-giờ thiếu từng cảm biến;
   - số bản đã chấm theo phương pháp, sàn độ lệch chuẩn;
   - feature, k, silhouette từng k, kích thước cụm, ngưỡng;
   - nhãn theo loại, phạm vi, tolerance, metrics;
   - thời gian từng bước;
   - phiên bản Spark/Python và sha256 của hai file B2 (image không có git).

   Dòng đầu báo cáo ghi rõ dữ liệu là giả lập.

## Bằng chứng (stack thật, 2026-12-06)

Toàn bộ dữ liệu do simulator sinh. Phần có nhãn chỉ gồm ba lượt chạy, từ 08:57 tới 12:52 UTC.

- **Ngày 06/12 (số tạm), 1.027.646 bản, chấm trên ba lượt có nhãn:**

  | Phương pháp | Đối tượng | Nhãn | Phát hiện | Cờ | Cờ khớp | Precision | Recall |
  | --- | --- | --- | --- | --- | --- | --- | --- |
  | zscore_local | spike trong khoảng | 206 | 204 | 233 | 204 | 0,876 | 0,990 |
  | zscore_local | mọi nhãn | | | 233 | 233 | 1,000 | |
  | zscore_level | spike trong khoảng | 206 | 198 | 698 | 198 | 0,284 | 0,961 |
  | zscore_level | mọi nhãn | | | 698 | 323 | 0,463 | |
  | kmeans | zone-giờ có lỗi kéo dài | 6 | 0 | 0 | 0 | | 0 (FPR 0, 30 mẫu âm) |
  | Q4 out_of_range | | 24 | 24 | 24 | 24 | 1,000 | 1,000 |
  | Q4 device_silent | | 24 | 24 | 34 | 26 | 0,765 | 1,000 |
  | Q4 stuck_sensor, pump_no_flow, leak | | 1 mỗi luật | 1 | 1 | 1 | 1,000 | 1,000 |
  | Q4 tổng | | 51 | 51 | 61 | 53 | 0,869 | 1,000 |

  Ghi chú cho từng dòng:
  - **zscore_local:** 29 cờ không phải spike là lưu lượng trong đợt `leak` (1,2 L/min dao động khi bơm tắt), tức là
    bất thường thật.
  - **zscore_level:**
    - 375 cờ không khớp nhãn nào;
    - 104 cờ là lưu lượng trong đợt leak;
    - 16 cờ quanh dropout.
  - **Q4:** 8 cảnh báo sai đều là `device_silent` lúc simulator khởi động lại. `threshold` có 52 cảnh báo, không chấm.
  - **KMeans:**
    - k = 8, silhouette 0,46;
    - một cụm 1 điểm và một cụm 3 điểm được xử lý theo quyết định 5;
    - 1 cờ trong ngày, nằm ngoài phạm vi nhãn;
    - lỗi kéo dài chỉ dài 3–15 phút nên gần như không đổi được feature của cả giờ.
- **Ngày 05/12 (chưa bật chèn lỗi), 402.993 bản, không có lượt nào có nhãn:**
  - `zscore_local` đánh dấu 3 bản:
    - 2 bản mực nước 98,7–99,1% giữa các bản 100%;
    - 1 bản lưu lượng vọt lên lúc bơm vừa bật (8,13 rồi 7,6 L/min).
  - `zscore_level` đánh dấu 672 bản.
- **Tương quan gộp, 360 zone-giờ, cửa sổ 30/11–06/12 (có dữ liệu từ 05/12):**
  - nhiệt độ ↔ độ ẩm −0,998;
  - ánh sáng ↔ CO₂ −0,983;
  - nhiệt độ ↔ ánh sáng +0,966;
  - mực nước ↔ lưu lượng −0,394;
  - độ ẩm đất ↔ lưu lượng −0,017 theo giờ.

  Chiều của ba cặp đầu đúng như thiết kế dự kiến. Độ lớn gần ±1 phản ánh mô hình của simulator, không phải đo thật.
- **Lỗi tìm ra nhờ đối chiếu:**
  - Lần chạy đầu có 11 cờ `zscore_local` "sai" và 2 cảnh báo `out_of_range` không khớp. Thật ra đó là spike có nhãn:
    nhãn bị mất khi gộp theo `fault_id`, vì ba lượt chạy cũ dùng chung 118, 229 và 195 `fault_id` với các lượt khác.
    Lượt mới sau khi sửa có 27 `fault_id`, không trùng cái nào.
  - Lần chạy đầu tính 3 cảm biến chu kỳ 30–60 s là bỏ sót `device_silent`. Dropout bắt đầu 19 s sau khi simulator
    khởi động lại, nên lần cuối thấy các cảm biến đó nằm ở lượt trước. Đổi sang so khoảng giao thì khớp.
  - Một spike lúc 11:58:13 bị tính là bỏ sót, vì silver mới tới 11:57:59 nên cảnh báo của nó nằm ngoài phạm vi. Nay
    nhãn và cảnh báo cùng dừng ở mốc silver.
- **Chạy lại 05/12 cho cùng kết quả:** cùng 676 `anomaly_id`, cùng 585 hệ số tương quan (so hash), cùng phần
  zscore/KMeans/thiếu dữ liệu trong báo cáo.
- **Hiệu năng:**
  - B2 ngày 06/12 mất 147 s, trong đó z-score 124 s (cửa sổ trượt 1 giờ trên 1 triệu bản);
  - B2 ngày 05/12 mất 50–64 s;
  - RAM container `spark_batch` đỉnh 1,39 GB (giới hạn 2 GB, driver 1 GB);
  - gold sau hai ngày: hourly_features 120 KB, anomalies 190 KB, correlation 15 KB, evaluation 11 KB.
- **Test:**
  - 12 test thuần: nhãn, khớp cờ/cảnh báo, zone-giờ, metrics, cột, lịch B2;
  - 5 test Spark: feature, z-score, KMeans, tương quan, `run_day` trên lake tạm;
  - test simulator: `fault_id` duy nhất;
  - contract test cho 4 bảng gold.

## Hệ quả

- **Mẫu nhỏ:** khoảng 4 giờ có nhãn, 6 zone-giờ dương, 1 lỗi mỗi loại kéo dài. Số liệu precision/recall của lỗi kéo
  dài chưa đủ để kết luận; cần chạy dài hơn hoặc backfill (A06-01).
- **KMeans theo giờ không bắt được lỗi 3–15 phút.** Đó là kết quả đo được, không phải lỗi code. Lỗi kéo dài hiện do
  luật Q4 bắt (51/51). Muốn KMeans có ích thì cần feature 5 phút (`features_5m` của B3) hoặc lỗi dài hơn.
- **Cờ sai của `zscore_local`:** bơm vừa bật có thể vọt một bản, mực nước ở mức đầy có thể tụt một bản. Cả hai đều
  hiếm (3 trên 403 nghìn bản ở ngày không có lỗi).
- **Cờ sai của `device_silent` lúc deploy simulator** là im lặng thật nhưng không có nhãn. Báo cáo tách riêng các cờ
  này, nhưng precision vẫn tính chúng là sai.
- **Ground truth cũ** (trước bản sửa simulator) chỉ đọc đúng khi định danh bằng (`boot_id`, `fault_id`). Mọi chỗ đọc
  nhãn phải làm như vậy.
- **RAM:** một ngày live đủ 24 giờ (1,44 triệu bản) ban đầu đẩy B2 lên 2.007 MiB trên giới hạn 2 GB. ADR-0011
  (quyết định 9) bỏ Python UDF và worker Python, đỉnh còn 1.572 MiB.
- **Chưa có khóa liên tiến trình:** `make batch JOB=anomaly` chạy đúng lúc scheduler đang chạy B2 có thể ghi chồng
  `hourly_features` (A06-07).
