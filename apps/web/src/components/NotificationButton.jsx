// src/components/NotificationButton.jsx
import { useState, useRef, useEffect } from "react";
import { Link } from "react-router-dom";
import Tabs from "./ui/Tabs";
import { Bell, BellDot, RefreshCw, X } from "lucide-react";

// Chỉ lưu ID đã đọc của từng tài khoản trên thiết bị. Không đóng sự cố trên máy chủ.
const NotificationButton = ({ items, userId, title, emptyText, unavailable, loading, refresh }) => {
  const storageKey = "smartwater.read." + userId;
  const [filter, setFilter] = useState("all");
  const [readIds, setReadIds] = useState(() => {
    try { return new Set(JSON.parse(localStorage.getItem(storageKey) || "[]")); }
    catch { return new Set(); }
  });
  const mark = (ids) => {
    const next = new Set([...readIds, ...ids]);
    setReadIds(next);
    if (userId) {
      try { localStorage.setItem(storageKey, JSON.stringify([...next].slice(-2000))); }
      catch { /* Phiên riêng tư vẫn dùng được trạng thái trong bộ nhớ. */ }
    }
  };
  const [isOpen, setIsOpen] = useState(false);
  const popupRef = useRef(null);
  const buttonRef = useRef(null);

  useEffect(() => {
    const handleClickOutside = (event) => {
      if (
        popupRef.current && !popupRef.current.contains(event.target) &&
        buttonRef.current && !buttonRef.current.contains(event.target)
      ) {
        setIsOpen(false);
      }
    };
    const handleKeyDown = (event) => {
      if (event.key === "Escape" && isOpen) {
        setIsOpen(false);
        buttonRef.current?.focus();
      }
    };

    document.addEventListener("mousedown", handleClickOutside);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [isOpen]);

  const notifications = items.map((item) => ({ ...item, read: readIds.has(item.id) }));
  const unreadCount = notifications.filter((n) => !n.read).length;
  const hasUnread = unreadCount > 0;

  const visible = notifications.filter(n => filter === "unread" ? !n.read : filter === "critical" ? n.severity === "critical" : true);

  return (
    <div className="relative">
      {isOpen && (
        <div
          ref={popupRef}
          role="region"
          aria-label="Danh sách thông báo"
          className="fixed inset-x-4 top-16 z-40 overflow-hidden rounded-lg border border-border bg-surface text-ink shadow-xl sm:absolute sm:inset-x-auto sm:right-0 sm:top-full sm:mt-2 sm:w-96"
        >
          <div className="flex items-center justify-between border-b border-border bg-surface-subtle p-3">
            <h3 className="flex-1 font-semibold text-ink">{title}</h3>
            <button type="button" onClick={refresh} aria-label="Làm mới thông báo" className="p-2"><RefreshCw size={16} /></button>
            <button
              type="button"
              onClick={() => {
                setIsOpen(false);
                buttonRef.current?.focus();
              }}
              aria-label="Đóng thông báo"
              className="rounded p-1 text-ink-subtle hover:bg-surface-muted hover:text-ink"
            >
              <X size={18} aria-hidden="true" />
            </button>
          </div>
          <Tabs value={filter} onChange={setFilter} ariaLabel="Lọc thông báo" tabs={[
            { value: "all", label: "Đang mở" },
            { value: "unread", label: "Chưa đọc (" + unreadCount + ")" },
            { value: "critical", label: "Nguy hiểm" },
          ]} />
          {unavailable && <p className="p-3 text-xs text-status-warning-text">Chưa cập nhật đủ cảnh báo của các nhà kính.</p>}
          <div className="max-h-[min(55vh,26rem)] overflow-y-auto">
            {visible.map(n => (
              <div key={n.id} className={"border-b border-border p-3 " + (n.read ? "bg-surface" : "bg-brand-50")}>
                <Link to={n.to} onClick={() => { mark([n.id]); setIsOpen(false); }} className="block hover:underline">
                  <h4 className={"text-sm font-semibold " + (n.severity === "critical" ? "text-status-critical-text" : "text-ink")}>{n.title}</h4>
                  <p className="mt-1 text-sm text-ink-muted">{n.message}</p>
                </Link>
                <div className="mt-2 flex flex-wrap justify-between gap-2 text-xs">
                  <span className="text-ink-subtle">{n.time}</span>
                  {n.read ? <span>Đã đọc</span> : <button type="button" className="font-semibold text-brand-700" onClick={() => mark([n.id])}>Đánh dấu đã đọc</button>}
                </div>
              </div>
            ))}
            {!visible.length && !unavailable && <p className="p-4 text-center text-sm text-ink-muted">
              {loading ? "Đang tải…" : filter === "all" ? emptyText : "Không có thông báo phù hợp"}
            </p>}
          </div>
          <div className="flex items-center justify-between border-t border-border p-2">
            <button
              type="button"
              onClick={() => mark(items.map(item => item.id))}
              className="rounded px-2 py-1 text-xs text-brand-700 hover:text-brand-700 disabled:opacity-50"
              disabled={!hasUnread}
            >
              Đọc tất cả
            </button>
            <Link to="/alerts" onClick={() => setIsOpen(false)} className="p-2 text-xs font-semibold text-accent-700">
              Xem lịch sử
            </Link>
          </div>
        </div>
      )}

      <button
        ref={buttonRef}
        type="button"
        onClick={() => setIsOpen((prev) => !prev)}
        className={`relative flex h-9 w-9 items-center justify-center rounded-lg border border-border-control text-ink transition-colors ${
          isOpen ? "bg-surface-muted" : "bg-surface hover:bg-surface-muted"
        }`}
        aria-label={`Thông báo (${unreadCount} chưa đọc)`}
        aria-expanded={isOpen}
      >
        {hasUnread ? (
          <BellDot className="h-5 w-5 text-status-warning" aria-hidden="true" />
        ) : (
          <Bell className="h-5 w-5 text-ink-muted" aria-hidden="true" />
        )}
        {hasUnread && (
          <span className="absolute -right-1 -top-1 rounded-full bg-status-critical px-1.5 py-0.5 text-[10px] font-bold leading-none text-white tabular-nums">
            {unreadCount}
          </span>
        )}
      </button>
    </div>
  );
};

export default NotificationButton;
