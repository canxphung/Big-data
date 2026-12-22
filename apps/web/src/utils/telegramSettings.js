// Hàm thuần xử lý cấu hình thông báo Telegram (dùng chung cho ConfigDevice.jsx và test node --test).
export const TELEGRAM_CONFIG_PATH = "notifications.telegram";

export const TELEGRAM_SEVERITY_OPTIONS = [
  { value: "warning", label: "Cảnh báo (warning)" },
  { value: "critical", label: "Nghiêm trọng (critical)" },
];

export const TELEGRAM_RULE_OPTIONS = [
  { value: "threshold", label: "Vượt ngưỡng" },
  { value: "out_of_range", label: "Ngoài dải đo" },
  { value: "stuck_sensor", label: "Cảm biến bị kẹt" },
  { value: "device_silent", label: "Mất tín hiệu" },
  { value: "pump_no_flow", label: "Bơm không có nước" },
  { value: "leak", label: "Rò rỉ nước" },
];

const ALLOWED_SEVERITIES = new Set(TELEGRAM_SEVERITY_OPTIONS.map((item) => item.value));
const ALLOWED_RULES = new Set(TELEGRAM_RULE_OPTIONS.map((item) => item.value));

export const DEFAULT_TELEGRAM_SETTINGS = {
  enabled: false,
  severities: TELEGRAM_SEVERITY_OPTIONS.map((item) => item.value),
  rules: TELEGRAM_RULE_OPTIONS.map((item) => item.value),
  notify_resolved: true,
};

function sanitizeEnumArray(input, allowedSet, fallback) {
  if (!Array.isArray(input)) {
    return [...fallback];
  }
  const seen = new Set();
  const out = [];
  for (const item of input) {
    if (typeof item === "string" && allowedSet.has(item) && !seen.has(item)) {
      seen.add(item);
      out.push(item);
    }
  }
  return out;
}

export function normalizeTelegramSettings(raw) {
  if (!raw || typeof raw !== "object") {
    return {
      enabled: DEFAULT_TELEGRAM_SETTINGS.enabled,
      severities: [...DEFAULT_TELEGRAM_SETTINGS.severities],
      rules: [...DEFAULT_TELEGRAM_SETTINGS.rules],
      notify_resolved: DEFAULT_TELEGRAM_SETTINGS.notify_resolved,
    };
  }
  return {
    enabled: raw.enabled === true,
    severities: sanitizeEnumArray(raw.severities, ALLOWED_SEVERITIES, DEFAULT_TELEGRAM_SETTINGS.severities),
    rules: sanitizeEnumArray(raw.rules, ALLOWED_RULES, DEFAULT_TELEGRAM_SETTINGS.rules),
    notify_resolved: typeof raw.notify_resolved === "boolean"
      ? raw.notify_resolved
      : DEFAULT_TELEGRAM_SETTINGS.notify_resolved,
  };
}

export function buildTelegramBulkUpdates(settings) {
  const clean = normalizeTelegramSettings(settings);
  return [
    { path: `${TELEGRAM_CONFIG_PATH}.enabled`, value: clean.enabled },
    { path: `${TELEGRAM_CONFIG_PATH}.severities`, value: clean.severities },
    { path: `${TELEGRAM_CONFIG_PATH}.rules`, value: clean.rules },
    { path: `${TELEGRAM_CONFIG_PATH}.notify_resolved`, value: clean.notify_resolved },
  ];
}

export function toggleTelegramListValue(list, value) {
  const current = Array.isArray(list) ? list : [];
  if (current.includes(value)) {
    return current.filter((item) => item !== value);
  }
  return [...current, value];
}

export function canManageTelegram(hasRole) {
  if (typeof hasRole !== "function") return false;
  return Boolean(hasRole("admin") || hasRole("manager"));
}

const MISSING_ENV_LABELS = {
  TELEGRAM_BOT_TOKEN: "Bot token (TELEGRAM_BOT_TOKEN)",
  TELEGRAM_CHAT_ID: "Chat vận hành (TELEGRAM_CHAT_ID)",
  TELEGRAM_USER_MAP: "Ánh xạ người dùng (TELEGRAM_USER_MAP)",
  TELEGRAM_AUTH_SECRET: "Khóa xác thực nội bộ (TELEGRAM_AUTH_SECRET)",
};

export function formatMissingTelegramEnv(missing) {
  if (!Array.isArray(missing) || missing.length === 0) return "";
  return missing.map((key) => MISSING_ENV_LABELS[key] || key).join(", ");
}

// Bộ lọc chung (mức độ, luật, báo phục hồi) chỉ áp cho nhóm vận hành TELEGRAM_CHAT_ID.
// Chat tự liên kết dùng bộ lọc riêng ở trang Hồ sơ, nên không có nhóm vận hành thì ẩn bộ lọc chung.
export function shouldShowTelegramGlobalFilters(status) {
  return Boolean(status && status.chat_id_configured === true);
}

// Nơi nhận tin "Gửi thử": "ops_chat" (nhóm vận hành), "linked_chats" (chat của chính người bấm) hoặc null.
export function getTelegramTestTarget(status) {
  if (!status || !status.ready_to_send_test) return null;
  if (status.test_target === "ops_chat" || status.test_target === "linked_chats") {
    return status.test_target;
  }
  // Core cũ chưa trả test_target: khi đó chỉ gửi thử được tới nhóm vận hành.
  return status.chat_id_configured ? "ops_chat" : null;
}

const TEST_TARGET_HINTS = {
  ops_chat: "Tin thử gửi tới nhóm vận hành (TELEGRAM_CHAT_ID).",
  linked_chats: "Tin thử gửi tới các chat Telegram bạn đã liên kết ở trang Hồ sơ.",
};

export function describeTelegramTestTarget(status) {
  const target = getTelegramTestTarget(status);
  return target ? TEST_TARGET_HINTS[target] : "";
}
