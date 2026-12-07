// src/components/NotificationButton.jsx
import { useState, useRef, useEffect } from "react";
import { Bell, BellDot, X } from "lucide-react";

const INITIAL_NOTIFICATIONS = [
  {
    id: 1,
    title: "Hệ thống cập nhật",
    message: "Phiên bản mới đã sẵn sàng",
    time: "10 phút trước",
    read: false,
  },
  {
    id: 2,
    title: "Cảnh báo độ ẩm",
    message: "Kiểm tra các zone đang có cảnh báo trong bảng bên dưới",
    time: "1 giờ trước",
    read: true,
  },
];

const NotificationButton = () => {
  const [notifications, setNotifications] = useState(INITIAL_NOTIFICATIONS);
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

  const unreadCount = notifications.filter((n) => !n.read).length;
  const hasUnread = unreadCount > 0;

  const markAllAsRead = () => {
    setNotifications((prev) => prev.map((n) => ({ ...n, read: true })));
  };

  return (
    <div className="fixed bottom-5 right-5 z-30">
      {isOpen && (
        <div
          ref={popupRef}
          role="region"
          aria-label="Danh sách thông báo"
          className="absolute bottom-14 right-0 w-72 sm:w-80 overflow-hidden rounded-lg border border-border bg-surface shadow-xl animate-fadeIn"
        >
          <div className="flex items-center justify-between border-b border-border bg-surface-subtle p-3">
            <h3 className="font-semibold text-ink">Thông báo</h3>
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
                Không có thông báo mới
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
        className={`relative flex h-12 w-12 items-center justify-center rounded-full border border-border shadow-lg transition-all duration-200 ${
          isOpen ? "bg-surface-muted" : "bg-surface hover:bg-surface-subtle"
        }`}
        aria-label={`Thông báo (${unreadCount} chưa đọc)`}
        aria-expanded={isOpen}
      >
        {hasUnread ? (
          <BellDot className="h-6 w-6 text-status-warning" aria-hidden="true" />
        ) : (
          <Bell className="h-6 w-6 text-ink" aria-hidden="true" />
        )}
        {hasUnread && (
          <span className="absolute -right-1 -top-1 rounded-full bg-status-critical px-1.5 py-0.5 text-xs font-semibold text-white">
            {unreadCount}
          </span>
        )}
      </button>
    </div>
  );
};

export default NotificationButton;
