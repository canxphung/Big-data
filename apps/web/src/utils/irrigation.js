// Ngưỡng và hạn sử dụng số đo lấy từ catalog hoặc cờ của API.
export function usable(reading) {
  return Number.isFinite(reading?.value) && reading.is_stale === false && reading.quality === 'valid';
}

export function tankOf(house, latest) {
  return house.zones.map(z => latest[house.greenhouse_id + '/' + z.zone_id]?.readings?.water_level)
    .filter(Boolean).sort((a, b) => Date.parse(b.event_time) - Date.parse(a.event_time))[0];
}

export function waterAdvice(readings, sensors, alerts, pump) {
  const soil = readings?.soil_moisture;
  const level = readings?.water_level;
  const flow = readings?.water_flow;
  const soilRule = sensors.soil_moisture?.status_rule;
  const tankMin = sensors.water_level?.status_rule?.normal_min;
  const flowLimit = sensors.water_flow?.status_rule?.pump_off_leak_above;
  if (!usable(soil) || !Number.isFinite(soilRule?.normal_min)) return 'Chờ số đo độ ẩm đất mới và hợp lệ.';
  if ([soil, level, flow].some(r => r?.source === 'replay')) return 'Dữ liệu phát lại, chỉ dùng để phân tích.';
  if (soil.value >= soilRule.normal_min) return 'Đất chưa dưới ngưỡng thấp. Chưa cần tưới.';
  if (!usable(level) || !Number.isFinite(tankMin)) return 'Kiểm tra mực nước bồn trước khi tưới.';
  if (level.value < tankMin) return 'Tạm hoãn tưới. Bổ sung nước vào bồn.';
  if (!usable(flow) || !Number.isFinite(flowLimit)) return 'Kiểm tra cảm biến lưu lượng trước khi tưới.';
  if (!alerts || alerts.some(a => ['pump_no_flow', 'leak', 'device_silent', 'stuck_sensor', 'out_of_range'].includes(a.rule)))
    return 'Kiểm tra cảnh báo thiết bị trước khi tưới.';
  if (pump?.state === 'on' || flow.value > flowLimit) return 'Đang có nước chảy hoặc bơm đang bật. Theo dõi độ ẩm.';
  if (pump?.state !== 'off') return 'Chờ thiết bị xác nhận trạng thái bơm.';
  if (pump.control) return 'Đợi kết thúc quyền điều khiển hiện tại rồi kiểm tra lại.';
  const moisture = soil.value.toLocaleString('vi-VN', { maximumFractionDigits: 2 });
  return `Độ ẩm đất ${moisture}% dưới ngưỡng ${soilRule.normal_min}%. Bồn đủ nước và bơm đang tắt. Đề xuất tưới ngắn, sau đó đo lại độ ẩm.`;
}

// Cách zone được tưới, theo `mode` của GET …/pump (contract OpenAPI). null khi API chưa báo.
export function pumpModeText(pump) {
  if (pump?.mode === 'local') return 'Tự tưới tại chỗ: thiết bị tự bật, tắt bơm theo độ ẩm đất. Lệnh tay được ưu tiên; hết lệnh, thiết bị tự tưới tiếp.';
  if (pump?.mode === 'core') return 'Do core điều khiển: thiết bị không tự tưới, bơm chỉ chạy theo lệnh (tưới tự động, lịch tưới hoặc lệnh tay).';
  return null;
}

export function dryZones(houses, latest, sensors) {
  const rule = sensors.soil_moisture?.status_rule;
  const rows = [];
  let skipped = 0;
  for (const { greenhouse_id: gh, zones } of houses) {
    for (const { zone_id: zone, is_stale, paused } of zones) {
      const soil = latest[gh + '/' + zone]?.readings?.soil_moisture;
      if (paused || is_stale || !usable(soil) || soil.source === 'replay' || !Number.isFinite(rule?.normal_min)) {
        skipped++;
      } else if (soil.value < rule.normal_min) {
        rows.push({ gh, zone, value: soil.value, urgent: Number.isFinite(rule.critical_below) && soil.value < rule.critical_below });
      }
    }
  }
  return { rows: rows.sort((a, b) => a.value - b.value), skipped };
}
