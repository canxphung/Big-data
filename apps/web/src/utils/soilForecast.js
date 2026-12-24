// B3 trained in Spark. Only complete historical bins enter the tree ensemble.
// The +30 min target is the end of the predicted five-minute bin.
export const BIN_MS = 300000;
const HORIZON_MS = 30 * 60000;
const MIN_COVERAGE = 0.8;

export function forecastEnd(serverTime) {
  // Allow Q2 to finish writing the last few seconds to Cassandra.
  return Math.floor((Date.parse(serverTime) - 30000) / BIN_MS) * BIN_MS;
}

export function predictMoisture(model, inputs) {
  const features = model.features.map(name => inputs[name]);
  if (!features.every(Number.isFinite)) return null;
  let delta = 0;
  for (const [weight, root] of model.trees) {
    let node = root;
    while (Array.isArray(node)) {
      const [index, threshold, left, right] = node;
      node = features[index] <= threshold ? left : right;
    }
    delta += weight * node;
  }
  const value = inputs.soil_moisture + delta;
  return Number.isFinite(value) && value >= 0 && value <= 100 ? value : null;
}

function binsOf(items, from, to, sensor, threshold) {
  const bins = Array.from({ length: (to - from) / BIN_MS }, () => ({ n: 0, sum: 0, on: 0 }));
  const seen = new Set();
  for (const row of items) {
    const index = Math.floor((Date.parse(row.event_time) - from) / BIN_MS);
    const bin = bins[index];
    if (!bin || row.quality !== 'valid' || !Number.isFinite(row.value)) continue;
    if (row.source !== 'simulator') return null;
    if (seen.has(row.message_id) || !row.message_id) continue;
    seen.add(row.message_id);
    if (row.value < sensor.valid_range.min || row.value > sensor.valid_range.max) continue;
    bin.n++;
    bin.sum += row.value;
    if (row.value >= threshold) bin.on++;
  }
  const expected = BIN_MS / (sensor.period_s * 1000);
  if (!Number.isFinite(expected) || bins.some(b => !b.n || b.n < MIN_COVERAGE * expected)) return null;
  return bins.map(b => ({ ...b, mean: Math.round(b.sum / b.n * 1e6) / 1e6 }));
}

// Mirrors bin_stats, features_5m and build_examples in train_soil_moisture.py.
// No imputation in the UI. A gap must not move a lag or turn into a made-up reading.
export function buildInputs(bins, model, end) {
  const soil = bins.soil_moisture.map(b => b.mean);
  const flow = bins.water_flow;
  const pump = flow.slice(-6);
  const on = pump.reduce((sum, b) => sum + b.on, 0);
  const total = pump.reduce((sum, b) => sum + b.n, 0);
  let minutesSince = model.lookback / 60;
  flow.forEach((b, index) => {
    if (b.on / b.n >= model.irrigating) minutesSince = (flow.length - index - 1) * 5;
  });
  const [hour, minute] = new Intl.DateTimeFormat('en-GB', {
    timeZone: model.timezone, hourCycle: 'h23', hour: '2-digit', minute: '2-digit',
  }).format(end).split(':').map(Number);
  const [hourSin, hourCos] = model.clock[(hour * 60 + minute) / 5];
  return {
    soil_moisture: soil.at(-1), soil_moisture_lag_5m: soil.at(-2),
    soil_moisture_lag_15m: soil.at(-4), soil_moisture_lag_30m: soil.at(-7),
    soil_moisture_delta_30m: soil.at(-1) - soil.at(-7),
    ...Object.fromEntries(model.context.map(name => [name, bins[name].at(-1).mean])),
    hour_sin: hourSin, hour_cos: hourCos,
    pump_fraction_5m: flow.at(-1).on / flow.at(-1).n,
    pump_fraction_30m: on / total, minutes_since_irrigation: minutesSince,
  };
}

export async function zoneForecast({ gh, zone, end, catalog, signal }, model, read) {
  const sensors = Object.fromEntries(catalog.sensors.map(sensor => [sensor.sensor_type, sensor]));
  if (catalog.catalog_version !== model.catalog || catalog.topology.timezone !== model.timezone
    || model.bin * 1000 !== BIN_MS || model.horizon * 1000 !== HORIZON_MS
    || model.lookback !== 2100 || sensors.water_flow?.status_rule?.pump_on_no_flow_below !== model.flowThreshold
    || !model.trees.length) return { status: 'incompatible' };

  const names = ['soil_moisture', 'water_flow', ...model.context];
  const pairs = await Promise.all(names.map(async sensorType => {
    const from = end - (model.context.includes(sensorType) ? BIN_MS : model.lookback * 1000);
    const { items, truncated } = await read({
      gh, zone, sensorType, from: new Date(from), to: new Date(end), maxPoints: 2000, signal,
    });
    return [sensorType, truncated ? null : binsOf(items, from, end, sensors[sensorType], model.flowThreshold)];
  }));
  const missing = pairs.filter(([, bins]) => !bins).map(([name]) => sensors[name].label);
  if (missing.length) return { status: 'insufficient', missing };
  const bins = Object.fromEntries(pairs);
  const inputs = buildInputs(bins, model, end);
  const predicted = predictMoisture(model, inputs);
  if (predicted === null) return { status: 'invalid' };
  return {
    status: 'ok', end, target: end + HORIZON_MS, predicted,
    history: bins.soil_moisture.map(b => b.mean), version: model.version,
    days: model.days, rows: model.rows.test, rmse: model.testRmse, pumpTest: model.pumpTest,
  };
}
