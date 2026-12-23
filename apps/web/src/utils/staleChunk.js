// Sau một lần deploy, tab đang mở vẫn chạy bản cũ và xin các chunk theo tên hash cũ mà server đã xóa.
// Tải lại trang một lần là đủ để lấy index.html mới; khóa theo thời gian để không lặp vô hạn khi
// lỗi đến từ nguyên nhân khác (mất mạng, server hỏng).

export const RELOAD_KEY = 'app:stale-chunk-reload-at';
export const RELOAD_GUARD_MS = 10_000;

// Thông điệp khi import() động thất bại: Chrome/Edge, Firefox, Safari, và helper preload của Vite.
const CHUNK_ERROR_PATTERNS = [
  /Failed to fetch dynamically imported module/i,
  /error loading dynamically imported module/i,
  /Importing a module script failed/i,
  /Unable to preload CSS/i,
];

export function isChunkLoadError(error) {
  const message = typeof error === 'string' ? error : error?.message;
  return typeof message === 'string' && CHUNK_ERROR_PATTERNS.some((pattern) => pattern.test(message));
}

function readStamp(storage) {
  try {
    return Number(storage?.getItem(RELOAD_KEY)) || 0;
  } catch {
    return 0;
  }
}

function writeStamp(storage, value) {
  try {
    storage?.setItem(RELOAD_KEY, String(value));
    return true;
  } catch {
    return false;
  }
}

// Trả true nếu đã gọi reload. Không ghi được storage thì không reload, vì khi đó không chặn được vòng lặp.
export function reloadOnce({ storage, now = Date.now(), reload }) {
  if (now - readStamp(storage) < RELOAD_GUARD_MS) return false;
  if (!writeStamp(storage, now)) return false;
  reload();
  return true;
}

export function installStaleChunkReload(win = window) {
  win.addEventListener('vite:preloadError', () => {
    // Không preventDefault: lỗi vẫn lên errorElement của route, lỡ reload bị chặn thì người dùng còn có nút tải lại.
    let storage = null;
    try {
      storage = win.sessionStorage;
    } catch {
      // Trình duyệt chặn storage: bỏ tự reload, để trang lỗi hiện nút tải lại.
    }
    reloadOnce({ storage, reload: () => win.location.reload() });
  });
}
