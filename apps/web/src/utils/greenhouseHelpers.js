// src/utils/greenhouseHelpers.js
// Hàm thuần cho hiển thị trạng thái kết nối nhà kính/khu vực và lựa chọn zone (dùng được trực tiếp trong Node test).
import { zoneOptions as catalogZoneOptions } from './irrigationHistory.js';

/**
 * Thêm `expected_revision` (phiên bản thấy khi mở form) vào payload sửa nhà kính/zone. Nếu admin khác đã lưu sau
 * lúc đó, máy chủ trả 409 thay vì ghi đè. Bản ghi không có `revision` (máy chủ cũ) thì gửi như trước.
 */
export function withExpectedRevision(payload, record) {
  const revision = record?.revision;
  return Number.isInteger(revision) && revision >= 0 ? { ...payload, expected_revision: revision } : { ...payload };
}

/** Lỗi 409 khi sửa: bản ghi đã đổi bởi người khác, cần tải lại danh sách để có phiên bản mới. */
export function isStaleEdit(error) {
  return error?.response?.status === 409;
}

/** Suy ra trạng thái kết nối nhất quán cho zone (tương thích response cũ không có connection_status). */
export function resolveConnectionStatus(zone) {
  if (!zone) return 'waiting';
  if (zone.connection_status && ['online', 'waiting', 'stale', 'paused'].includes(zone.connection_status)) {
    return zone.connection_status;
  }
  if (zone.paused) return 'paused';
  if (!zone.last_seen) return 'waiting';
  return zone.is_stale ? 'stale' : 'online';
}

const CONNECTION_META = {
  online: {
    status: 'online',
    label: 'Trực tuyến',
    dotClass: 'bg-status-ok',
    textClass: 'text-status-ok-text',
    chipClass: 'border-status-ok-border bg-status-ok-bg text-status-ok-text',
    badgeStatus: 'normal',
  },
  waiting: {
    status: 'waiting',
    label: 'Chờ kết nối',
    dotClass: 'bg-accent-600',
    textClass: 'text-accent-700',
    chipClass: 'border-accent-200 bg-accent-50 text-accent-700',
    badgeStatus: 'unknown',
  },
  stale: {
    status: 'stale',
    label: 'Mất tín hiệu',
    dotClass: 'bg-status-warning',
    textClass: 'text-status-warning-text',
    chipClass: 'border-status-warning-border bg-status-warning-bg text-status-warning-text',
    badgeStatus: 'warning',
  },
  paused: {
    status: 'paused',
    label: 'Tạm ngừng',
    dotClass: 'bg-border-strong',
    textClass: 'text-ink-subtle',
    chipClass: 'border-border-strong bg-surface-muted text-ink-muted',
    badgeStatus: 'unknown',
  },
};

export function connectionStatusMeta(zoneOrStatus) {
  const key = typeof zoneOrStatus === 'string' ? zoneOrStatus : resolveConnectionStatus(zoneOrStatus);
  return CONNECTION_META[key] || CONNECTION_META.waiting;
}

export function formatGreenhouseHeading(greenhouse) {
  if (!greenhouse) return '';
  return greenhouse.name ? `${greenhouse.greenhouse_id} · ${greenhouse.name}` : `Nhà kính ${greenhouse.greenhouse_id}`;
}

export function formatZoneShortLabel(zone) {
  if (!zone) return '';
  return zone.name ? `Zone ${zone.zone_id} · ${zone.name}` : `Zone ${zone.zone_id}`;
}

/** Danh sách lựa chọn zone cho lịch tưới: ưu tiên danh sách thật từ `/bigdata/zones`, fallback catalog. */
export function buildZoneOptions(greenhouses, catalogTopology) {
  if (Array.isArray(greenhouses) && greenhouses.length > 0) {
    const options = [];
    for (const gh of greenhouses) {
      for (const z of gh.zones || []) {
        const namePart = z.name ? ` — ${z.name}` : '';
        const pausedPart = z.paused ? ' (tạm ngừng)' : '';
        options.push({
          value: `${gh.greenhouse_id}/${z.zone_id}`,
          gh: gh.greenhouse_id,
          zone: z.zone_id,
          paused: Boolean(z.paused),
          name: z.name || null,
          crop_type: z.crop_type || null,
          label: `${gh.greenhouse_id} / ${z.zone_id}${namePart}${pausedPart}`,
        });
      }
    }
    return options;
  }
  return catalogZoneOptions(catalogTopology).map((opt) => ({
    ...opt,
    paused: false,
    name: null,
    crop_type: null,
  }));
}
