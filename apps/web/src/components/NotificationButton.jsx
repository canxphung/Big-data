// src/components/NotificationButton.jsx
import { useState, useRef, useEffect } from "react";
import { Bell, BellDot, X } from "lucide-react";

// items: [{ id, title, message, time }] do trang gọi truyền vào từ dữ liệu thật (cảnh báo đang mở).
// Trạng thái đã đọc chỉ giữ trong phiên; id mới xuất hiện sau đó được tính là chưa đọc.
const NotificationButton = ({ items = [], title = "Thông báo", emptyText = "Không có thông báo mới" }) => {
  const [readIds, setReadIds] = useState(() => new Set());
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

  const markAllAsRead = () => {
    setReadIds(new Set(items.map((item) => item.id)));
  };

  return (
    <div className="relative">
      {isOpen && (
        <div
          ref={popupRef}
          role="region"
          aria-label="Danh sách thông báo"
          className="fixed inset-x-4 top-16 z-40 overflow-hidden rounded-lg border border-border bg-surface text-ink shadow-xl sm:absolute sm:inset-x-auto sm:right-0 sm:top-full sm:mt-2 sm:w-80"
        >
          <div className="flex items-center justify-between border-b border-border bg-surface-subtle p-3">
            <h3 className="font-semibold text-ink">{title}</h3>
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
          <div className="max-h-72 overflow-y-auto">
            {notifications.length > 0 ? (
              notifications.map((notification) => (
                <div
                  key={notification.id}
                  className={`border-b border-border p-3 transition-colors ${!notification.read ? "bg-status-warning-bg" : "bg-surface"}`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <h4 className="text-sm font-medium text-ink">{notification.title}</h4>
                    <span className="whitespace-nowrap text-xs text-ink-subtle">{notification.time}</span>
                  </div>
                  <p className="mt-1 text-sm text-ink-muted">{notification.message}</p>
                </div>
              ))
            ) : (
              <div className="p-4 text-center text-sm text-ink-subtle">
                {emptyText}
              </div>
            )}
          </div>
          <div className="flex items-center justify-between border-t border-border p-2">
            <button
              type="button"
              onClick={markAllAsRead}
              className="rounded px-2 py-1 text-sm text-brand-600 hover:text-brand-700 disabled:opacity-50"
              disabled={!hasUnread}
            >
              Đánh dấu đã đọc
            </button>
            <button
              type="button"
              onClick={() => setIsOpen(false)}
              className="rounded px-2 py-1 text-sm text-ink-muted hover:text-ink"
            >
              Đóng
            </button>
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
