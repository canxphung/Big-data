# A05 — Kế hoạch làm lại giao diện web (thương hiệu, logo, hệ thống thiết kế)

Người làm: agent được giao. Người duyệt và chốt quyết định: chủ repo (A00).
Base: `master` tại `99d2ccf`. Kế thừa toàn bộ quy tắc của [A05-ui-plan.md](A05-ui-plan.md); file này thay phần
"không thiết kế lại" của kế hoạch đó.

## Vì sao làm lại

Ảnh chụp `artifacts/ui/20261208-a05-07/after/` cho thấy:

- Thương hiệu lệch nhau: logo là giọt nước hồng có sóng wifi (`assets/picture/water.png`), favicon là một giọt nước
  xanh lấy từ SVG Repo (`assets/water-drop.svg`, chưa rõ giấy phép), còn giao diện dùng màu xanh dương. Chữ
  "SmartWater" lặp ba lần trên cùng một màn: sidebar, header và footer.
- Khung trang nặng nề: sidebar tối, header xám đậm, footer tối, hai nút "Đăng xuất" đỏ chói (sidebar và header),
  footer có link Facebook/Twitter/LinkedIn không dẫn đi đâu.
- Quá nhiều màu: xanh dương cho nút, chàm cho nút chọn khoảng thời gian, sky cho nút bơm, hồng cho logo, xanh ngọc
  cho viền thẻ, đỏ cho đăng xuất.
- Thẻ cảm biến cao, nhiều khoảng trống, số đo nhỏ so với khung, viền màu đậm ở mọi thẻ.
- Trang đăng nhập bắt chọn "Khách hàng/Quản trị viên" trước khi nhập, nhưng cả hai gọi cùng endpoint
  `/user-auth/auth/login`. Bước này thừa.
- Mỗi trang tự dựng `Sidebar` + `Header` + `Footer` (14 trang), nên sửa khung phải sửa 14 nơi.
- `components/Graph.jsx` (trang Báo cáo) vẽ 3 trục Y trên một biểu đồ. Người xem dễ đọc nhầm thang đo.
- Bảng màu so sánh zone hiện tại không phân biệt được với người mù màu: cặp `#4f46e5`/`#7c3aed` chỉ còn ΔE 1,3
  (protan).
- Home, `/devices` và chi tiết zone trên `/bigdata` hiển thị gần như cùng một nội dung.

## Quyết định cần chủ repo chốt trước khi code

Agent không tự chọn. Ghi lựa chọn vào cuối file này (mục "Đã chốt") rồi mới bắt đầu giai đoạn 1.

| # | Câu hỏi | Đề xuất | Phương án khác |
| --- | --- | --- | --- |
| D1 | Hướng thị giác | **A. "Lá và nước"**: nền sáng, màu chính teal `#0f766e`, phụ sky `#0369a1`, trung tính slate | B. Giữ họ xanh dương hiện tại, chỉ làm gọn. C. Bảng điều khiển nền tối cho màn giám sát |
| D2 | Tên sản phẩm | Giữ **SmartWater** | Đổi tên (chủ repo đặt) |
| D3 | Logo | Chọn 1 trong 3 phác thảo SVG ở giai đoạn 0 | Chủ repo cung cấp logo |
| D4 | Font | **Be Vietnam Pro** tự host (gói `@fontsource/be-vietnam-pro`, 400/500/600/700), số dùng `tabular-nums` | Font hệ thống (không thêm gói) |
| D5 | Đăng nhập | Một trang `/login` có email/mật khẩu; `/login-as` và `/login/:userType` chuyển hướng về đó | Giữ hai lối vào, chỉ đổi giao diện |
| D6 | Cấu trúc trang | `/` = Tổng quan toàn hệ thống; `/zones/:gh/:zone` = chi tiết zone (thay phần trùng của Home, `/devices`, chi tiết trong `/bigdata`); route cũ chuyển hướng | Giữ nguyên route, chỉ đổi giao diện |
| D7 | Chế độ tối | Chưa làm; token đặt tên theo vai trò để thêm sau | Làm luôn |
| D8 | Tài khoản test | Chủ repo tạo sẵn ba tài khoản `user`, `manager`, `admin` và đưa qua biến môi trường phiên làm việc. Xử lý 6 tài khoản `user` tạo ngày 08/12 | Chỉ kiểm bằng `user` |

## Quy tắc (bổ sung cho A05-ui-plan.md)

1. Vẫn chỉ sửa `apps/web/` và các dòng A05 của task board. Không đổi API, contract, backend. Route mới (D6) chỉ là
   route phía web, dùng lại API hiện có.
2. Dependency mới duy nhất được phép là gói font ở D4, và chỉ khi D4 chốt dùng nó. Không thêm thư viện UI (MUI,
   Chakra, Radix, shadcn...), không thêm thư viện icon hay biểu đồ khác ngoài `lucide-react`, `recharts`.
3. Logo là SVG tự vẽ, có mã nguồn trong repo. Không dùng icon/ảnh tải từ web, không mô phỏng logo thương hiệu khác.
   Không tải font hay ảnh từ CDN lúc chạy.
4. Không dữ liệu giả, kể cả trên trang demo/styleguide trong bản build production. Styleguide chỉ có khi
   `import.meta.env.DEV`; dữ liệu mẫu ở đó phải ghi rõ là mẫu và không được import vào trang thật.
5. Màu trạng thái chỉ dùng cho trạng thái, luôn đi kèm icon và chữ. Màu series biểu đồ không dùng màu trạng thái.
6. Mỗi biểu đồ một trục Y. Hai đại lượng khác đơn vị thì tách thành các biểu đồ nhỏ xếp chồng, cùng trục thời gian.
7. Không tự tạo tài khoản nào trên stack thật. Dùng tài khoản ở D8.
8. Mỗi giai đoạn dừng ở cổng duyệt (G) nếu có ghi; chưa được duyệt thì không làm tiếp giai đoạn sau.
9. Commit nhỏ theo giai đoạn; đổi tên/di chuyển file tách commit riêng.

## Hệ thống thiết kế (theo D1 = A; nếu chọn B/C, giữ cấu trúc, thay giá trị)

Đã kiểm bằng script tính tương phản WCAG và khoảng cách màu OKLab ở thị lực thường cùng ba dạng mù màu
(Machado 2009).

**Màu giao diện**

| Token | Giá trị | Kiểm tra |
| --- | --- | --- |
| `brand-700` (nút chính, mục đang chọn) | `#0f766e` | chữ trắng 5,47:1 |
| `brand-800` (hover) | `#115e59` | chữ trắng 7,58:1 |
| `accent-700` (link, điểm nhấn nước) | `#0369a1` | trên trắng 5,93:1 |
| `ink` / `ink-muted` / `ink-subtle` | `#0f172a` / `#475569` / `#64748b` | trên `#f8fafc`: 17,06 / 7,24 / 4,55 |
| `canvas` / `surface` / `surface-muted` | `#f8fafc` / `#ffffff` / `#f1f5f9` | |
| `border` (trang trí) / `border-control` (ô nhập) | `#e2e8f0` / `#64748b` | ô nhập cần ≥ 3:1; `#94a3b8` chỉ 2,56 nên không dùng |
| `danger-700` (nút xóa) | `#b91c1c` | chữ trắng 6,47:1 |

**Màu trạng thái** (chữ trên nền nhạt; luôn kèm icon + nhãn)

| Trạng thái | Chữ | Nền | Tương phản |
| --- | --- | --- | --- |
| ok "Bình thường" | `#15803d` | `#f0fdf4` | 4,79:1 |
| warning "Cảnh báo" | `#c2410c` | `#fff7ed` | 4,88:1 |
| critical "Nguy hiểm" | `#991b1b` | `#fef2f2` | 7,60:1 |
| stale/unknown "Dữ liệu cũ"/"Chưa có" | `#475569` | `#f1f5f9` | 6,92:1 |

Ba màu ok/warning/critical cách nhau ΔE ≥ 7 ở mọi dạng mù màu; cặp ok–warning ở deutan chỉ 7,0, nên bắt buộc có
icon + chữ.

**Màu series biểu đồ** (thứ tự cố định theo zone, không xoay vòng)

`#3730a3` (chàm), `#7c3aed` (tím), `#9d174d` (hồng đậm), `#0891b2` (cyan). Mọi cặp ΔE ≥ 14 ở cả bốn chế độ thị lực;
tương phản với nền trắng ≥ 3,68:1. Từ zone thứ 5 trở đi (profile medium/load) không sinh thêm màu: vẽ xám
`#94a3b8` mảnh, hoặc cho người dùng chọn tối đa 4 zone để tô màu. Dải "vùng bình thường" theo catalog dùng
`#f0fdf4`.

**Chữ và khoảng cách**: font theo D4; cỡ 12/14/16/20/24/30; số đo dùng `tabular-nums`; bo góc 8 px (thẻ 12 px);
khoảng cách theo bội số 4 px; bóng đổ chỉ một mức nhẹ cho thẻ nổi và menu.

**Biểu đồ**: đường 2 px, điểm đánh dấu ≥ 8 px khi có, lưới nhạt, trục chữ `ink-subtle`, tooltip có đường dóng dọc,
số định dạng `vi-VN`. Chú thích luôn có khi ≥ 2 series.

## Giai đoạn 0 — Phác thảo và cổng duyệt G1

1. Làm nốt phần dở của A05-07: bằng chứng login/refresh/logout trong `report.json`, chạy lại audit trang Home.
2. Vẽ 3 phác thảo logo SVG (mark vuông 24/32/48 px và bản ngang có chữ), ví dụ:
   - giọt nước có gân lá ở khoảng trống bên trong;
   - mái vòm nhà kính có giọt nước bên dưới;
   - giọt nước có ba vạch dữ liệu ngang (thay cho sóng wifi hiện tại).
   Mỗi phác thảo có bản màu, bản một màu `currentColor`, và thử trên nền sáng/tối.
3. Tạo trang `/styleguide` (chỉ DEV): bảng token, chữ, nút, ô nhập, badge trạng thái, thẻ cảm biến, bảng, biểu
   đồ mẫu, 3 logo.
4. Chụp `/styleguide` ở 1280 px và 375 px gửi chủ repo. **G1:** chủ repo chốt D1–D8 và logo.

## Giai đoạn 1 — Nền tảng

1. Token trong `src/index.css` (`@theme`) theo bảng trên; thay token cũ (`brand-*`, `status-*`, `chartTheme.js`)
   cho khớp; xóa màu viết cứng còn sót.
2. Font theo D4; đặt `font-variant-numeric: tabular-nums` cho ô số.
3. Logo đã chốt: `src/assets/brand/logo-mark.svg`, `logo-horizontal.svg`, `favicon.svg`; cập nhật `index.html`.
   Xóa `assets/picture/water.png`, `assets/water-drop.svg` và ảnh không còn dùng (`IOT.jpg`, `hcmut.png`, `react.svg`,
   `water.jpg`, `water1.jpg`), sau khi `grep` xác nhận.
4. Bộ component trong `src/components/ui/`: `Button` (primary/secondary/ghost/danger), `IconButton` (bắt buộc
   `aria-label`), `Card`, `StatCard`, `StatusBadge` (icon + chữ theo trạng thái), `Field` + `Input`/`Select`/
   `Textarea` (nhãn, lỗi), `SegmentedControl` (1h/6h/24h/7 ngày), `Tabs`, `DataTable` (cuộn ngang riêng trên mobile),
   `EmptyState`/`ErrorState`/`StaleBanner`, `Skeleton`, `Menu`. Giữ `Modal`, `NotificationToast` hiện có, đổi giao
   diện theo token.

## Giai đoạn 2 — Khung ứng dụng và cổng duyệt G2

1. `AppShell` thành layout route: sidebar sáng (thu gọn được ở desktop, drawer ở mobile), topbar có tên trang, chuông
   cảnh báo (dữ liệu thật như Home hiện nay, dùng cho mọi trang), menu người dùng (tên, vai trò, Hồ sơ, Đăng xuất).
   Bỏ `Sidebar`/`Header`/`Footer` khỏi từng trang. Bỏ footer có link mạng xã hội.
2. Nhóm menu: Giám sát (Tổng quan, Zone, Cảnh báo), Vận hành (Lịch tưới, Cấu hình), Phân tích (Báo cáo, AI khi dịch
   vụ AI bật), Hệ thống (Người dùng – chỉ admin, Hồ sơ). Icon không trùng nhau giữa các mục.
3. Làm thử trọn trang Tổng quan trên khung mới (theo D6 hoặc Home hiện tại nếu D6 không chốt).
4. **G2:** chụp Tổng quan ở 375/768/1280/1440 px gửi chủ repo duyệt trước khi làm các trang còn lại.

## Giai đoạn 3 — Các trang

Thứ tự: đăng nhập/đăng ký/404/không có quyền → giám sát (Tổng quan, Zone, Cảnh báo) → vận hành (Lịch tưới, Cấu
hình) → Báo cáo → AI → Hồ sơ/Người dùng.

- Thẻ cảm biến gọn: tên, số lớn + đơn vị, `StatusBadge`, tuổi dữ liệu. Không viền màu cả thẻ; trạng thái thể hiện ở
  badge. Thẻ "Nhà kính" (bồn nước) giữ nhãn scope.
- Khối bơm: giữ nguyên luồng lệnh (quy tắc 5 của A05-ui-plan.md); nút chính dùng `brand`, trạng thái lệnh dùng
  `StatusBadge`.
- Báo cáo: thay `Graph.jsx` 3 trục bằng 3 biểu đồ nhỏ cùng trục thời gian.
- So sánh zone: màu series theo bảng trên; từ zone thứ 5 trở đi áp dụng quy tắc xám.
- Đăng nhập theo D5. Trang đăng nhập/đăng ký dùng logo mới, không blob gradient, có thông báo lỗi rõ.

## Giai đoạn 4 — Kiểm tra và bàn giao

- `npm run lint` 0 lỗi/0 cảnh báo; `npm run build` PASS; JS tải ban đầu ≤ 420 kB (hiện 394 kB), font ≤ 120 kB tổng.
- `make test-contracts`, `make test-unit` PASS.
- Browser: chụp trước/sau mọi trang ở 375/768/1280/1440 px vào `artifacts/ui/<run-id>/`; không cuộn ngang; Tab đi
  hết các control, có viền focus; modal giữ focus khi gõ nhiều ô liên tiếp (lỗi vừa sửa ở `952d290`).
- Theo vai trò (D8): `user` không thấy nút bơm và bị chặn `/admin`; `manager` thấy nút bơm; `admin` vào được
  `/admin`. Bấm bơm thật chỉ khi chủ repo cho phép trong phiên đó.
- Dữ liệu: đổi zone, dữ liệu cũ (stale), mất kết nối, lỗi API, rỗng; không có số giả, `null` không thành `0`.
- Báo cáo theo mục "Báo cáo khi xong" của A05-ui-plan.md; thêm ảnh so sánh trước/sau cho từng trang.

## Ngoài phạm vi

API/contract/backend; logic polling, ngưỡng, trạng thái; luồng lệnh bơm; dịch vụ AI; chế độ tối (trừ khi D7 chốt).

## Đã chốt

(Chủ repo điền: D1 = …, D2 = …, D3 = …, D4 = …, D5 = …, D6 = …, D7 = …, D8 = …)
