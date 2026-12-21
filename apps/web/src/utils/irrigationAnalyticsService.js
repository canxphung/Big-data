import api from "./api";
import { analyticsParams, buildPrintModel, canViewIrrigationAnalytics } from "./irrigationAnalyticsFormat";

export * from "./irrigationAnalyticsFormat";
export { analyticsParams, buildPrintModel, canViewIrrigationAnalytics };

export const IRRIGATION_ANALYTICS_ENDPOINT = "/core-operations/irrigation-analytics/weekly";
export const IRRIGATION_RUNS_ENDPOINT = "/core-operations/irrigation-analytics/runs";

export async function getWeeklyIrrigationAnalytics(filters, signal) {
  const { data } = await api.get(IRRIGATION_ANALYTICS_ENDPOINT, {
    params: analyticsParams(filters),
    signal,
  });
  return data;
}

export async function getIrrigationAnalyticsRuns(filters, { limit = 20, cursor = null, signal } = {}) {
  const { data } = await api.get(IRRIGATION_RUNS_ENDPOINT, {
    params: analyticsParams(filters, { limit, cursor }),
    signal,
  });
  return data;
}
