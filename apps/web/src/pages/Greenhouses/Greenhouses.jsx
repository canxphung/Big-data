// src/pages/Greenhouses/Greenhouses.jsx
// Trang Quản lý nhà kính dành cho Admin: thêm nhà kính/khu vực, đặt tên/loại cây trồng,
// theo dõi trạng thái kết nối thiết bị theo thời gian thực, tạm ngừng/kích hoạt lại khu vực và đồng bộ simulator.
import React, { useCallback, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Clock,
  Droplets,
  PauseCircle,
  Pencil,
  PlayCircle,
  Plus,
  RefreshCw,
  Sprout,
  Warehouse,
  Wifi,
  WifiOff,
} from 'lucide-react';
import Modal from '../../components/Modal';
import NotificationToast from '../../components/NotificationToast';
import PageHeader from '../../components/PageHeader';
import Button from '../../components/ui/Button';
import { StatCard } from '../../components/ui/Card';
import DataTable from '../../components/ui/DataTable';
import { Field, Input, Textarea } from '../../components/ui/Field';
import { EmptyState, ErrorState, StaleBanner } from '../../components/ui/StateBlocks';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getCatalog } from '../../utils/bigdataService';
import {
  connectionStatusMeta,
  createGreenhouse,
  createZone,
  getGreenhouses,
  isStaleEdit,
  resolveConnectionStatus,
  syncSimulatorTopology,
  updateGreenhouse,
  updateZone,
  withExpectedRevision,
} from '../../utils/greenhouseService';
import { timeFormatter } from '../Zones/zoneFormat';

const REFRESH_MS = 5000;
const GREENHOUSE_ID_RE = /^gh[0-9]{2}$/;
const ZONE_ID_RE = /^z[0-9]+$/;

function syncFeedback(sync) {
  if (!sync) return null;
  if (sync.status === 'synced') return { message: sync.message || 'Đã đồng bộ sang simulator.', type: 'success' };
  if (sync.status === 'skipped') return { message: sync.message || 'Đồng bộ simulator đang tắt.', type: 'info' };
  return { message: sync.message || 'Chưa gửi được cấu hình sang simulator.', type: 'warning' };
}

const GreenhouseFormModal = ({ isOpen, mode, initial, suggestedId, onClose, onSubmit, busy }) => {
  const [ghId, setGhId] = useState('');
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [formError, setFormError] = useState('');

  React.useEffect(() => {
    if (!isOpen) return;
    setGhId(mode === 'edit' ? (initial?.greenhouse_id || '') : (suggestedId || 'gh04'));
    setName(mode === 'edit' ? (initial?.name || '') : '');
    setDescription(mode === 'edit' ? (initial?.description || '') : '');
    setFormError('');
  }, [isOpen, mode, initial, suggestedId]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    const normalizedId = ghId.trim().toLowerCase();
    const cleanName = name.trim();
    if (mode === 'create' && (!GREENHOUSE_ID_RE.test(normalizedId) || Number(normalizedId.slice(2)) < 1)) {
      setFormError('Mã nhà kính phải có dạng ghNN (ví dụ gh04).');
      return;
    }
    if (mode === 'edit' && !cleanName) {
      setFormError('Vui lòng nhập tên nhà kính.');
      return;
    }
    setFormError('');
    const err = await onSubmit(
      mode === 'create'
        ? { greenhouse_id: normalizedId, name: cleanName, description: description.trim() }
        : { name: cleanName, description: description.trim() }
    );
    if (err) setFormError(err);
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={mode === 'edit' ? `Sửa nhà kính ${initial?.greenhouse_id || ''}` : 'Thêm nhà kính mới'}
    >
      <form onSubmit={handleSubmit} className="space-y-4">
        <Field
          id="gh-form-id"
          label="Mã nhà kính"
          required
          hint={mode === 'create' ? 'Định dạng ghNN, ví dụ gh04.' : 'Mã nhà kính không thể thay đổi.'}
        >
          <Input
            id="gh-form-id"
            value={ghId}
            disabled={mode === 'edit' || busy}
            onChange={(e) => setGhId(e.target.value)}
            placeholder="gh04"
            maxLength={4}
          />
        </Field>
        <Field id="gh-form-name" label="Tên hiển thị" required={mode === 'edit'}>
          <Input
            id="gh-form-name"
            value={name}
            disabled={busy}
            onChange={(e) => setName(e.target.value)}
            placeholder="Ví dụ: Nhà kính dưa lưới phía Bắc"
            maxLength={120}
          />
        </Field>
        <Field id="gh-form-desc" label="Mô tả / vị trí">
          <Textarea
            id="gh-form-desc"
            rows={3}
            value={description}
            disabled={busy}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Ghi chú diện tích, vị trí hoặc hệ thống tưới..."
            maxLength={300}
          />
        </Field>
        {formError && <p role="alert" className="text-xs font-medium text-status-critical-text">{formError}</p>}
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose} disabled={busy}>Hủy</Button>
          <Button type="submit" disabled={busy}>
            {busy ? 'Đang lưu...' : mode === 'edit' ? 'Lưu thay đổi' : 'Thêm nhà kính'}
          </Button>
        </div>
      </form>
    </Modal>
  );
};

const ZoneFormModal = ({ isOpen, mode, greenhouse, initial, onClose, onSubmit, busy }) => {
  const [zoneId, setZoneId] = useState('');
  const [name, setName] = useState('');
  const [cropType, setCropType] = useState('');
  const [notes, setNotes] = useState('');
  const [formError, setFormError] = useState('');

  React.useEffect(() => {
    if (!isOpen) return;
    setZoneId(mode === 'edit' ? (initial?.zone_id || '') : (greenhouse?.next_zone_id || 'z1'));
    setName(mode === 'edit' ? (initial?.name || '') : '');
    setCropType(mode === 'edit' ? (initial?.crop_type || '') : '');
    setNotes(mode === 'edit' ? (initial?.notes || '') : '');
    setFormError('');
  }, [isOpen, mode, greenhouse, initial]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    const normalizedId = zoneId.trim().toLowerCase();
    const cleanName = name.trim();
    if (mode === 'create' && (!ZONE_ID_RE.test(normalizedId) || Number(normalizedId.slice(1)) < 1)) {
      setFormError('Mã khu vực phải có dạng zN (ví dụ z5).');
      return;
    }
    if (!cleanName) {
      setFormError('Vui lòng nhập tên khu vực (ví dụ: Vườn cà chua).');
      return;
    }
    setFormError('');
    const err = await onSubmit(
      mode === 'create'
        ? { zone_id: normalizedId, name: cleanName, crop_type: cropType.trim(), notes: notes.trim() }
        : { name: cleanName, crop_type: cropType.trim(), notes: notes.trim() }
    );
    if (err) setFormError(err);
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={
        mode === 'edit'
          ? `Chỉnh sửa khu vực ${greenhouse?.greenhouse_id} / ${initial?.zone_id}`
          : `Thêm khu vực vào ${greenhouse?.greenhouse_id || ''}`
      }
    >
      <form onSubmit={handleSubmit} className="space-y-4">
        <Field
          id="zone-form-id"
          label="Mã khu vực"
          required
          hint={mode === 'create' ? 'Định dạng zN (tự gợi ý mã tiếp theo).' : 'Mã khu vực không thể thay đổi.'}
        >
          <Input
            id="zone-form-id"
            value={zoneId}
            disabled={mode === 'edit' || busy}
            onChange={(e) => setZoneId(e.target.value)}
            placeholder="z5"
            maxLength={10}
          />
        </Field>
        <Field id="zone-form-name" label="Tên khu vực" required>
          <Input
            id="zone-form-name"
            value={name}
            disabled={busy}
            onChange={(e) => setName(e.target.value)}
            placeholder="Ví dụ: Vườn cà chua"
            maxLength={120}
          />
        </Field>
        <Field id="zone-form-crop" label="Loại cây trồng">
          <Input
            id="zone-form-crop"
            value={cropType}
            disabled={busy}
            onChange={(e) => setCropType(e.target.value)}
            placeholder="Ví dụ: Cà chua bi, Dưa lưới, Xà lách..."
            maxLength={80}
          />
        </Field>
        <Field id="zone-form-notes" label="Ghi chú">
          <Textarea
            id="zone-form-notes"
            rows={2}
            value={notes}
            disabled={busy}
            onChange={(e) => setNotes(e.target.value)}
            placeholder="Ghi chú giống cây, giai đoạn sinh trưởng hoặc lắp đặt cảm biến..."
            maxLength={300}
          />
        </Field>
        {formError && <p role="alert" className="text-xs font-medium text-status-critical-text">{formError}</p>}
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose} disabled={busy}>Hủy</Button>
          <Button type="submit" disabled={busy}>
            {busy ? 'Đang lưu...' : mode === 'edit' ? 'Lưu thay đổi' : 'Thêm khu vực'}
          </Button>
        </div>
      </form>
    </Modal>
  );
};

const Greenhouses = () => {
  const { data: catalog } = usePolling(getCatalog, 0);
  const { data, error, loading, lastUpdated, refresh } = usePolling(getGreenhouses, REFRESH_MS);
  const timeZone = catalog?.topology?.timezone || 'Asia/Ho_Chi_Minh';
  const formatTime = useMemo(() => timeFormatter(timeZone, true), [timeZone]);

  const [ghModal, setGhModal] = useState({ open: false, mode: 'create', target: null });
  const [zoneModal, setZoneModal] = useState({ open: false, mode: 'create', greenhouse: null, target: null });
  const [pauseTarget, setPauseTarget] = useState(null); // { gh, zone }
  const [busyKey, setBusyKey] = useState('');
  const [toast, setToast] = useState({ show: false, message: '', type: 'info' });

  const showToast = useCallback((message, type = 'success') => {
    setToast({ show: true, message, type });
  }, []);

  const greenhouses = useMemo(() => data?.greenhouses || [], [data]);
  const summary = data?.summary || {
    total_greenhouses: greenhouses.length,
    total_zones: greenhouses.reduce((sum, g) => sum + (g.zones?.length || 0), 0),
    online_zones: 0,
    waiting_zones: 0,
    stale_zones: 0,
    paused_zones: 0,
  };

  const handleSaveGreenhouse = async (payload) => {
    setBusyKey('gh-form');
    try {
      if (ghModal.mode === 'create') {
        const res = await createGreenhouse(payload);
        const fb = syncFeedback(res.simulator_sync);
        showToast(
          `Đã thêm nhà kính ${res.greenhouse.greenhouse_id}.${fb ? ` ${fb.message}` : ''}`,
          fb?.type === 'warning' ? 'warning' : 'success'
        );
      } else {
        await updateGreenhouse(ghModal.target.greenhouse_id, withExpectedRevision(payload, ghModal.target));
        showToast(`Đã cập nhật nhà kính ${ghModal.target.greenhouse_id}.`, 'success');
      }
      setGhModal({ open: false, mode: 'create', target: null });
      refresh();
      return null;
    } catch (err) {
      if (ghModal.mode !== 'create' && isStaleEdit(err)) refresh();
      return errorMessage(err);
    } finally {
      setBusyKey('');
    }
  };

  const handleSaveZone = async (payload) => {
    const gh = zoneModal.greenhouse?.greenhouse_id;
    setBusyKey('zone-form');
    try {
      if (zoneModal.mode === 'create') {
        const res = await createZone(gh, payload);
        const fb = syncFeedback(res.simulator_sync);
        showToast(
          `Đã thêm ${gh} / ${res.zone.zone_id} (${res.zone.name}).${fb ? ` ${fb.message}` : ''}`,
          fb?.type === 'warning' ? 'warning' : 'success'
        );
      } else {
        await updateZone(gh, zoneModal.target.zone_id, withExpectedRevision(payload, zoneModal.target));
        showToast(`Đã cập nhật ${gh} / ${zoneModal.target.zone_id}.`, 'success');
      }
      setZoneModal({ open: false, mode: 'create', greenhouse: null, target: null });
      refresh();
      return null;
    } catch (err) {
      if (zoneModal.mode !== 'create' && isStaleEdit(err)) refresh();
      return errorMessage(err);
    } finally {
      setBusyKey('');
    }
  };

  const togglePause = async (gh, zone, nextPaused) => {
    const key = `${gh}/${zone.zone_id}`;
    setBusyKey(key);
    try {
      const res = await updateZone(gh, zone.zone_id, withExpectedRevision({ paused: nextPaused }, zone));
      const fb = syncFeedback(res.simulator_sync);
      const actionLabel = nextPaused ? 'Đã tạm ngừng' : 'Đã kích hoạt lại';
      showToast(
        `${actionLabel} khu vực ${key}.${fb ? ` ${fb.message}` : ''}`,
        fb?.type === 'warning' ? 'warning' : 'success'
      );
      setPauseTarget(null);
      refresh();
    } catch (err) {
      if (isStaleEdit(err)) {
        setPauseTarget(null);
        refresh();
      }
      showToast(errorMessage(err), 'error');
    } finally {
      setBusyKey('');
    }
  };

  const handleManualSync = async () => {
    setBusyKey('sync');
    try {
      const res = await syncSimulatorTopology();
      const fb = syncFeedback(res.simulator_sync) || { message: 'Hoàn tất đồng bộ.', type: 'success' };
      showToast(fb.message, fb.type);
    } catch (err) {
      showToast(errorMessage(err), 'error');
    } finally {
      setBusyKey('');
    }
  };

  const zoneColumns = (ghId) => [
    {
      key: 'zone_id',
      header: 'Khu vực',
      render: (z) => (
        <div className="flex items-center gap-2">
          <Link
            to={`/zones/${ghId}/${z.zone_id}`}
            className="font-semibold text-accent-700 hover:underline tabular-nums"
          >
            {ghId} / {z.zone_id}
          </Link>
          {!z.in_baseline && (
            <span className="rounded-full border border-brand-200 bg-brand-50 px-2 py-0.5 text-[11px] font-semibold text-brand-700">
              Mở rộng
            </span>
          )}
        </div>
      ),
    },
    {
      key: 'name',
      header: 'Tên khu vực',
      render: (z) => (
        <div className="max-w-xs">
          <p className={z.name ? 'truncate font-medium text-ink' : 'italic text-ink-subtle'}>
            {z.name || 'Chưa đặt tên'}
          </p>
          {z.notes && <p className="truncate text-xs text-ink-subtle">{z.notes}</p>}
        </div>
      ),
    },
    {
      key: 'crop_type',
      header: 'Loại cây trồng',
      render: (z) => z.crop_type ? (
        <span className="inline-flex items-center gap-1 rounded-full border border-border bg-surface-subtle px-2.5 py-0.5 text-xs font-medium text-ink">
          <Sprout size={12} className="text-brand-700" aria-hidden="true" />
          <span>{z.crop_type}</span>
        </span>
      ) : (
        <span className="text-ink-subtle">—</span>
      ),
    },
    {
      key: 'connection_status',
      header: 'Kết nối thiết bị',
      render: (z) => {
        const status = resolveConnectionStatus(z);
        const meta = connectionStatusMeta(status);
        const Icon = status === 'online' ? Wifi : status === 'stale' ? WifiOff : status === 'paused' ? PauseCircle : Clock;
        return (
          <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold ${meta.chipClass}`}>
            <Icon size={13} className="shrink-0" aria-hidden="true" />
            <span>{meta.label}</span>
          </span>
        );
      },
    },
    {
      key: 'last_seen',
      header: 'Tín hiệu cuối',
      render: (z) => (
        <span className="text-xs text-ink-muted tabular-nums">
          {z.last_seen ? formatTime(z.last_seen) : 'Chưa nhận dữ liệu'}
        </span>
      ),
    },
    {
      key: 'source',
      header: 'Nguồn',
      render: (z) => (
        <span className="text-xs text-ink-muted">
          {z.source || '—'}
        </span>
      ),
    },
    {
      key: 'actions',
      header: 'Thao tác',
      align: 'right',
      render: (z) => {
        const isPaused = Boolean(z.paused);
        const rowBusy = busyKey === `${ghId}/${z.zone_id}`;
        const ghObj = greenhouses.find((g) => g.greenhouse_id === ghId);
        return (
          <div className="flex justify-end gap-1.5">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={rowBusy}
              onClick={() => setZoneModal({ open: true, mode: 'edit', greenhouse: ghObj, target: z })}
            >
              <Pencil size={13} aria-hidden="true" />
              <span>Sửa</span>
            </Button>
            {isPaused ? (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={rowBusy}
                onClick={() => togglePause(ghId, z, false)}
              >
                <PlayCircle size={13} aria-hidden="true" />
                <span>{rowBusy ? 'Đang mở...' : 'Mở lại'}</span>
              </Button>
            ) : (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                disabled={rowBusy}
                onClick={() => setPauseTarget({ gh: ghId, zone: z })}
              >
                <PauseCircle size={13} aria-hidden="true" />
                <span>Tạm ngừng</span>
              </Button>
            )}
          </div>
        );
      },
    },
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Quản lý nhà kính"
        description="Mở rộng nhà kính và khu vực, gắn tên/loại cây trồng, theo dõi kết nối thiết bị và đồng bộ simulator."
        meta={`Tự làm mới mỗi ${REFRESH_MS / 1000} giây${lastUpdated ? ` · lần cuối ${formatTime(lastUpdated)}` : ''}`}
        actions={(
          <>
            <Button
              type="button"
              variant="secondary"
              disabled={busyKey === 'sync'}
              onClick={handleManualSync}
            >
              <RefreshCw size={15} className={busyKey === 'sync' ? 'animate-spin' : ''} aria-hidden="true" />
              <span>{busyKey === 'sync' ? 'Đang đồng bộ...' : 'Đồng bộ Simulator'}</span>
            </Button>
            <Button
              type="button"
              variant="secondary"
              onClick={refresh}
              disabled={loading}
            >
              <RefreshCw size={15} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
              <span>Làm mới</span>
            </Button>
            <Button
              type="button"
              onClick={() => setGhModal({ open: true, mode: 'create', target: null })}
            >
              <Plus size={15} aria-hidden="true" />
              <span>Thêm nhà kính</span>
            </Button>
          </>
        )}
      />

      {error && (
        <ErrorState
          message={`${data ? 'Lần cập nhật gần nhất lỗi, đang hiển thị bản trước: ' : 'Không tải được danh sách nhà kính: '}${errorMessage(error)}`}
          onRetry={refresh}
        />
      )}

      {data && !data.simulator_sync_enabled && (
        <StaleBanner message="Đồng bộ tự động sang simulator đang tắt (SIM_TOPOLOGY_SYNC). Khu vực mới vẫn lưu và hiển thị trạng thái chờ kết nối cho tới khi thiết bị thật hoặc simulator gửi dữ liệu." />
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        <StatCard
          label="Nhà kính"
          value={data ? summary.total_greenhouses : '—'}
          icon={Warehouse}
        />
        <StatCard
          label="Tổng khu vực"
          value={data ? summary.total_zones : '—'}
          sub="Bao gồm cả mở rộng & chờ kết nối"
        />
        <StatCard
          label="Trực tuyến"
          value={data ? summary.online_zones : '—'}
          icon={Wifi}
          toneClass="text-status-ok-text"
        />
        <StatCard
          label="Chờ kết nối"
          value={data ? summary.waiting_zones : '—'}
          icon={Clock}
          toneClass={summary.waiting_zones ? 'text-accent-700' : 'text-ink'}
        />
        <StatCard
          label="Tạm ngừng"
          value={data ? summary.paused_zones : '—'}
          sub={summary.stale_zones > 0 ? `${summary.stale_zones} khu vực mất tín hiệu` : 'Không có mất tín hiệu'}
          icon={PauseCircle}
          toneClass={summary.stale_zones > 0 ? 'text-status-warning-text' : 'text-ink'}
        />
      </div>

      {loading && !data ? (
        <div className="flex justify-center py-16" role="status" aria-live="polite">
          <div className="h-9 w-9 animate-spin rounded-full border-2 border-border border-t-brand-700" />
        </div>
      ) : greenhouses.length === 0 ? (
        <EmptyState
          icon={Warehouse}
          title="Chưa có nhà kính nào"
          description="Thêm nhà kính đầu tiên để bắt đầu khai báo khu vực và theo dõi kết nối thiết bị."
          action={(
            <Button type="button" onClick={() => setGhModal({ open: true, mode: 'create', target: null })}>
              <Plus size={15} aria-hidden="true" />
              <span>Thêm nhà kính</span>
            </Button>
          )}
        />
      ) : (
        <div className="space-y-4">
          {greenhouses.map((gh) => {
            const tank = gh.water_level;
            return (
              <section key={gh.greenhouse_id} className="overflow-hidden rounded-xl border border-border bg-surface">
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-border px-4 py-3.5 sm:px-5">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <Warehouse size={18} className="shrink-0 text-brand-700" aria-hidden="true" />
                      <h2 className="text-base font-bold text-ink">
                        {gh.name ? `${gh.greenhouse_id} · ${gh.name}` : `Nhà kính ${gh.greenhouse_id}`}
                      </h2>
                      {!gh.in_baseline && (
                        <span className="rounded-full border border-brand-200 bg-brand-50 px-2 py-0.5 text-[11px] font-semibold text-brand-700">
                          Mở rộng
                        </span>
                      )}
                      <span className="rounded-full border border-border bg-surface-muted px-2 py-0.5 text-xs font-medium text-ink-muted tabular-nums">
                        {gh.zones.length} khu vực
                      </span>
                      <span className="inline-flex items-center gap-1 rounded-full border border-border bg-surface-subtle px-2 py-0.5 text-xs text-ink-muted tabular-nums">
                        <Droplets size={12} className="text-accent-700" aria-hidden="true" />
                        <span>
                          {tank && Number.isFinite(tank.value)
                            ? `Bồn nước ${tank.value.toFixed(1)}%${tank.is_stale ? ' (cũ)' : ''}`
                            : 'Chưa có số đo bồn'}
                        </span>
                      </span>
                    </div>
                    {gh.description && <p className="text-xs text-ink-muted">{gh.description}</p>}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => setGhModal({ open: true, mode: 'edit', target: gh })}
                    >
                      <Pencil size={13} aria-hidden="true" />
                      <span>Sửa</span>
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      onClick={() => setZoneModal({ open: true, mode: 'create', greenhouse: gh, target: null })}
                    >
                      <Plus size={14} aria-hidden="true" />
                      <span>Thêm khu vực</span>
                    </Button>
                  </div>
                </div>

                <DataTable
                  columns={zoneColumns(gh.greenhouse_id)}
                  rows={gh.zones}
                  rowKey={(z) => `${gh.greenhouse_id}/${z.zone_id}`}
                  emptyMessage="Nhà kính này chưa có khu vực nào. Bấm “Thêm khu vực” để khai báo."
                />
              </section>
            );
          })}
        </div>
      )}

      <GreenhouseFormModal
        isOpen={ghModal.open}
        mode={ghModal.mode}
        initial={ghModal.target}
        suggestedId={data?.next_greenhouse_id}
        busy={busyKey === 'gh-form'}
        onClose={() => setGhModal({ open: false, mode: 'create', target: null })}
        onSubmit={handleSaveGreenhouse}
      />

      <ZoneFormModal
        isOpen={zoneModal.open}
        mode={zoneModal.mode}
        greenhouse={zoneModal.greenhouse}
        initial={zoneModal.target}
        busy={busyKey === 'zone-form'}
        onClose={() => setZoneModal({ open: false, mode: 'create', greenhouse: null, target: null })}
        onSubmit={handleSaveZone}
      />

      <Modal
        isOpen={Boolean(pauseTarget)}
        onClose={() => setPauseTarget(null)}
        title="Tạm ngừng hoạt động khu vực"
      >
        {pauseTarget && (
          <div className="space-y-4 text-sm text-ink-muted">
            <p>
              Bạn muốn tạm ngừng khu vực <strong className="text-ink">{pauseTarget.gh} / {pauseTarget.zone.zone_id}</strong>
              {pauseTarget.zone.name ? ` (${pauseTarget.zone.name})` : ''}?
            </p>
            <ul className="list-disc space-y-1 pl-5 text-xs">
              <li>Lịch tưới tự động sẽ bỏ qua khu vực này trong thời gian tạm ngừng.</li>
              <li>Simulator (nếu đang bật đồng bộ) sẽ ngừng phát dữ liệu cảm biến và tắt bơm của khu vực.</li>
              <li>Bạn có thể kích hoạt lại bất cứ lúc nào mà không mất dữ liệu lịch sử.</li>
            </ul>
            <div className="flex justify-end gap-2 pt-2">
              <Button type="button" variant="secondary" onClick={() => setPauseTarget(null)}>Hủy</Button>
              <Button
                type="button"
                variant="danger"
                disabled={busyKey === `${pauseTarget.gh}/${pauseTarget.zone.zone_id}`}
                onClick={() => togglePause(pauseTarget.gh, pauseTarget.zone, true)}
              >
                {busyKey === `${pauseTarget.gh}/${pauseTarget.zone.zone_id}` ? 'Đang xử lý...' : 'Xác nhận tạm ngừng'}
              </Button>
            </div>
          </div>
        )}
      </Modal>

      <NotificationToast
        show={toast.show}
        message={toast.message}
        type={toast.type}
        onClose={() => setToast((prev) => ({ ...prev, show: false }))}
      />
    </div>
  );
};

export default Greenhouses;
