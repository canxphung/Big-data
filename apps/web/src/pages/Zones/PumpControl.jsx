// src/pages/Zones/PumpControl.jsx
// Trạng thái bơm do thiết bị xác nhận, actor đang giữ quyền (ADR-0003) và lệnh thủ công. Lệnh trả 202
// (đã vào hàng đợi); trạng thái thật theo dõi qua /commands/{id} tới khi có kết quả từ thiết bị. Lần tưới gần nhất
// (hoặc đang tưới) lấy từ /control/history, số lít đo bằng cảm biến lưu lượng.
import React, { useCallback, useEffect, useState } from 'react';
import { Power, PowerOff, Lock, Droplets } from 'lucide-react';
import { pumpModeText, waterAdvice } from '../../utils/irrigation';
import Button from '../../components/ui/Button';
import { Select } from '../../components/ui/Field';
import StatusBadge from '../../components/ui/StatusBadge';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getCommand, getZonePump, sendPumpCommand } from '../../utils/bigdataService';
import schedulingService from '../../utils/schedulingService';
import { sourceLabel } from '../../utils/auditLogFormat';
import { formatDateTime } from '../../utils/irrigationAnalyticsFormat';
import { durationText, waterText } from '../../utils/irrigationHistory';
import { timeFormatter } from './zoneFormat';

const DURATIONS = [1, 5, 10, 30]; // phút
const ACTOR_LABEL = { user: 'thủ công', schedule: 'lịch tưới', auto: 'tưới tự động' };
const RESULT_TEXT = {
  pending: 'đang chờ thiết bị phản hồi…', applied: 'thiết bị đã thực hiện', rejected: 'thiết bị từ chối',
  expired: 'hết hạn trước khi tới thiết bị', failed: 'thất bại',
};
const COMMAND_POLL_MS = 1000;
const COMMAND_POLL_LIMIT = 90; // ~90 s: dài hơn hạn lệnh 60 s + thời gian quét no_result
const HISTORY_REFRESH_MS = 15000;

const LastRun = ({ run, error, timeZone }) => {
  if (error && !run) return <p className="mt-3 text-xs text-ink-subtle">Không tải được lần tưới gần nhất: {errorMessage(error)}</p>;
  if (!run) return <p className="mt-3 text-xs text-ink-subtle">Chưa có lần tưới nào trong 7 ngày qua.</p>;
  const water = waterText(run);
  const running = run.status === 'running' || run.status === 'running_uncertain';
  return (
    <div className="mt-3 flex items-start gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2 text-xs text-ink-muted">
      <Droplets size={14} className="mt-0.5 shrink-0 text-brand-700" aria-hidden="true" />
      <div>
        <div className="font-semibold text-ink">
          {running ? 'Đang tưới' : 'Lần tưới gần nhất'}: {formatDateTime(run.timestamp, timeZone)}
        </div>
        <div className="tabular-nums">
          {running ? 'đã chạy ' : ''}{durationText(run)} · <b className="text-ink">{water.text}</b> · {sourceLabel(run.source)}
        </div>
        {water.note && <div className="text-ink-subtle">{water.note}</div>}
      </div>
    </div>
  );
};

const PumpControl = ({ gh, zone, canControl, timeZone, readings, sensors, alerts }) => {
  const [minutes, setMinutes] = useState(5);
  const [sending, setSending] = useState(false);
  const [command, setCommand] = useState(null); // { id, action, status, reason }
  const [sendError, setSendError] = useState(null);
  const formatTime = timeFormatter(timeZone);

  const fetchPump = useCallback((signal) => getZonePump(gh, zone, signal), [gh, zone]);
  const { data: pump, error: pumpError, refresh } = usePolling(fetchPump, 5000, [gh, zone]);
  const fetchLastRun = useCallback(
    (signal) => schedulingService.getIrrigationHistory({ gh, zone, days: 7, limit: 1, signal }),
    [gh, zone]
  );
  const { data: history, error: historyError, refresh: refreshHistory } = usePolling(fetchLastRun, HISTORY_REFRESH_MS, [gh, zone]);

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
          refreshHistory();
        }
      } catch (err) {
        if (!cancelled && tries >= COMMAND_POLL_LIMIT) {
          setSendError(errorMessage(err));
          setCommand((c) => (c ? { ...c, timedOut: true } : c));
        }
      }
    }, COMMAND_POLL_MS);
    return () => { cancelled = true; clearInterval(timer); };
  }, [command, refresh, refreshHistory]);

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
  const modeText = pumpModeText(pump);

  const cmdBadgeStatus = command?.timedOut
    ? 'warning'
    : command?.status === 'applied'
      ? 'normal'
      : command?.status === 'pending'
        ? 'unknown'
        : 'critical';

  return (
    <div className="rounded-xl border border-border bg-surface p-4">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 className="font-semibold text-ink">Bơm tưới</h3>
        <StatusBadge
          status={state === 'on' ? 'normal' : 'unknown'}
          label={state === 'on' ? 'Đang chạy' : state === 'off' ? 'Đang tắt' : 'Chưa xác nhận'}
        />
      </div>
      <div className="flex items-center gap-3">
        <span className={`inline-flex h-10 w-10 items-center justify-center rounded-full ${
          state === 'on' ? 'bg-brand-50 text-brand-700' : 'bg-surface-muted text-ink-subtle'
        }`}>
          {state === 'on' ? <Power size={20} aria-hidden="true" /> : <PowerOff size={20} aria-hidden="true" />}
        </span>
        <div>
          <div className="font-semibold text-ink">
            {state === 'on' ? 'Bơm đang hoạt động' : state === 'off' ? 'Bơm đang tắt' : 'Chưa có xác nhận từ thiết bị'}
          </div>
          <div className="text-xs text-ink-subtle">
            {pump?.event_time ? `Thiết bị xác nhận lúc ${formatTime(pump.event_time)}` : pumpError ? errorMessage(pumpError) : 'Theo dõi trực tiếp qua MQTT'}
          </div>
        </div>
      </div>
      {modeText && <p className="mt-2 text-xs text-ink-muted">{modeText}</p>}
      <LastRun run={history?.events?.[0]} error={historyError} timeZone={timeZone} />

      <div className="mt-4 border-l-2 border-brand-600 bg-brand-50 px-3 py-2 text-sm leading-6 text-brand-800">
        <h4 className="font-semibold">Gợi ý theo cảm biến</h4>
        <p>{sending || command?.status === 'pending'
          ? 'Chờ thiết bị xác nhận lệnh vừa gửi trước khi đánh giá lại.'
          : waterAdvice(readings, sensors, alerts, pumpError ? null : pump)}</p>
      </div>

      {control && (
        <div className="mt-3 flex items-start gap-2 rounded-lg border border-border bg-surface-muted px-3 py-2 text-xs text-ink-muted">
          <Lock size={14} className="mt-0.5 shrink-0 text-accent-700" aria-hidden="true" />
          <span>
            Đang giữ quyền: <b>{ACTOR_LABEL[control.actor] || control.actor}</b> ({control.action === 'on' ? 'bật' : 'tắt'})
            tới {formatTime(control.until)}. Lệnh ưu tiên thấp hơn sẽ bị từ chối.
          </span>
        </div>
      )}

      {canControl ? (
        <div className="mt-4 space-y-3">
          <div className="flex flex-wrap items-center gap-2 text-sm text-ink-muted">
            <label htmlFor="pump-duration-select" className="text-xs font-semibold text-ink">Thời gian tưới</label>
            <Select id="pump-duration-select" value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} className="w-auto min-w-28">
              {DURATIONS.map((m) => <option key={m} value={m}>{m} phút</option>)}
            </Select>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="button" disabled={sending} onClick={() => send('on')} className="min-w-[7rem] flex-1">
              Bật {minutes} phút
            </Button>
            <Button type="button" variant="secondary" disabled={sending} onClick={() => send('off')} className="min-w-[5rem] flex-1">
              Tắt
            </Button>
          </div>
        </div>
      ) : (
        <p className="mt-4 text-xs text-ink-subtle">Chỉ quản trị viên hoặc quản lý mới điều khiển được bơm.</p>
      )}

      {command && (
        <div role="status" aria-live="polite" className="mt-3 flex flex-wrap items-center gap-2 text-xs text-ink-muted">
          <StatusBadge
            status={cmdBadgeStatus}
            label={`Lệnh ${command.action === 'on' ? 'bật' : 'tắt'}`}
          />
          <span>
            {command.timedOut ? 'chưa có phản hồi, xem lại sau' : RESULT_TEXT[command.status] || command.status}
            {command.reason ? ` (${command.reason})` : ''}
          </span>
        </div>
      )}
      {sendError && <p role="alert" className="mt-3 text-xs text-status-critical-text">{sendError}</p>}
    </div>
  );
};

export default PumpControl;
