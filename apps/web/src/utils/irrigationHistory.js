// Lịch tưới theo zone và lịch sử tưới từ GET /control/history. Mỗi mục lịch sử là một lần bơm thật do thiết bị
// xác nhận; số lít đo bằng cảm biến lưu lượng trong khoảng bơm chạy, không ước tính từ thời lượng.
import { coverage, duration, litres } from './irrigationAnalyticsFormat.js';

export const MAX_SCHEDULE_MINUTES = 60; // pump_command.v1: duration_s ≤ 3600

/** Mọi zone của topology catalog: gh01/z1 … ghNN/zM. */
export function zoneOptions(topology) {
  const greenhouses = Number(topology?.greenhouses) || 0;
  const zonesPerGreenhouse = Number(topology?.zones_per_greenhouse) || 0;
  const options = [];
  for (let g = 1; g <= greenhouses; g += 1) {
    const gh = `gh${String(g).padStart(2, '0')}`;
    for (let z = 1; z <= zonesPerGreenhouse; z += 1) {
      options.push({ value: `${gh}/z${z}`, gh, zone: `z${z}`, label: `${gh} / z${z}` });
    }
  }
  return options;
}

export function splitZone(value) {
  const [greenhouse_id = '', zone_id = ''] = String(value || '').split('/');
  return { greenhouse_id, zone_id };
}

export const zoneValue = (gh, zone) => (gh && zone ? `${gh}/${zone}` : '');
export const zoneLabel = (gh, zone) => (gh && zone ? `${gh} / ${zone}` : '—');

export function historyParams({ gh, zone, days = 7, limit = 50 } = {}) {
  const params = { days, limit };
  if (gh) params.gh = gh;
  if (gh && zone) params.zone = zone;
  return params;
}

export function durationText(event) {
  return Number.isFinite(event?.duration_s) ? duration(event.duration_s) : '—';
}

/** Số lít của một lần bơm: đủ số đo, chỉ có một phần (cận dưới) hoặc không có số đo. */
export function waterText(event) {
  if (!Number.isFinite(event?.water_liters)) {
    return { text: '—', note: 'Không có số đo lưu lượng cho lần bơm này' };
  }
  if (event.water_complete) return { text: litres(event.water_liters), note: null };
  return {
    text: `≥ ${litres(event.water_liters)}`,
    note: `Chỉ có số đo lưu lượng cho ${coverage(event.flow_coverage)} thời gian bơm`,
  };
}
