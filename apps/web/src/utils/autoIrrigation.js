// Ngưỡng độ ẩm đất của tưới tự động: kiểm giống backend (core-operations decision_maker.validate_auto_config)
// để báo lỗi ngay trong hộp thoại thay vì chờ server trả 400.

export const MOISTURE_KEYS = ['critical', 'low', 'optimal'];
export const MOISTURE_LABELS = { critical: 'Nguy cấp', low: 'Thấp', optimal: 'Tối ưu' };

// Bản nháp cho ô nhập: giữ chuỗi để xóa trắng một ô không biến thành NaN.
export function thresholdDraft(thresholds) {
  return Object.fromEntries(MOISTURE_KEYS.map((key) => [key, String(thresholds?.[key] ?? '')]));
}

// Trả { value } (số) nếu hợp lệ, ngược lại { error } để hiện cho người dùng.
export function parseMoistureThresholds(draft) {
  const value = {};
  for (const key of MOISTURE_KEYS) {
    const raw = draft?.[key];
    const text = typeof raw === 'string' ? raw.trim() : raw;
    const number = typeof text === 'number' || (typeof text === 'string' && text !== '') ? Number(text) : NaN;
    if (!Number.isFinite(number) || number < 0 || number > 100) {
      return { error: `Ngưỡng ${MOISTURE_LABELS[key]} phải là số từ 0 đến 100.` };
    }
    value[key] = number;
  }
  if (!(value.critical < value.low && value.low < value.optimal)) {
    return { error: 'Ngưỡng phải theo thứ tự Nguy cấp < Thấp < Tối ưu.' };
  }
  return { value };
}
