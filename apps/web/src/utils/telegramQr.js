// Mã QR cho deep link Telegram (https://t.me/<bot>?start=<MÃ>). Quét bằng camera điện thoại sẽ mở bot,
// bấm Start là bot nhận `/start <MÃ>` và liên kết chat riêng, không cần gõ lệnh /link.
// Thư viện qrcode chỉ được tải khi cần (import động) để không làm nặng trang hồ sơ.

const TELEGRAM_LINK_RE = /^https:\/\/t\.me\/[A-Za-z0-9_]{3,64}\?start=[A-Za-z0-9_-]{1,64}$/;

export async function buildTelegramQrDataUrl(url) {
  if (typeof url !== "string" || !TELEGRAM_LINK_RE.test(url)) return "";
  const { default: QRCode } = await import("qrcode");
  const svg = await QRCode.toString(url, {
    type: "svg",
    errorCorrectionLevel: "M",
    margin: 2,
    color: { dark: "#000000", light: "#ffffff" },
  });
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}
