import React, { useCallback, useEffect, useState } from "react";
import {
  CheckCircle,
  Copy,
  ExternalLink,
  Link2,
  RefreshCw,
  Send,
  Trash2,
} from "lucide-react";
import { Card } from "./ui/Card";
import Button from "./ui/Button";
import StatusBadge from "./ui/StatusBadge";
import { Field, Input } from "./ui/Field";
import {
  TELEGRAM_RULE_OPTIONS,
  TELEGRAM_SEVERITY_OPTIONS,
  toggleTelegramListValue,
} from "../utils/telegramSettings";
import {
  buildTelegramDeepLink,
  chatTypeLabel,
  createTelegramLinkCode,
  deleteMyTelegramLink,
  formatCountdownSeconds,
  formatMinutesSeconds,
  getMyTelegramLinks,
  parseGreenhouseInput,
  updateMyTelegramLink,
} from "../utils/telegramLinkService";
import { deliveryErrorLabel } from "../utils/telegramLinkHelpers";
import TelegramLinkQr from "./TelegramLinkQr";

const TelegramLinkCard = ({ onNotify }) => {
  const [links, setLinks] = useState([]);
  const [drafts, setDrafts] = useState({});
  const [greenhouseTexts, setGreenhouseTexts] = useState({});
  const [botUsername, setBotUsername] = useState("");
  const [pendingCode, setPendingCode] = useState(null); // { code, expiresAt }
  const [countdownS, setCountdownS] = useState(0);
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [savingId, setSavingId] = useState("");
  const [deletingId, setDeletingId] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState("");
  const [feedback, setFeedback] = useState(null);

  const notify = useCallback(
    (message, type = "success") => {
      if (typeof onNotify === "function") onNotify(message, type);
    },
    [onNotify]
  );

  const hydrateLinks = useCallback((items) => {
    setLinks(items);
    const nextDrafts = {};
    const nextGh = {};
    for (const item of items) {
      nextDrafts[item.id] = { ...item };
      nextGh[item.id] = (item.greenhouses || []).join(", ");
    }
    setDrafts(nextDrafts);
    setGreenhouseTexts(nextGh);
  }, []);

  const fetchOverview = useCallback(async () => {
    setLoading(true);
    try {
      const res = await getMyTelegramLinks();
      if (res.success && res.data) {
        hydrateLinks(res.data.links);
        setBotUsername(res.data.botUsername || "");
        if (!res.data.pendingCodeExpiresAt) {
          setPendingCode((prev) => (prev && formatCountdownSeconds(prev.expiresAt) > 0 ? prev : null));
        }
      } else {
        setFeedback({ type: "error", message: res.error || "Không thể tải danh sách liên kết Telegram." });
      }
    } finally {
      setLoading(false);
    }
  }, [hydrateLinks]);

  useEffect(() => {
    fetchOverview();
  }, [fetchOverview]);

  useEffect(() => {
    if (!pendingCode?.expiresAt) {
      setCountdownS(0);
      return undefined;
    }
    const tick = () => {
      const remaining = formatCountdownSeconds(pendingCode.expiresAt);
      setCountdownS(remaining);
      if (remaining <= 0) {
        setPendingCode(null);
      }
    };
    tick();
    const timer = setInterval(tick, 1000);
    return () => clearInterval(timer);
  }, [pendingCode]);

  const handleGenerateCode = async () => {
    setGenerating(true);
    setFeedback(null);
    const res = await createTelegramLinkCode();
    setGenerating(false);
    if (res.success && res.data?.code) {
      setPendingCode({
        code: res.data.code,
        expiresAt: res.data.expiresAt,
      });
      if (res.data.botUsername) setBotUsername(res.data.botUsername);
      notify("Đã tạo mã liên kết Telegram mới (hiệu lực 10 phút).", "success");
    } else {
      const msg = res.error || "Không thể tạo mã liên kết Telegram.";
      setFeedback({ type: "error", message: msg });
      notify(msg, "error");
    }
  };

  const handleCopy = async (text, label) => {
    try {
      await navigator.clipboard.writeText(text);
      notify(`Đã sao chép ${label}.`, "success");
    } catch {
      notify("Không thể sao chép tự động; vui lòng chọn và sao chép thủ công.", "error");
    }
  };

  const handleToggleDraftField = (id, field) => {
    setDrafts((prev) => ({
      ...prev,
      [id]: { ...prev[id], [field]: !prev[id]?.[field] },
    }));
    setFeedback(null);
  };

  const handleToggleDraftList = (id, field, value) => {
    setDrafts((prev) => ({
      ...prev,
      [id]: {
        ...prev[id],
        [field]: toggleTelegramListValue(prev[id]?.[field], value),
      },
    }));
    setFeedback(null);
  };

  const handleSaveLink = async (id) => {
    const draft = drafts[id];
    if (!draft) return;
    const { greenhouses, invalid } = parseGreenhouseInput(greenhouseTexts[id] || "");
    if (invalid.length > 0) {
      const msg = `Mã nhà kính không hợp lệ: ${invalid.join(", ")} (định dạng chuẩn: gh01, gh02).`;
      setFeedback({ type: "error", message: msg });
      notify(msg, "error");
      return;
    }

    setSavingId(id);
    setFeedback(null);
    const res = await updateMyTelegramLink(id, { ...draft, greenhouses });
    setSavingId("");
    if (res.success && res.data) {
      setLinks((prev) => prev.map((item) => (item.id === id ? res.data : item)));
      setDrafts((prev) => ({ ...prev, [id]: { ...res.data } }));
      setGreenhouseTexts((prev) => ({ ...prev, [id]: (res.data.greenhouses || []).join(", ") }));
      setFeedback({ type: "success", message: "Đã lưu cài đặt cảnh báo cho chat Telegram." });
      notify("Đã lưu cài đặt cảnh báo Telegram.", "success");
    } else {
      const msg = res.error || "Không thể cập nhật cài đặt Telegram.";
      setFeedback({ type: "error", message: msg });
      notify(msg, "error");
    }
  };

  const handleDeleteLink = async (id) => {
    setDeletingId(id);
    setFeedback(null);
    const res = await deleteMyTelegramLink(id);
    setDeletingId("");
    setConfirmDeleteId("");
    if (res.success) {
      setLinks((prev) => prev.filter((item) => item.id !== id));
      setDrafts((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
      setGreenhouseTexts((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
      setFeedback({ type: "success", message: "Đã hủy liên kết chat Telegram." });
      notify("Đã hủy liên kết Telegram.", "success");
    } else {
      const msg = res.error || "Không thể hủy liên kết Telegram.";
      setFeedback({ type: "error", message: msg });
      notify(msg, "error");
    }
  };

  const deepLinkUrl = pendingCode?.code ? buildTelegramDeepLink(botUsername, pendingCode.code) : "";
  const linkCommand = pendingCode?.code ? `/link ${pendingCode.code}` : "";

  return (
    <Card className="mt-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex items-start gap-3">
          <div className="rounded-full bg-brand-100 p-2.5 text-brand-700 shrink-0">
            <Send className="h-5 w-5" aria-hidden="true" />
          </div>
          <div className="min-w-0">
            <h2 className="text-lg font-semibold text-ink sm:text-xl">Liên kết Telegram của bạn</h2>
            <p className="mt-0.5 text-sm text-ink-muted">
              Kết nối tin nhắn riêng hoặc nhiều nhóm Telegram để nhận cảnh báo theo bộ lọc riêng và tra cứu trạng thái nhà kính.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <StatusBadge
            status={links.length > 0 ? "normal" : "unknown"}
            label={links.length > 0 ? `${links.length} chat đã liên kết` : "Chưa liên kết"}
          />
          <Button variant="secondary" size="sm" onClick={fetchOverview} disabled={loading || generating}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
            Làm mới
          </Button>
        </div>
      </div>

      <div className="mt-4 rounded-lg border border-border bg-surface-subtle p-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <p className="text-sm font-semibold text-ink">Thêm cuộc trò chuyện riêng hoặc nhóm mới</p>
            <p className="mt-0.5 text-xs text-ink-muted">
              Tạo mã dùng một lần (hiệu lực 10 phút), rồi quét mã QR bằng điện thoại hoặc gửi lệnh{" "}
              <code className="font-mono">/link &lt;MÃ&gt;</code> cho bot trong DM hoặc nhóm Telegram.
            </p>
          </div>
          <Button variant="primary" size="sm" onClick={handleGenerateCode} disabled={generating} className="w-full sm:w-auto shrink-0">
            <Link2 className="h-4 w-4" aria-hidden="true" />
            {generating ? "Đang tạo..." : pendingCode ? "Tạo mã mới" : "Tạo mã liên kết"}
          </Button>
        </div>

        {pendingCode?.code && (
          <div className="mt-4 flex gap-4 rounded-lg border border-brand-200 bg-surface p-3.5">
          <div className="min-w-0 flex-1 space-y-3">
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
              <div className="min-w-0">
                <p className="text-xs font-medium text-ink-muted">
                  Mã liên kết một lần (hết hạn sau {formatMinutesSeconds(countdownS)})
                </p>
                <p className="mt-1 font-mono text-xl font-bold tracking-widest text-brand-700 break-all">
                  {pendingCode.code}
                </p>
              </div>
              <div className="flex flex-wrap gap-2 shrink-0">
                <Button variant="secondary" size="sm" onClick={() => handleCopy(linkCommand, "lệnh /link")}>
                  <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                  Chép lệnh
                </Button>
                {deepLinkUrl && (
                  <a
                    href={deepLinkUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-brand-700 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-brand-800"
                  >
                    <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                    Mở bot Telegram
                  </a>
                )}
              </div>
            </div>
            <ol className="list-decimal space-y-1 pl-5 text-xs text-ink-muted">
              <li>
                Nếu liên kết <strong>tin nhắn riêng</strong>:{" "}
                {deepLinkUrl
                  ? "quét mã QR bằng điện thoại (hoặc bấm Mở bot Telegram) rồi bấm Start. Cũng có thể mở bot"
                  : "mở bot"}
                {botUsername ? ` @${botUsername}` : ""} và gửi{" "}
                <code className="rounded bg-surface-subtle px-1 py-0.5 font-mono text-ink">{linkCommand}</code>.
              </li>
              <li>
                Nếu liên kết <strong>nhóm Telegram</strong>: thêm bot vào nhóm rồi gửi{" "}
                <code className="rounded bg-surface-subtle px-1 py-0.5 font-mono text-ink">
                  {botUsername ? `/link@${botUsername} ${pendingCode.code}` : linkCommand}
                </code>.
              </li>
              <li>Sau khi bot báo thành công, bấm <strong>Làm mới</strong> để thấy chat mới trong danh sách bên dưới.</li>
            </ol>
            {!deepLinkUrl && (
              <p className="text-xs text-ink-muted">
                Chưa có mã QR và nút mở bot vì máy chủ chưa cấu hình đúng tên bot (<code className="font-mono">TELEGRAM_BOT_USERNAME</code>).
              </p>
            )}
          </div>
          {deepLinkUrl && <TelegramLinkQr url={deepLinkUrl} />}
          </div>
        )}
      </div>

      {feedback && (
        <div
          role="alert"
          className={`mt-4 rounded-lg border px-3.5 py-2.5 text-sm ${
            feedback.type === "error"
              ? "border-red-200 bg-red-50 text-red-800"
              : "border-emerald-200 bg-emerald-50 text-emerald-800"
          }`}
        >
          {feedback.message}
        </div>
      )}

      <div className="mt-5 space-y-4">
        {links.length === 0 && !loading && (
          <p className="rounded-lg border border-dashed border-border p-5 text-center text-sm text-ink-muted">
            Chưa có cuộc trò chuyện Telegram nào được liên kết với tài khoản của bạn.
          </p>
        )}

        {links.map((link) => {
          const draft = drafts[link.id] || link;
          const isSaving = savingId === link.id;
          const isDeleting = deletingId === link.id;
          const title = link.chatTitle || (link.telegramUsername ? `@${link.telegramUsername}` : `Chat ${link.chatId}`);

          return (
            <div key={link.id} className="rounded-lg border border-border p-4">
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-ink break-words">{title}</span>
                    <span className="rounded-full bg-surface-subtle px-2 py-0.5 text-xs font-medium text-ink-muted border border-border">
                      {chatTypeLabel(link.chatType)}
                    </span>
                    <StatusBadge
                      status={link.deliveryError ? "critical" : draft.alertsEnabled ? "normal" : "unknown"}
                      label={
                        link.deliveryError
                          ? deliveryErrorLabel(link.deliveryError, link.deliveryErrorMessage)
                          : draft.alertsEnabled
                            ? "Nhận cảnh báo"
                            : "Đang tắt cảnh báo"
                      }
                    />
                  </div>
                  <p className="mt-1 text-xs text-ink-subtle font-mono break-all">
                    chat_id: {link.chatId} · tg_user_id: {link.telegramUserId}
                  </p>
                  {link.deliveryError && (
                    <p
                      role="alert"
                      className="mt-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800"
                    >
                      {link.deliveryErrorMessage || deliveryErrorLabel(link.deliveryError)} Bot đã tạm ngừng gửi cảnh báo tới chat này.
                      {" "}Hãy khắc phục (ví dụ thêm lại bot vào nhóm hoặc bỏ chặn), sau đó bật lại <strong>Nhận cảnh báo chủ động</strong> và bấm lưu, hoặc hủy liên kết.
                    </p>
                  )}
                </div>
                <div className="flex flex-wrap gap-2 shrink-0">
                  {confirmDeleteId === link.id ? (
                    <>
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setConfirmDeleteId("")}
                        disabled={isDeleting}
                      >
                        Giữ lại
                      </Button>
                      <Button
                        variant="danger"
                        size="sm"
                        onClick={() => handleDeleteLink(link.id)}
                        disabled={isDeleting}
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        {isDeleting ? "Đang hủy..." : "Xác nhận hủy"}
                      </Button>
                    </>
                  ) : (
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => setConfirmDeleteId(link.id)}
                      disabled={isSaving || isDeleting}
                    >
                      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                      Hủy liên kết
                    </Button>
                  )}
                </div>
              </div>

              <div className="mt-4 space-y-4 border-t border-border pt-4">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="flex items-center justify-between gap-3 rounded-lg border border-border px-3 py-2.5 text-sm cursor-pointer">
                    <span className="font-medium text-ink">Nhận cảnh báo chủ động</span>
                    <input
                      type="checkbox"
                      checked={Boolean(draft.alertsEnabled)}
                      onChange={() => handleToggleDraftField(link.id, "alertsEnabled")}
                      disabled={isSaving || isDeleting}
                      className="h-4 w-4 rounded accent-brand-700"
                    />
                  </label>
                  <label className="flex items-center justify-between gap-3 rounded-lg border border-border px-3 py-2.5 text-sm cursor-pointer">
                    <span className="font-medium text-ink">Báo khi phục hồi (resolved)</span>
                    <input
                      type="checkbox"
                      checked={Boolean(draft.notifyResolved)}
                      onChange={() => handleToggleDraftField(link.id, "notifyResolved")}
                      disabled={isSaving || isDeleting}
                      className="h-4 w-4 rounded accent-brand-700"
                    />
                  </label>
                </div>

                <Field
                  id={`tg-gh-${link.id}`}
                  label="Lọc nhà kính (tùy chọn)"
                  hint="Để trống để nhận cảnh báo mọi nhà kính. Nhiều mã cách nhau bởi dấu phẩy, ví dụ: gh01, gh02."
                >
                  <Input
                    id={`tg-gh-${link.id}`}
                    value={greenhouseTexts[link.id] ?? ""}
                    onChange={(e) => {
                      setGreenhouseTexts((prev) => ({ ...prev, [link.id]: e.target.value }));
                      setFeedback(null);
                    }}
                    placeholder="Ví dụ: gh01, gh02"
                    disabled={isSaving || isDeleting}
                  />
                </Field>

                <div>
                  <p className="text-xs font-semibold text-ink">Mức độ cảnh báo</p>
                  <div className="mt-1.5 grid grid-cols-1 gap-2 sm:grid-cols-2">
                    {TELEGRAM_SEVERITY_OPTIONS.map((opt) => {
                      const checked = (draft.severities || []).includes(opt.value);
                      return (
                        <label
                          key={opt.value}
                          className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-xs cursor-pointer ${
                            checked ? "border-brand-600 bg-brand-50/40 text-ink" : "border-border text-ink-muted"
                          }`}
                        >
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => handleToggleDraftList(link.id, "severities", opt.value)}
                            disabled={isSaving || isDeleting}
                            className="h-3.5 w-3.5 rounded accent-brand-700"
                          />
                          <span>{opt.label}</span>
                        </label>
                      );
                    })}
                  </div>
                </div>

                <div>
                  <p className="text-xs font-semibold text-ink">Luật cảnh báo</p>
                  <div className="mt-1.5 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                    {TELEGRAM_RULE_OPTIONS.map((opt) => {
                      const checked = (draft.rules || []).includes(opt.value);
                      return (
                        <label
                          key={opt.value}
                          className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-xs cursor-pointer ${
                            checked ? "border-brand-600 bg-brand-50/40 text-ink" : "border-border text-ink-muted"
                          }`}
                        >
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => handleToggleDraftList(link.id, "rules", opt.value)}
                            disabled={isSaving || isDeleting}
                            className="h-3.5 w-3.5 rounded accent-brand-700"
                          />
                          <span>{opt.label}</span>
                        </label>
                      );
                    })}
                  </div>
                </div>

                <div className="flex justify-end">
                  <Button
                    variant="primary"
                    size="sm"
                    onClick={() => handleSaveLink(link.id)}
                    disabled={isSaving || isDeleting}
                  >
                    <CheckCircle className="h-3.5 w-3.5" aria-hidden="true" />
                    {isSaving ? "Đang lưu..." : "Lưu cài đặt chat này"}
                  </Button>
                </div>
              </div>
            </div>
          );
        })}
      </div>
    </Card>
  );
};

export default TelegramLinkCard;
