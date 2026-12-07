// src/pages/Zones/PumpControl.jsx
// Trạng thái bơm do thiết bị xác nhận, actor đang giữ quyền (ADR-0003) và lệnh thủ công. Lệnh trả 202
// (đã vào hàng đợi); trạng thái thật theo dõi qua /commands/{id} tới khi có kết quả từ thiết bị.
import React, { useCallback, useEffect, useState } from 'react';
import { Power, PowerOff, Lock } from 'lucide-react';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getCommand, getZonePump, sendPumpCommand } from '../../utils/bigdataService';
import { timeFormatter } from './zoneFormat';

const DURATIONS = [1, 5, 10, 30]; // phút
const ACTOR_LABEL = { user: 'thủ công', schedule: 'lịch tưới', auto: 'tưới tự động' };
const RESULT_TEXT = {
  pending: 'đang chờ thiết bị phản hồi…', applied: 'thiết bị đã thực hiện', rejected: 'thiết bị từ chối',
  expired: 'hết hạn trước khi tới thiết bị', failed: 'thất bại',
};
const COMMAND_POLL_MS = 1000;
const COMMAND_POLL_LIMIT = 90; // ~90 s: dài hơn hạn lệnh 60 s + thời gian quét no_result

const PumpControl = ({ gh, zone, canControl, timeZone }) => {
  const [minutes, setMinutes] = useState(5);
  const [sending, setSending] = useState(false);
  const [command, setCommand] = useState(null); // { id, action, status, reason }
  const [sendError, setSendError] = useState(null);
  const formatTime = timeFormatter(timeZone);

  const fetchPump = useCallback((signal) => getZonePump(gh, zone, signal), [gh, zone]);
  const { data: pump, error: pumpError, refresh } = usePolling(fetchPump, 5000, [gh, zone]);

  useEffect(() => { setCommand(null); setSendError(null); }, [gh, zone]);

  useEffect(() => {
    if (!command || command.status !== 'pending' || command.timedOut) return undefined;
    let cancelled = false;
    let tries = 0;
    const timer = setInterval(async () => {
      tries += 1;
      try {
        const status = await getCommand(command.id);
        if (cancelled) return;
        if (status.status !== 'pending' || tries >= COMMAND_POLL_LIMIT) {
          setCommand((c) => (c && c.id === status.command_id
            ? { ...c, status: status.status, reason: status.reason, timedOut: status.status === 'pending' } : c));
          refresh();
        }
      } catch (err) {
        if (!cancelled && tries >= COMMAND_POLL_LIMIT) {
          setSendError(errorMessage(err));
          setCommand((c) => (c ? { ...c, timedOut: true } : c));
        }
      }
    }, COMMAND_POLL_MS);
    return () => { cancelled = true; clearInterval(timer); };
  }, [command, refresh]);

  const send = async (action) => {
    setSending(true);
    setSendError(null);
    try {
      const result = await sendPumpCommand(gh, zone, action, minutes * 60);
      setCommand({ id: result.command_id, action, status: result.status, reason: null });
    } catch (err) {
      setSendError(errorMessage(err));
    } finally {
      setSending(false);
    }
  };

  const state = pump?.state;
  const control = pump?.control;

  return (
    <div className="rounded-xl border border-gray-200 bg-white p-4">
      <h3 className="font-semibold text-gray-700 mb-3">Bơm tưới</h3>
      <div className="flex items-center gap-3">
        <span className={`inline-flex h-10 w-10 items-center justify-center rounded-full
          ${state === 'on' ? 'bg-sky-100 text-sky-600' : 'bg-gray-100 text-gray-500'}`}>
          {state === 'on' ? <Power size={20} /> : <PowerOff size={20} />}
        </span>
        <div>
          <div className="font-semibold text-gray-800">
            {state === 'on' ? 'Đang chạy' : state === 'off' ? 'Đang tắt' : 'Chưa có xác nhận từ thiết bị'}
          </div>
          <div className="text-xs text-gray-500">
            {pump?.event_time ? `Thiết bị xác nhận lúc ${formatTime(pump.event_time)}` : pumpError ? errorMessage(pumpError) : ''}
          </div>
        </div>
      </div>

      {control && (
        <div className="mt-3 flex items-start gap-2 rounded-lg bg-indigo-50 px-3 py-2 text-xs text-indigo-700">
          <Lock size={14} className="mt-0.5 shrink-0" />
          <span>
            Đang giữ quyền: <b>{ACTOR_LABEL[control.actor] || control.actor}</b> ({control.action === 'on' ? 'bật' : 'tắt'})
            tới {formatTime(control.until)}. Lệnh ưu tiên thấp hơn sẽ bị từ chối.
          </span>
        </div>
      )}

      {canControl ? (
        <div className="mt-4 space-y-3">
          <div className="flex flex-wrap items-center gap-2 text-sm text-gray-600">
            <label htmlFor="pump-duration-select" className="font-medium">Thời gian tưới</label>
            <select id="pump-duration-select" value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}
              className="rounded-md border border-gray-300 bg-white px-2.5 py-1.5 text-sm">
              {DURATIONS.map((m) => <option key={m} value={m}>{m} phút</option>)}
            </select>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={sending} onClick={() => send('on')}
              className="flex-1 min-w-[7rem] rounded-lg bg-sky-600 px-3 py-2 text-sm font-medium text-white hover:bg-sky-700 disabled:opacity-50">
              Bật {minutes} phút
            </button>
            <button type="button" disabled={sending} onClick={() => send('off')}
              className="flex-1 min-w-[5rem] rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-50">
              Tắt
            </button>
          </div>
        </div>
      ) : (
        <p className="mt-4 text-xs text-gray-500">Chỉ quản trị viên hoặc quản lý mới điều khiển được bơm.</p>
      )}

      {command && (
        <p role="status" aria-live="polite" className={`mt-3 text-xs ${command.status === 'applied' ? 'text-emerald-700' : command.status === 'pending' ? 'text-gray-600' : 'text-red-600'}`}>
          Lệnh {command.action === 'on' ? 'bật' : 'tắt'}: {command.timedOut ? 'chưa có phản hồi, xem lại sau'
            : RESULT_TEXT[command.status] || command.status}
          {command.reason ? ` (${command.reason})` : ''}
        </p>
      )}
      {sendError && <p role="alert" className="mt-3 text-xs text-red-600">{sendError}</p>}
    </div>
  );
};

export default PumpControl;
