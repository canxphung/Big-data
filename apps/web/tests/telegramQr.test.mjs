import assert from "node:assert/strict";
import { test } from "node:test";

import { buildTelegramQrDataUrl } from "../src/utils/telegramQr.js";

test("deep link Telegram thành ảnh SVG mã QR", async () => {
  const src = await buildTelegramQrDataUrl("https://t.me/SmartWaterBot?start=AB23CD45");
  assert.match(src, /^data:image\/svg\+xml;charset=utf-8,/);
  const svg = decodeURIComponent(src.slice(src.indexOf(",") + 1));
  assert.match(svg, /^<svg[^>]*viewBox="0 0 \d+ \d+"/);
  assert.match(svg, /fill="#ffffff"/);
  assert.match(svg, /stroke="#000000"/);
});

test("không tạo QR cho link rỗng hoặc không phải deep link Telegram", async () => {
  for (const url of ["", null, undefined, "https://example.com/?start=AB23", "https://t.me/SmartWaterBot",
    "javascript:alert(1)", "https://t.me/SmartWaterBot?start=AB 23"]) {
    assert.equal(await buildTelegramQrDataUrl(url), "");
  }
});
