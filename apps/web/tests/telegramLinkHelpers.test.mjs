import test from "node:test";
import assert from "node:assert/strict";
import {
  buildTelegramDeepLink,
  buildTelegramLinkPayload,
  chatTypeLabel,
  deliveryErrorLabel,
  formatCountdownSeconds,
  formatMinutesSeconds,
  normalizeTelegramLink,
  parseGreenhouseInput,
} from "../src/utils/telegramLinkHelpers.js";

test("parseGreenhouseInput normalizes valid IDs and reports invalid tokens", () => {
  assert.deepEqual(parseGreenhouseInput("GH01, gh02  gh01 bad gh999"), {
    greenhouses: ["gh01", "gh02"],
    invalid: ["bad", "gh999"],
  });
  assert.deepEqual(parseGreenhouseInput(""), { greenhouses: [], invalid: [] });
});

test("normalizeTelegramLink and buildTelegramLinkPayload keep only allowed preference fields", () => {
  const link = normalizeTelegramLink({
    id: "abc",
    chatId: "-1001",
    chatType: "supergroup",
    chatTitle: "Ops",
    telegramUserId: "42",
    alertsEnabled: false,
    severities: ["critical", "bogus", "critical"],
    rules: ["leak", "nope"],
    notifyResolved: false,
    greenhouses: ["GH01", "bad", "gh01"],
  });
  assert.deepEqual(buildTelegramLinkPayload(link), {
    alertsEnabled: false,
    severities: ["critical"],
    rules: ["leak"],
    notifyResolved: false,
    greenhouses: ["gh01"],
  });
});

test("deep link, labels, and countdown formatters behave accurately", () => {
  assert.equal(
    buildTelegramDeepLink("@SmartWaterBot", "ab12-cd34"),
    "https://t.me/SmartWaterBot?start=AB12CD34"
  );
  assert.equal(buildTelegramDeepLink("bad!", "AB12"), "");
  assert.equal(chatTypeLabel("private"), "Trò chuyện riêng");
  assert.equal(chatTypeLabel("supergroup"), "Nhóm");
  assert.equal(formatCountdownSeconds("2026-12-21T10:01:05.000Z", Date.parse("2026-12-21T10:00:00.000Z")), 65);
  assert.equal(formatMinutesSeconds(65), "1:05");
  assert.equal(deliveryErrorLabel("bot_kicked"), "Bot đã bị xóa khỏi nhóm");
  assert.equal(deliveryErrorLabel("chat_not_found"), "Không tìm thấy chat");
  assert.equal(deliveryErrorLabel(""), "");
  const broken = normalizeTelegramLink({
    id: "x1",
    chatId: "-100999",
    deliveryError: "bot_kicked",
    deliveryErrorMessage: "Bot đã bị xóa khỏi nhóm hoặc không còn là thành viên.",
    deliveryErrorAt: "2026-12-21T10:00:00.000Z",
  });
  assert.equal(broken.deliveryError, "bot_kicked");
  assert.equal(broken.deliveryErrorAt, "2026-12-21T10:00:00.000Z");
});
