import { useEffect, useRef, useState } from 'react';
import { Maximize, Minimize } from 'lucide-react';
import Button from './ui/Button';

export default function PresentationButton() {
  const button = useRef(null);
  const [active, setActive] = useState(false);

  useEffect(() => {
    const root = button.current.closest('[data-dashboard]');
    const change = () => setActive(document.fullscreenElement === root);
    const escape = (event) => {
      if (event.key === 'Escape' && !document.fullscreenElement) setActive(false);
    };
    document.addEventListener('fullscreenchange', change);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('fullscreenchange', change);
      document.removeEventListener('keydown', escape);
    };
  }, []);

  useEffect(() => {
    if (!active) return;
    const root = button.current.closest('[data-dashboard]');
    root.classList.add('presenting');
    root.scrollTop = 0;
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.body.style.overflow = prev;
      root.classList.remove('presenting');
    };
  }, [active]);

  async function toggle() {
    if (active) {
      if (document.fullscreenElement) await document.exitFullscreen();
      setActive(false);
      return;
    }
    const root = button.current.closest('[data-dashboard]');
    try {
      await root.requestFullscreen();
    } catch {
      // Trình duyệt nhúng hoặc thiết bị không hỗ trợ Fullscreen API.
      setActive(true);
    }
  }

  return (
    <div ref={button}>
      <Button variant="secondary" onClick={toggle} aria-pressed={active}>
        {active ? <Minimize size={16} /> : <Maximize size={16} />}
        {active ? 'Thoát trình chiếu' : 'Toàn màn hình'}
      </Button>
    </div>
  );
}
