// src/hooks/usePolling.js
// Gọi `fetcher(signal)` ngay và lặp lại mỗi `intervalMs`. Không chồng request (lượt sau chờ lượt trước
// xong), giữ dữ liệu cũ khi một lượt lỗi. Unmount hoặc deps đổi thì hủy request đang chạy (AbortSignal)
// và bỏ mọi kết quả về sau.
import { useCallback, useEffect, useRef, useState } from 'react';

export function usePolling(fetcher, intervalMs, deps = []) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [lastUpdated, setLastUpdated] = useState(null);
  const runRef = useRef(null);

  useEffect(() => {
    let cancelled = false;
    let running = false;
    let timer = null;
    const controller = new AbortController();
    setLoading(true);
    setData(null);
    setError(null);

    const run = async () => {
      clearTimeout(timer);
      if (running) return;
      running = true;
      try {
        const result = await fetcher(controller.signal);
        if (cancelled) return;
        setData(result);
        setError(null);
        setLastUpdated(new Date());
      } catch (err) {
        if (!cancelled) {
          if (err.staleData) setData(err.staleData);
          setError(err);
        }
      } finally {
        running = false;
        if (!cancelled) {
          setLoading(false);
          if (intervalMs) timer = setTimeout(run, intervalMs);
        }
      }
    };
    runRef.current = run;
    run();
    return () => {
      cancelled = true;
      clearTimeout(timer);
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intervalMs, ...deps]);

  const refresh = useCallback(() => runRef.current?.(), []);
  return { data, error, loading, lastUpdated, refresh };
}
