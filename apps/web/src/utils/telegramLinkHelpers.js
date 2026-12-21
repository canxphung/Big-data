// Hàm thuần xử lý tự liên kết Telegram (không import api/constants để chạy trực tiếp trong node --test).
import {
  TELEGRAM_RULE_OPTIONS,
  TELEGRAM_SEVERITY_OPTIONS,
} from "./telegramSettings.js";

const GREENHOUSE_ID_RE = /^gh[0-9]{2}$/;
const ALLOWED_SEVERITIES = new Set(TELEGRAM_SEVERITY_OPTIONS.map((item) => item.value));
const ALLOWED_RULES = new Set(TELEGRAM_RULE_OPTIONS.map((item) => item.value));
const BOT_USERNAME_RE = /^[A-Za-z0-9_]{3,64}$/;

export function parseGreenhouseInput(raw) {
  if (typeof raw !== "string") return { greenhouses: [], invalid: [] };
  const parts = raw
    .split(/[,\s]+/)
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean);
  const greenhouses = [];
  const invalid = [];
  const seen = new Set();
  for (const part of parts) {
    if (!GREENHOUSE_ID_RE.test(part)) {
      if (!invalid.includes(part)) invalid.push(part);
      continue;
    }
    if (!seen.has(part)) {
      seen.add(part);
      greenhouses.push(part);
    }
  }
  return { greenhouses, invalid };
}

export function normalizeTelegramLink(raw) {
  if (!raw || typeof raw !== "object") return null;
  const severities = Array.isArray(raw.severities)
    ? [...new Set(raw.severities.filter((item) => typeof item === "string" && ALLOWED_SEVERITIES.has(item)))]
    : TELEGRAM_SEVERITY_OPTIONS.map((item) => item.value);
  const rules = Array.isArray(raw.rules)
    ? [...new Set(raw.rules.filter((item) => typeof item === "string" && ALLOWED_RULES.has(item)))]
    : TELEGRAM_RULE_OPTIONS.map((item) => item.value);
  const greenhouses = Array.isArray(raw.greenhouses)
    ? [...new Set(raw.greenhouses.map((g) => String(g || "").trim().toLowerCase()).filter((g) => GREENHOUSE_ID_RE.test(g)))]
    : [];
  return {
    id: String(raw.id || ""),
    chatId: String(raw.chatId || ""),
    chatType: raw.chatType || "private",
    chatTitle: raw.chatTitle || "",
    telegramUserId: String(raw.telegramUserId || ""),
    telegramUsername: raw.telegramUsername || "",
    alertsEnabled: raw.alertsEnabled !== false,
    severities,
    rules,
    notifyResolved: raw.notifyResolved !== false,
    greenhouses,
    createdAt: raw.createdAt || null,
    updatedAt: raw.updatedAt || null,
  };
}

export function buildTelegramLinkPayload(link) {
  const clean = normalizeTelegramLink(link);
  if (!clean) {
    return {
      alertsEnabled: true,
      severities: TELEGRAM_SEVERITY_OPTIONS.map((item) => item.value),
      rules: TELEGRAM_RULE_OPTIONS.map((item) => item.value),
      notifyResolved: true,
      greenhouses: [],
    };
  }
  return {
    alertsEnabled: clean.alertsEnabled,
    severities: clean.severities,
    rules: clean.rules,
    notifyResolved: clean.notifyResolved,
    greenhouses: clean.greenhouses,
  };
}

export function buildTelegramDeepLink(botUsername, code) {
  const cleanBot = String(botUsername || "").trim().replace(/^@+/, "");
  const cleanCode = String(code || "").trim().toUpperCase().replace(/[^A-Z0-9]/g, "");
  if (!BOT_USERNAME_RE.test(cleanBot) || !cleanCode) return "";
  return `https://t.me/${cleanBot}?start=${encodeURIComponent(cleanCode)}`;
}

export function chatTypeLabel(chatType) {
  if (chatType === "group" || chatType === "supergroup") return "Nhóm";
  if (chatType === "channel") return "Kênh";
  return "Trò chuyện riêng";
}

export function formatCountdownSeconds(expiresAtIso, nowMs = Date.now()) {
  if (!expiresAtIso) return 0;
  const targetMs = new Date(expiresAtIso).getTime();
  if (!Number.isFinite(targetMs)) return 0;
  return Math.max(0, Math.ceil((targetMs - nowMs) / 1000));
}

export function formatMinutesSeconds(totalSeconds) {
  const sec = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}
