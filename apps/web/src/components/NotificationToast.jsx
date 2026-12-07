// src/components/NotificationToast.jsx
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle, XCircle, Info, X } from 'lucide-react';

const NotificationToast = ({ message, type = 'info', onClose, duration = 3000 }) => {
  const [isVisible, setIsVisible] = useState(true);
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  const handleClose = useCallback(() => {
    setIsVisible(false);
    if (onCloseRef.current) {
      setTimeout(onCloseRef.current, 300); // Wait for fade out animation
    }
  }, []);

  useEffect(() => {
    if (duration > 0) {
      const timer = setTimeout(() => {
        handleClose();
      }, duration);

      return () => clearTimeout(timer);
    }
  }, [duration, handleClose]);

  if (!isVisible) return null;

  const styles = {
    success: {
      bgColor: 'bg-status-ok-bg text-status-ok-text border-status-ok-border',
      icon: CheckCircle,
    },
    error: {
      bgColor: 'bg-status-critical-bg text-status-critical-text border-status-critical-border',
      icon: XCircle,
    },
    info: {
      bgColor: 'bg-surface text-ink border-border',
      icon: Info,
    }
  };

  const currentStyle = styles[type] || styles.info;
  const Icon = currentStyle.icon;

  return (
    <div
      role="status"
      className={`fixed bottom-4 right-4 z-50 flex items-center rounded-xl border p-4 shadow-md transition-all duration-200 ${currentStyle.bgColor} ${
        isVisible ? 'opacity-100 translate-y-0' : 'opacity-0 translate-y-2'
      }`}
      style={{ minWidth: '250px', maxWidth: '400px' }}
    >
      <Icon className="mr-3 h-5 w-5 shrink-0" aria-hidden="true" />
      <span className="flex-1 text-sm font-medium">{message}</span>
      <button
        type="button"
        onClick={handleClose}
        className="ml-3 rounded-lg p-1 opacity-75 transition-opacity hover:opacity-100"
        aria-label="Đóng thông báo"
      >
        <X className="h-4 w-4" aria-hidden="true" />
      </button>
    </div>
  );
};

export default NotificationToast;
