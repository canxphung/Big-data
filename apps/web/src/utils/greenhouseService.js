// src/utils/greenhouseService.js
// API quản lý nhà kính & khu vực (admin tạo/sửa/tạm ngừng/đồng bộ simulator) và re-export helper.
import api from './api';
import { API_ENDPOINTS } from './constants';

const G = API_ENDPOINTS.CORE_OPERATIONS.GREENHOUSES;

export const getGreenhouses = async (signal) => (await api.get(G.BASE, { signal })).data;
export const createGreenhouse = async (payload) => (await api.post(G.BASE, payload)).data;
export const updateGreenhouse = async (gh, payload) => (await api.patch(G.BY_ID(gh), payload)).data;
export const createZone = async (gh, payload) => (await api.post(G.ZONES(gh), payload)).data;
export const updateZone = async (gh, zone, payload) => (await api.patch(G.ZONE_BY_ID(gh, zone), payload)).data;
export const syncSimulatorTopology = async () => (await api.post(G.SYNC_SIMULATOR)).data;

export {
  buildZoneOptions,
  connectionStatusMeta,
  formatGreenhouseHeading,
  formatZoneShortLabel,
  isStaleEdit,
  resolveConnectionStatus,
  withExpectedRevision,
} from './greenhouseHelpers.js';
