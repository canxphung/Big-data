# ADR-0012: B3 dự báo độ ẩm đất 30 phút tới

- Trạng thái: chấp nhận (2026-12-07, A06-05, A06-06). Contract: `lake.json` 1.5.0 (mục `gold/features_5m` và
  `models/soil_moisture/{version}`).
- Phạm vi:
  - job `bigdata/spark/batch/train_soil_moisture.py`, chạy bằng `make b3`;
  - không có serving: kế hoạch chỉ mở forecast API khi có inference thật.

## Bối cảnh

Kế hoạch giao hai việc:

- **A06-05:**
  - resample 5 phút, nhãn đúng `t + 30 phút`;
  - lag và feature chỉ lấy quá khứ;
  - không dùng `lead(6)` khi thiếu bin làm nhảy thời gian;
  - chia train/validation/test theo ngày, purge biên theo horizon và lookback.
- **A06-06:**
  - so persistence, LinearRegression, RandomForest, GBT;
  - imputer, scaler và chọn tham số chỉ fit trên train/validation theo thời gian, không chia ngẫu nhiên;
  - báo RMSE/MAE/R², cả theo zone;
  - lưu dataset hash, seed, split, danh sách feature và version của model.

Nghiệm thu: ít nhất 14 ngày dùng cho train, tập test độc lập theo thời gian. GBT tốt hơn baseline là mục tiêu nghiên
cứu; nếu chưa đạt thì báo đúng số.

Thiết kế (mục 8) dùng `lead(soil_moisture, 6)`, chia 80/20 theo ngày và `TrainValidationSplit` (MLlib chia ngẫu
nhiên).

Độ ẩm đất trong simulator:

- giảm do bốc thoát hơi, chỉ ban ngày (khoảng 1,5 %/giờ khi nắng đủ), đứng yên ban đêm;
- bộ điều khiển cục bộ bật bơm khi độ ẩm thật dưới 30 %, tắt khi trên 60 %; bơm chạy thêm 1,5 %/phút, nên một lần tưới
  kéo dài khoảng 20 phút;
- trên `bf-14d`, mỗi zone tưới khoảng 2–3 ngày một lần. Sai số 30 phút của persistence khoảng 0,11 % ban đêm,
  2–4 % ban ngày (RMSE theo giờ).

## Quyết định

1. **`gold/features_5m`: mỗi (nhà kính, zone, bin 5 phút UTC) một dòng.**
   - Mỗi cảm biến của catalog có `mean` và `n`.
   - `water_flow_on_n` đếm bản lưu lượng ≥ `pump_on_no_flow_below` của catalog (0,5 L/min). Tỷ lệ bản có nước dùng
     được dù nhiễu đo: lưu lượng 0 với nhiễu σ = 0,15 vẫn có vài bản vượt 0,5 trong một bin 150 bản.
   - Mực nước join vào mọi zone của nhà kính, như `hourly_features`.
   - Lưới: mọi zone trong các bin nhà kính có dữ liệu; thiếu thì n = 0 và mean null.
   - `mean` làm tròn 6 chữ số. Tổng số thực đổi theo thứ tự cộng, nên không làm tròn thì hash dataset có thể khác giữa
     hai lần chạy.
2. **Nhãn và feature theo thời gian, không theo thứ tự dòng.**
   - Dự báo phát lúc t = cuối bin hiện tại [b, b + 5 phút).
   - Nhãn: trung bình độ ẩm của bin bắt đầu đúng b + 30 phút, tức bin kết thúc lúc t + 30 phút.
   - Mọi giá trị theo thời gian lấy bằng khung `rangeBetween(offset, offset)` trên giây của bin. Thiếu bin thì nhãn
     hay lag là null, không trượt sang bin khác như `lead(6)` (có test).
   - Feature chỉ dùng bin bắt đầu ≤ b:
     - độ ẩm hiện tại, lag 5/15/30 phút, chênh 30 phút;
     - temperature, humidity, light, co2, soil_temperature, soil_ec;
     - `hour_sin`, `hour_cos` của t;
     - tỷ lệ bản có nước trong bin và trong 30 phút;
     - số phút từ bin tưới gần nhất (bin có ≥ 50 % bản có nước), trần 180 phút.
   - Có test: bỏ toàn bộ dữ liệu sau t thì feature của mọi dòng ≤ t không đổi.
   - `pump_window` (có tưới trong 30 phút trước hoặc 30 phút tới) dùng dữ liệu tương lai, nên chỉ để chia nhóm khi
     đánh giá.
   - Thiếu độ ẩm hiện tại hoặc thiếu nhãn thì bỏ mẫu. Feature khác thiếu thì Imputer điền trung vị. Feature không có
     giá trị nào trong train thì bỏ và ghi vào báo cáo.
3. **Chia tập theo ngày địa phương, có purge.**
   - Test là 20 % số ngày cuối, validation là 15 % số ngày trước đó, train là phần đầu (làm tròn, mỗi tập ≥ 1 ngày).
     14 ngày cho 9/2/3; 30 ngày cho 19/5/6.
   - Không dùng `TrainValidationSplit` vì nó chia ngẫu nhiên.
   - Purge: một dòng chỉ được giữ khi [b − 3 giờ, b + 35 phút] nằm trong khoảng của tập. Đầu khoảng là dữ liệu cũ nhất
     feature dùng (trần 180 phút), cuối khoảng là hết bin nhãn. Mỗi biên của mỗi tập mất 42 bin mỗi zone.
4. **Model học mức thay đổi Δ = nhãn − độ ẩm hiện tại.**
   - Mỗi Pipeline gồm Imputer (trung vị) → VectorAssembler → [StandardScaler, chỉ LR] → model học Δ → `SQLTransformer`
     cộng lại độ ẩm hiện tại. Pipeline đã lưu trả thẳng giá trị dự báo (có test).
   - Lần chạy đầu học thẳng mức độ ẩm (30–64 %). Cây hồi quy dự báo bằng hằng số theo lá, nên ở 98 % thời gian không
     tưới chúng sai hơn persistence cả RMSE lẫn MAE (bằng chứng bên dưới).
   - LR không đổi đáng kể, vì học Δ tương đương cộng 1 vào hệ số của độ ẩm hiện tại.
5. **Chọn tham số trên validation, chấm test một lần.**
   - Mỗi tổ hợp của lưới cố định được fit trên train và chấm RMSE trên validation:
     - LR: `regParam` 0; 0,01; 0,1;
     - RF: 50 hoặc 100 cây × sâu 8 hoặc 12;
     - GBT: 50 hoặc 100 vòng × sâu 4 hoặc 6, `stepSize` 0,1;
     - seed 42.
   - Model cuối fit lại trên train + validation với tham số đã chọn, rồi chấm test.
   - Imputer và scaler nằm trong Pipeline, nên chỉ học từ tập được fit.
   - Persistence (giá trị hiện tại) chấm trên đúng các dòng đó.
6. **Lưu theo version tất định:** `models/soil_moisture/{ngày cuối}-{sha256 của dataset, cấu hình, lưới, code}`.
   - Mỗi version gồm Pipeline của ba mô hình học, `predictions/` (mọi dòng test với dự báo của bốn mô hình) và
     `report.json`.
   - Report gồm: dataset hash, seed, ngày và số dòng từng tập kèm số dòng bị purge, tỷ lệ thiếu của từng feature,
     lưới và RMSE validation, RMSE/MAE/R² trên test (tổng, theo zone, theo `pump_window`), mức cải thiện so với
     persistence, feature importance của RF/GBT, hệ số chuẩn hóa của LR, thời gian, phiên bản.
   - Chạy lại với cùng dữ liệu và cấu hình cho cùng version và ghi đè thư mục đó. Hash code là sha256 của cả file
     job, nên sửa file (kể cả comment) cũng đổi version.
   - Dataset hash = sha256(số dòng, XOR và tổng xxhash64 từng dòng), nên không phụ thuộc thứ tự dòng.
7. **Bộ nhớ trong container 2 GB.**
   - `maxMemoryInMB = 64` cho RF/GBT. Mặc định 256 MB mỗi task; hai task song song với RF 100 cây sâu 12 làm tràn heap
     1 GB. Giới hạn nhỏ chỉ chia việc tìm split thành nhiều lượt quét, không đổi cây.
   - `make b3` chạy driver với `-XX:+UseSerialGC`. Native Memory Tracking cho thấy cấu trúc của G1 chiếm 117 MB ngoài
     heap; đây là job batch dữ liệu nhỏ, không cần GC song song.
8. **Chạy tay** (`make b3 RUN_ID=...` hoặc `make b3 TO=... WINDOW=14`). Lịch hằng tuần thuộc A06-07. Lake realtime
   chỉ học trên ngày đã xong (`--to` trước hôm nay).

   A06-07 (ADR-0013) thêm cho job này `--result-file`, ngưỡng `B3_MIN_DAYS_WITH_DATA` (14) và mã thoát 3 khi chưa đủ
   ngày. Các version bên dưới do code của commit `3b21e14` tạo ra; code sau đó cho version mới với cùng metrics.

## Bằng chứng (stack thật, 2026-12-07)

Toàn bộ là dữ liệu giả lập: 3 nhà kính × 4 zone, tỷ lệ lỗi mặc định của ADR-0011.

### `bf-14d` (17–30/11, seed 42)

- **Dữ liệu:**
  - 20.140.859 bản silver trong 14 ngày địa phương; 48.384 dòng `features_5m`;
  - 46.872 mẫu dùng được: train 30.600 (9 ngày), validation 6.408 (2 ngày), test 9.864 (3 ngày);
  - mỗi tập bị purge 504 dòng (12 zone × 42 bin);
  - không mẫu nào thiếu độ ẩm hiện tại hay thiếu nhãn: dropout ngắn hơn một bin;
  - hash dataset `711cd112e6b7…`.
- **Lần 1, học thẳng mức độ ẩm** (version `20261130-d32baf88d6`, giữ trên HDFS làm bằng chứng):

  | Mô hình | RMSE | MAE | R² | RMSE so với persistence |
  | --- | --- | --- | --- | --- |
  | persistence | 2,152 | 0,418 | 0,942 | — |
  | LinearRegression | 1,815 | 0,433 | 0,959 | −16 % |
  | RandomForest (100 cây, sâu 12) | 0,933 | 0,308 | 0,989 | −57 % |
  | GBT (100 vòng, sâu 4) | 0,988 | 0,311 | 0,988 | −54 % |

  Tách theo nhóm:

  | Nhóm | Dòng | persistence RMSE / MAE | RF RMSE / MAE | GBT RMSE / MAE |
  | --- | --- | --- | --- | --- |
  | Không tưới | 9.698 | 0,313 / 0,222 | 0,486 / 0,261 | 0,481 / 0,254 |
  | Có tưới trong ±30 phút | 166 | 16,4 / 11,9 | 6,16 / 3,05 | 6,67 / 3,65 |

  Cây thắng tổng thể chỉ nhờ 1,7 % dòng quanh lúc tưới. Ở phần còn lại chúng sai hơn persistence. GBT dựa 76 % vào
  độ ẩm hiện tại: nó học lại mức độ ẩm bằng các hằng số theo lá.

  Chạy bốn lần (G1, G1 có Native Memory Tracking, SerialGC) cho cùng version, cùng hash, cùng metrics.
- **Lần 2, học Δ** (version `20261130-9b256bc65a`):

  | Mô hình | RMSE | MAE | R² | RMSE so với persistence |
  | --- | --- | --- | --- | --- |
  | persistence | 2,152 | 0,418 | 0,942 | — |
  | LinearRegression | 1,815 | 0,443 | 0,959 | −16 % |
  | RandomForest (50 cây, sâu 8) | 0,884 | 0,151 | 0,990 | −59 % |
  | GBT (50 vòng, sâu 6) | 1,157 | 0,168 | 0,983 | −46 % |

  | Nhóm | Dòng | persistence RMSE / MAE | RF RMSE / MAE | GBT RMSE / MAE |
  | --- | --- | --- | --- | --- |
  | Không tưới | 9.698 | 0,313 / 0,222 | 0,394 / 0,096 | 0,604 / 0,102 |
  | Có tưới trong ±30 phút | 166 | 16,4 / 11,9 | 6,11 / 3,32 | 7,63 / 3,99 |

  - Lúc không tưới, MAE của cây giảm còn chưa tới một nửa persistence. RMSE vẫn cao hơn: gần ngưỡng 30 % mô hình đặt
    cược một phần vào lần tưới có thể tới, nên vài dòng sai lớn. Đây là dự báo tối ưu theo bình phương sai số, không
    phải lỗi. Nhóm "không tưới" được chia bằng chính kết quả tương lai, nên persistence đương nhiên gần đúng ở đó; số
    so sánh công bằng là số tổng.
  - Chạy lại bằng `make b3 RUN_ID=bf-14d` cho cùng version, cùng RMSE validation của từng tổ hợp, cùng metrics test.
  - GBT kém RF trên test dù tốt hơn trên validation (0,932 so với 0,947). Validation 2 ngày chỉ có vài lần tưới, nên
    việc chọn tham số nhiễu.
  - Quan trọng nhất với cả hai cây: tỷ lệ bơm trong bin, độ ẩm và lag, nhiệt độ.
  - Theo zone (RMSE test): persistence 0,31 ở gh01/z1 (không tưới trong 3 ngày test), 2,23–2,26 ở 11 zone còn lại;
    RF 0,12–1,48; GBT 0,11–2,26.
- **Thời gian và RAM:**
  - 181 s: `features_5m` 15 s cho 20 triệu bản silver, tạo mẫu 3 s, chọn tham số 131 s, fit cuối và lưu 32 s;
  - RAM ẩn danh đỉnh 1.589 MiB với SerialGC;
  - với G1 (lần 1): 1.746–1.855 MiB; NMT lúc đó: heap 1.024 MB, metaspace 230 MB, GC 117 MB, code cache 105 MB,
    khoảng 220 MB ngoài NMT;
  - trước khi giới hạn `maxMemoryInMB`: `OutOfMemoryError: Java heap space` ở RF 100 cây sâu 12.

### `bf-30d` (01–30/10, seed 42): lượt nghiệm thu

Lượt mới, để train đủ 14 ngày: `bf-14d` chỉ cho 9 ngày train.

- **Sinh và nạp (ADR-0011):**
  - 43.389.770 bản cảm biến, 713.848 nhãn; sinh 1.607 s (27.442 bản/s);
  - nạp 1.483 s, 10/10 kiểm tra đạt, silver 43.148.159 dòng đúng từng ngày UTC (31 ngày);
  - RAM ẩn danh đỉnh của job nạp 1.635 MiB (`bf-14d`: 1.622);
  - Kafka 2,2 GB, HDFS 8,7 GB (bronze 6,8 GB, silver 2,3 GB).
- **Dữ liệu B3:**
  - 102.168 mẫu: train 65.160 (19 ngày, 01–19/10), validation 16.776 (5 ngày), test 20.232 (6 ngày, 25–30/10);
  - mỗi tập purge 504 dòng;
  - không feature nào bỏ; tỷ lệ thiếu lớn nhất 0,015 % (soil_ec);
  - hash dataset `20fbd808e265…`, version `20261030-e965c33359`.
- **Kết quả trên test:**

  | Mô hình | Tham số chọn | RMSE | MAE | R² | RMSE so với persistence |
  | --- | --- | --- | --- | --- | --- |
  | persistence | — | 2,128 | 0,406 | 0,942 | — |
  | LinearRegression | `regParam` 0 | 1,768 | 0,409 | 0,960 | −17 % |
  | RandomForest | 100 cây, sâu 8 | 1,016 | 0,169 | 0,987 | −52 % |
  | GBT | 50 vòng, sâu 4 | 0,992 | 0,168 | 0,987 | −53 % |

  | Nhóm | Dòng | persistence RMSE / MAE | RF RMSE / MAE | GBT RMSE / MAE |
  | --- | --- | --- | --- | --- |
  | Không tưới | 19.899 | 0,303 / 0,214 | 0,543 / 0,114 | 0,499 / 0,111 |
  | Có tưới trong ±30 phút | 333 | 16,4 / 11,8 | 6,72 / 3,46 | 6,70 / 3,56 |

  - GBT có RMSE thấp hơn persistence ở cả 12 zone: 0,39–1,40 so với 1,57–2,23.
  - RF và GBT ngang nhau: trên validation RF nhỉnh hơn (1,213 so với 1,266), trên test GBT nhỉnh hơn (0,992 so với
    1,016). Ở cả hai mô hình, cây sâu (12, hoặc 6 với GBT) kém hơn cây nông trên validation.
  - Quan trọng nhất với GBT:
    - co2 và light, vì chúng theo nắng nên theo tốc độ bốc thoát hơi;
    - lag 15 phút, tỷ lệ bơm trong bin, độ ẩm hiện tại.
  - Lúc không tưới vẫn như `bf-14d`: MAE của cây bằng khoảng một nửa persistence, RMSE cao hơn.
- **Thời gian và RAM:**
  - 240 s: `features_5m` 20 s cho 43 triệu bản silver, chọn tham số 176 s, fit cuối và lưu 40 s;
  - RAM ẩn danh đỉnh 1.670 MiB;
  - model, dự báo và báo cáo của một version chiếm 2,7 MB; `features_5m` 30 ngày chiếm 4,2 MB.

## Hệ quả

- Nghiệm thu A06-05/06 trên `bf-30d`:
  - 19 ngày train, test 6 ngày độc lập theo thời gian;
  - GBT có RMSE thấp hơn persistence 53 %, MAE thấp hơn 59 %.

  Chưa có số trên dữ liệu đo thật.
- Model học trên dữ liệu giả lập. Lần tưới do luật cố định của simulator quyết định (bật dưới 30 %, tắt trên 60 %),
  nên số liệu không chuyển sang dữ liệu thật.
- RMSE tổng do khoảng 2 % dòng quanh lúc tưới quyết định. Báo cáo luôn có RMSE và MAE tách theo `pump_window` để không
  đọc nhầm số tổng.
- Không có serving: không ghi `soil_moisture_forecast`, forecast API vẫn đóng.
- Version cũ không tự xóa.
