import test from "node:test";
import assert from "node:assert/strict";
import {
  DEFAULT_TELEGRAM_SETTINGS,
  TELEGRAM_RULE_OPTIONS,
  TELEGRAM_SEVERITY_OPTIONS,
  buildTelegramBulkUpdates,
  canManageTelegram,
  describeTelegramTestTarget,
  formatMissingTelegramEnv,
  getTelegramTestTarget,
  normalizeTelegramSettings,
  shouldShowTelegramGlobalFilters,
  toggleTelegramListValue,
} from "../src/utils/telegramSettings.js";

test("normalizeTelegramSettings strips unexpected secrets and keeps empty filter lists", () => {
  const normalized = normalizeTelegramSettings({
    enabled: true,
    severities: [],
    rules: ["leak", "invalid_rule", "leak"],
    notify_resolved: false,
    token: "must-be-dropped",
    chat_id: "-1001",
    user_map: '{"1":"2"}',
  });
  assert.deepEqual(normalized, {
    enabled: true,
    severities: [],
    rules: ["leak"],
    notify_resolved: false,
  });
  assert.equal("token" in normalized, false);
  assert.equal("chat_id" in normalized, false);
});

test("buildTelegramBulkUpdates sends only the 4 allowed config paths", () => {
  const updates = buildTelegramBulkUpdates({
    enabled: false,
    severities: ["critical"],
    rules: ["pump_no_flow", "leak"],
    notify_resolved: true,
    auth_secret: "secret",
  });
  assert.deepEqual(updates.map((u) => u.path), [
    "notifications.telegram.enabled",
    "notifications.telegram.severities",
    "notifications.telegram.rules",
    "notifications.telegram.notify_resolved",
  ]);
  assert.equal(TELEGRAM_SEVERITY_OPTIONS.length, 2);
  assert.equal(TELEGRAM_RULE_OPTIONS.length, 6);
  assert.equal(DEFAULT_TELEGRAM_SETTINGS.enabled, false);
  assert.equal(DEFAULT_TELEGRAM_SETTINGS.notify_resolved, true);
});

test("canManageTelegram allows only admin and manager", () => {
  assert.equal(canManageTelegram((r) => r === "admin"), true);
  assert.equal(canManageTelegram((r) => r === "manager"), true);
  assert.equal(canManageTelegram((r) => r === "user"), false);
  assert.equal(canManageTelegram((r) => r === "customer"), false);
  assert.equal(canManageTelegram(null), false);
});

test("toggleTelegramListValue and formatMissingTelegramEnv work cleanly", () => {
  assert.deepEqual(toggleTelegramListValue(["leak"], "pump_no_flow"), ["leak", "pump_no_flow"]);
  assert.deepEqual(toggleTelegramListValue(["leak", "pump_no_flow"], "leak"), ["pump_no_flow"]);
  assert.match(formatMissingTelegramEnv(["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]), /TELEGRAM_BOT_TOKEN/);
  assert.equal(formatMissingTelegramEnv([]), "");
});

test("global filters only show when the ops chat (TELEGRAM_CHAT_ID) is configured", () => {
  assert.equal(shouldShowTelegramGlobalFilters(null), false);
  assert.equal(shouldShowTelegramGlobalFilters({ chat_id_configured: false }), false);
  assert.equal(shouldShowTelegramGlobalFilters({ chat_id_configured: true }), true);
});

test("test target prefers ops chat, falls back to the caller's linked chats", () => {
  assert.equal(getTelegramTestTarget(null), null);
  assert.equal(getTelegramTestTarget({ ready_to_send_test: false, test_target: "linked_chats" }), null);
  assert.equal(getTelegramTestTarget({ ready_to_send_test: true, test_target: "ops_chat" }), "ops_chat");
  assert.equal(getTelegramTestTarget({ ready_to_send_test: true, test_target: "linked_chats" }), "linked_chats");
  // Core cũ không trả test_target.
  assert.equal(getTelegramTestTarget({ ready_to_send_test: true, chat_id_configured: true }), "ops_chat");
  assert.equal(getTelegramTestTarget({ ready_to_send_test: true, test_target: "weird" }), null);

  assert.match(describeTelegramTestTarget({ ready_to_send_test: true, test_target: "linked_chats" }), /bạn đã liên kết/);
  assert.match(describeTelegramTestTarget({ ready_to_send_test: true, test_target: "ops_chat" }), /TELEGRAM_CHAT_ID/);
  assert.equal(describeTelegramTestTarget({ ready_to_send_test: false }), "");
});
