import test from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

// Shim extensionless ESM imports and import.meta.env when running under Node test runner (without Vite).
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (
      (specifier.startsWith("./") || specifier.startsWith("../"))
      && !specifier.endsWith(".js")
      && !specifier.endsWith(".mjs")
      && !specifier.endsWith(".json")
    ) {
      const candidate = new URL(`${specifier}.js`, context.parentURL);
      if (existsSync(fileURLToPath(candidate))) {
        return { url: candidate.href, shortCircuit: true };
      }
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url.endsWith("/src/utils/constants.js")) {
      const source = readFileSync(fileURLToPath(url), "utf8").replace(
        "import.meta.env.VITE_AI_ENABLED",
        '(import.meta.env?.VITE_AI_ENABLED ?? "false")'
      );
      return { format: "module", shortCircuit: true, source };
    }
    return nextLoad(url, context);
  },
});

const { API_ENDPOINTS, HTTP_STATUS } = await import("../src/utils/constants.js");
const {
  AIChatService,
  buildPlantProfileOptions,
  buildSensorOptions,
  normalizeGreenhouseId,
  normalizeZoneId,
} = await import("../src/utils/aiChatService.js");
const {
  AIRecommendationsService,
  buildCreateRecommendationPayload,
  buildHistoryQueryParams,
  buildOptimizeScheduleParams,
  normalizeHistoryItem,
} = await import("../src/utils/aiRecommendationsService.js");
const {
  AIAnalyticsService,
  buildAnalyticsTimeParams,
  validateDateRange,
} = await import("../src/utils/aiAnalyticsService.js");

function createMockApi(handlers = {}) {
  const calls = [];
  const invoke = async (method, url, ...rest) => {
    calls.push({ method, url, args: rest });
    const handler = handlers[`${method} ${url}`] || handlers[url];
    if (typeof handler === "function") {
      return handler(url, ...rest);
    }
    throw new Error(`Unexpected ${method} call to ${url}`);
  };
  return {
    calls,
    get: (url, config) => invoke("GET", url, config),
    post: (url, data, config) => invoke("POST", url, data, config),
  };
}

test("API_ENDPOINTS.AI contains both legacy and 12-zone/10-sensor endpoints", () => {
  assert.equal(API_ENDPOINTS.AI.CATALOG, "/greenhouse-ai/api/sensors/catalog");
  assert.equal(API_ENDPOINTS.AI.ZONES, "/greenhouse-ai/api/sensors/zones");
  assert.equal(API_ENDPOINTS.AI.ANALYTICS_CORRELATION, "/greenhouse-ai/api/analytics/correlation");
  assert.equal(API_ENDPOINTS.AI.ANALYTICS_FORECAST, "/greenhouse-ai/api/analytics/forecast");
  assert.equal(API_ENDPOINTS.AI.RECOMMENDATION_CREATE, "/greenhouse-ai/api/recommendation/create");
  assert.equal(API_ENDPOINTS.AI.RECOMMENDATION_SEND_TO_CORE("rec-1"), "/greenhouse-ai/api/recommendation/rec-1/send");
});

test("normalizers and catalog helpers handle 10 sensors, greenhouse scope, and plant profiles", () => {
  assert.equal(normalizeGreenhouseId(" GH02 "), "gh02");
  assert.equal(normalizeGreenhouseId(""), "gh01");
  assert.equal(normalizeZoneId(" Z3 "), "z3");
  assert.equal(normalizeZoneId("all", "z1", { allowAll: true }), "all");
  assert.equal(normalizeZoneId("all", "z1", { allowAll: false }), "all");

  const sensorOpts = buildSensorOptions(null);
  assert.equal(sensorOpts.length, 10);
  const waterLevel = sensorOpts.find((s) => s.sensor_type === "water_level");
  assert.equal(waterLevel.scope, "greenhouse");
  assert.match(waterLevel.optionLabel, /Cả nhà kính/);

  const plants = buildPlantProfileOptions({
    plant_profiles: { tomato: {}, strawberry: {}, custom_herb: { label: "Húng quế" } },
  });
  assert.equal(plants.find((p) => p.value === "tomato")?.label, "Cà chua");
  assert.equal(plants.find((p) => p.value === "strawberry")?.label, "Dâu tây");
  assert.equal(plants.find((p) => p.value === "custom_herb")?.label, "Húng quế");
});

test("AIChatService falls back to core-operations bigdata catalog/zones and propagates cancel", async () => {
  const mockApi = createMockApi({
    [`GET ${API_ENDPOINTS.AI.CATALOG}`]: async () => {
      throw { message: "AI down", status: 503 };
    },
    [`GET ${API_ENDPOINTS.CORE_OPERATIONS.BIGDATA.CATALOG}`]: async () => ({
      data: {
        catalog_version: "1.1.0",
        sensors: [{ sensor_type: "water_level", label: "Mực nước bồn chứa", unit: "%", scope: "greenhouse" }],
      },
    }),
    [`GET ${API_ENDPOINTS.AI.ZONES}`]: async () => {
      const err = new Error("canceled");
      err.name = "CanceledError";
      throw err;
    },
  });

  const svc = new AIChatService({ apiClient: mockApi });
  const catRes = await svc.getCatalog();
  assert.equal(catRes.success, true);
  assert.equal(catRes.data.catalog_version, "1.1.0");
  assert.equal(mockApi.calls[0].url, API_ENDPOINTS.AI.CATALOG);
  assert.equal(mockApi.calls[1].url, API_ENDPOINTS.CORE_OPERATIONS.BIGDATA.CATALOG);

  const zonesRes = await svc.getZones();
  assert.equal(zonesRes.success, false);
  assert.equal(zonesRes.canceled, true);
  assert.equal(mockApi.calls.filter((c) => c.url === API_ENDPOINTS.CORE_OPERATIONS.BIGDATA.ZONES).length, 0);
});

test("AIChatService sends greenhouse_id/zone_id/user_id and preserves advisories, source, and null readings", async () => {
  const mockApi = createMockApi({
    [`POST ${API_ENDPOINTS.AI.CHAT_MESSAGE}`]: async (_url, payload) => {
      assert.equal(payload.text, "So sánh 4 zone của gh02");
      assert.equal(payload.greenhouse_id, "gh02");
      assert.equal(payload.zone_id, "z3");
      assert.equal(payload.user_id, "u-42");
      return {
        data: {
          text: "Kết quả so sánh gh02",
          intent: "compare_zones",
          greenhouse_id: "gh02",
          zone_id: "z1",
          advisories: [{ sensor_type: "soil_ph", severity: "warning", message: "pH hơi thấp" }],
          recommendation_id: "rec-99",
          actions_taken: ["Checked 4 zones"],
          source: "gemini",
        },
      };
    },
    [`GET ${API_ENDPOINTS.AI.SENSORS_CURRENT}`]: async (_url, config) => {
      assert.deepEqual(config.params, { gh: "gh02", zone: "z3" });
      return {
        data: {
          greenhouse_id: "gh02",
          zone_id: "z3",
          readings: {
            soil_moisture: { value: 0, unit: "%", status: "critical", scope: "zone", is_stale: false },
            water_level: { value: null, unit: "%", status: "unknown", scope: "greenhouse", is_stale: true },
          },
          active_alerts: [],
        },
      };
    },
  });

  const svc = new AIChatService({ apiClient: mockApi });
  const chatRes = await svc.sendMessage("  So sánh 4 zone của gh02  ", {
    greenhouseId: "GH02",
    zoneId: "Z3",
    userId: "u-42",
  });
  assert.equal(chatRes.success, true);
  assert.equal(chatRes.response.greenhouse_id, "gh02");
  assert.equal(chatRes.response.zone_id, "z1");
  assert.equal(chatRes.response.source, "gemini");
  assert.equal(chatRes.response.recommendation_id, "rec-99");
  assert.equal(chatRes.response.advisories.length, 1);

  const curRes = await svc.getCurrentSensors({ gh: "GH02", zone: "Z3" });
  assert.equal(curRes.success, true);
  assert.equal(curRes.data.readings.soil_moisture.value, 0);
  assert.equal(curRes.data.readings.water_level.value, null);

  const failApi = createMockApi({
    [`POST ${API_ENDPOINTS.AI.CHAT_MESSAGE}`]: async () => {
      throw { status: HTTP_STATUS.TOO_MANY_REQUESTS, message: "Too fast" };
    },
  });
  const failSvc = new AIChatService({ apiClient: failApi });
  const errRes = await failSvc.sendMessage("Xin chào", { greenhouseId: "gh01", zoneId: "z1" });
  assert.equal(errRes.success, false);
  assert.equal(errRes.response.fallback, true);
  assert.match(errRes.response.text, /quá nhanh/);
});

test("AIRecommendationsService builds payloads, preserves blocked_reason and null values, and passes gh/zone/plant_type/days", async () => {
  assert.deepEqual(
    buildCreateRecommendationPayload({ greenhouse_id: "GH03", zone_id: "ALL", plant_types: ["strawberry"], priority: "high" }),
    { greenhouse_id: "gh03", zone_id: "all", plant_types: ["strawberry"], priority: "high", auto_send: false }
  );
  assert.deepEqual(
    buildHistoryQueryParams({ gh: "all", zone: "z2", days: 30, limit: 10 }),
    { days: 30, limit: 10, zone: "z2" }
  );
  assert.deepEqual(
    buildOptimizeScheduleParams({ gh: "GH02", zone: "Z4", plantType: "pepper", days: 30 }),
    { gh: "gh02", zone: "z4", plant_type: "pepper", days: 30 }
  );

  const blockedHistory = normalizeHistoryItem({
    id: "rec-blocked",
    timestamp: "2026-12-21T06:00:00Z",
    status: "created",
    sent_to_core: false,
    recommendation: { should_irrigate: false, blocked_reason: "water_tank_critical_low" },
  });
  assert.equal(blockedHistory.isActionable, false);

  const mockApi = createMockApi({
    [`POST ${API_ENDPOINTS.AI.RECOMMENDATION_CREATE}`]: async (_url, payload) => {
      assert.deepEqual(payload, {
        greenhouse_id: "gh01",
        zone_id: "z1",
        plant_types: ["tomato"],
        priority: "normal",
        auto_send: false,
      });
      return {
        data: {
          id: "rec-100",
          greenhouse_id: "gh01",
          zone_id: "z1",
          should_irrigate: false,
          blocked_reason: "water_tank_critical_low",
          soil_moisture: null,
          water_level: 11,
          duration_minutes: null,
          advisories: [{ sensor_type: "water_level", severity: "critical", message: "Bồn < 15%" }],
          zones: [],
        },
      };
    },
    [`GET ${API_ENDPOINTS.AI.RECOMMENDATION_OPTIMIZE_SCHEDULE}`]: async (_url, config) => {
      assert.deepEqual(config.params, { gh: "gh02", zone: "z4", plant_type: "cucumber", days: 30 });
      return {
        data: {
          greenhouse_id: "gh02",
          zone_id: "z4",
          plant_type: "cucumber",
          analysis_period_days: 30,
          data_points_analyzed: 0,
          schedule: [],
          recommendation: "Chưa đủ dữ liệu",
        },
      };
    },
    [`GET ${API_ENDPOINTS.AI.RECOMMENDATION_HISTORY}`]: async () => ({
      data: [{ id: "rec-100", status: "created", sent_to_core: false, recommendation: { should_irrigate: true } }],
    }),
    [`POST ${API_ENDPOINTS.AI.RECOMMENDATION_SEND_TO_CORE("rec-100")}`]: async () => {
      throw { status: HTTP_STATUS.FORBIDDEN, message: "Forbidden" };
    },
  });

  const svc = new AIRecommendationsService({ apiClient: mockApi });
  await svc.getRecommendationHistory({ gh: "gh01", days: 14 });
  assert.equal(svc.cache.size, 1);

  const created = await svc.createRecommendation({ greenhouse_id: "gh01", zone_id: "z1", plant_types: ["tomato"] });
  assert.equal(created.success, true);
  assert.equal(created.data.blocked_reason, "water_tank_critical_low");
  assert.equal(created.data.soil_moisture, null);
  assert.equal(created.data.duration_minutes, null);
  assert.equal(svc.cache.size, 0);

  const opt = await svc.getOptimizedSchedule({ gh: "GH02", zone: "Z4", plant_type: "cucumber", days: 30 });
  assert.equal(opt.success, true);
  assert.equal(opt.data.data_points_analyzed, 0);

  const sendForbidden = await svc.sendRecommendationToCore("rec-100", { priority: "high" });
  assert.equal(sendForbidden.success, false);
  assert.equal(sendForbidden.forbidden, true);
  assert.match(sendForbidden.error, /Admin hoặc Manager/);
});

test("AIAnalyticsService validates date ranges, preserves null/zero honestly, and keeps reportService compatibility", async () => {
  assert.equal(validateDateRange("2026-12-20", "2026-12-10").valid, false);
  assert.equal(validateDateRange("2026-12-10", "").valid, false);
  assert.equal(validateDateRange("2026-12-10", "2026-12-20").valid, true);

  assert.deepEqual(buildAnalyticsTimeParams({ days: 14 }).params, { days: 14 });
  assert.deepEqual(
    buildAnalyticsTimeParams({ days: 14, startDate: "2026-12-01", endDate: "2026-12-15" }).params,
    { start_date: "2026-12-01", end_date: "2026-12-15" }
  );

  const mockApi = createMockApi({
    [`GET ${API_ENDPOINTS.AI.ANALYTICS_HISTORY}`]: async (_url, config) => {
      return {
        data: {
          greenhouse_id: config.params.gh,
          zone_id: config.params.zone,
          period: "7 days",
          has_data: true,
          sensor_stats: {
            water_flow: { label: "Lưu lượng nước tưới", unit: "L/min", scope: "zone", min: 0, max: 0, avg: 0, p95: 0, count: 100 },
            soil_ph: { label: "Độ pH đất", unit: "pH", scope: "zone", min: null, max: null, avg: null, p95: null, count: 0 },
          },
          irrigation_events: 0,
          soil_moisture_improvement: null,
        },
      };
    },
    [`GET ${API_ENDPOINTS.AI.ANALYTICS_CORRELATION}`]: async (_url, config) => {
      assert.deepEqual(config.params, {
        gh: "gh02",
        zone: "z2",
        target_sensor: "soil_moisture",
        start_date: "2026-12-01",
        end_date: "2026-12-10",
      });
      return {
        data: {
          greenhouse_id: "gh02",
          zone_id: "z2",
          target_sensor: "soil_moisture",
          has_data: true,
          sample_buckets: 120,
          correlations: [
            { sensor_type: "temperature", r: -0.65, n_pairs: 120 },
            { sensor_type: "water_level", r: 0, n_pairs: 120 },
            { sensor_type: "soil_ec", r: null, n_pairs: 0 },
          ],
          explanation: "Nhiệt độ tăng làm giảm độ ẩm đất.",
        },
      };
    },
    [`GET ${API_ENDPOINTS.AI.ANALYTICS_FORECAST}`]: async (_url, config) => {
      assert.deepEqual(config.params, {
        gh: "gh01",
        zone: "z1",
        sensor_type: "soil_moisture",
        horizon_minutes: 180,
        lookback_hours: 6,
      });
      return {
        data: {
          greenhouse_id: "gh01",
          zone_id: "z1",
          sensor_type: "soil_moisture",
          has_data: false,
          current_value: null,
          trend_per_hour: null,
          hours_until_warning: null,
          hours_until_critical: null,
          observed_points: [],
          forecast_points: [],
          explanation: "Chưa đủ dữ liệu.",
        },
      };
    },
  });

  const svc = new AIAnalyticsService({ apiClient: mockApi });

  // Invalid date range must fail before API call
  const invalidHist = await svc.getHistoricalAnalysis({ startDate: "2026-12-20", endDate: "2026-12-01" });
  assert.equal(invalidHist.success, false);
  assert.equal(mockApi.calls.length, 0);

  // Backward-compatible reportService call signature
  const legacyHist = await svc.getHistoricalAnalysis({ period: "weekly", days: 7 });
  assert.equal(legacyHist.success, true);
  assert.equal(legacyHist.data.greenhouse_id, "gh01");
  assert.equal(legacyHist.data.zone_id, "z1");
  assert.equal(legacyHist.data.irrigation_events, 0);
  assert.equal(legacyHist.data.soil_moisture_improvement, null);
  assert.equal(legacyHist.data.sensor_stats.water_flow.avg, 0);
  assert.equal(legacyHist.data.sensor_stats.soil_ph.avg, null);
  assert.ok(typeof legacyHist.data.derivedText === "string");

  const corr = await svc.getCorrelationAnalysis({
    gh: "GH02",
    zone: "Z2",
    targetSensor: "soil_moisture",
    startDate: "2026-12-01",
    endDate: "2026-12-10",
  });
  assert.equal(corr.success, true);
  assert.equal(corr.data.correlations.find((c) => c.sensor_type === "water_level")?.r, 0);
  assert.equal(corr.data.correlations.find((c) => c.sensor_type === "water_level")?.scope, "greenhouse");
  assert.equal(corr.data.correlations.find((c) => c.sensor_type === "soil_ec")?.r, null);

  const fcst = await svc.getForecastAnalysis({ gh: "gh01", zone: "z1", sensorType: "soil_moisture" });
  assert.equal(fcst.success, true);
  assert.equal(fcst.data.has_data, false);
  assert.equal(fcst.data.current_value, null);
  assert.equal(fcst.data.hours_until_warning, null);

  const chartWrap = await svc.getAnalyticsChartData("prediction", { gh: "gh01", zone: "z1" });
  assert.equal(chartWrap.success, true);
  assert.equal(chartWrap.data.text, "Chưa đủ dữ liệu.");
});
