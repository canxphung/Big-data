import React, { useEffect, useState } from "react";
import { buildTelegramQrDataUrl } from "../utils/telegramQr";

// Mã QR mở bot Telegram với mã liên kết một lần. Không hiện trên màn hình nhỏ: đang dùng điện thoại thì bấm
// nút "Mở bot Telegram" thay vì tự quét màn hình của chính mình.
const TelegramLinkQr = ({ url }) => {
  const [qr, setQr] = useState({ url: "", src: "" });

  useEffect(() => {
    let cancelled = false;
    buildTelegramQrDataUrl(url)
      .then((src) => {
        if (!cancelled) setQr({ url, src });
      })
      .catch(() => {
        if (!cancelled) setQr({ url, src: "" });
      });
    return () => {
      cancelled = true;
    };
  }, [url]);

  const ready = qr.url === url && qr.src;

  return (
    <div className="hidden shrink-0 flex-col items-center gap-1.5 sm:flex">
      <div className="flex h-40 w-40 items-center justify-center rounded-lg border border-border bg-white p-1.5">
        {ready ? (
          <img src={qr.src} alt="Mã QR mở bot Telegram để liên kết" className="h-full w-full" />
        ) : (
          <div className="h-full w-full animate-pulse rounded bg-surface-subtle" aria-hidden="true" />
        )}
      </div>
      <p className="max-w-[10rem] text-center text-[11px] leading-snug text-ink-muted">
        Quét bằng camera điện thoại, rồi bấm <strong>Start</strong> trong Telegram.
      </p>
    </div>
  );
};

export default TelegramLinkQr;
