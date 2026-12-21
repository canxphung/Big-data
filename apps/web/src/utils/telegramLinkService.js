// Gọi API tự liên kết Telegram cá nhân/nhóm cho trang /profile.
import api from "./api.js";
import { API_ENDPOINTS, ERROR_MESSAGES } from "./constants.js";
import {
  buildTelegramDeepLink,
  buildTelegramLinkPayload,
  chatTypeLabel,
  formatCountdownSeconds,
  formatMinutesSeconds,
  normalizeTelegramLink,
  parseGreenhouseInput,
} from "./telegramLinkHelpers.js";

export {
  buildTelegramDeepLink,
  buildTelegramLinkPayload,
  chatTypeLabel,
  formatCountdownSeconds,
  formatMinutesSeconds,
  normalizeTelegramLink,
  parseGreenhouseInput,
};

export async function getMyTelegramLinks() {
  try {
    const response = await api.get(API_ENDPOINTS.USERS.TELEGRAM);
    const data = response.data || {};
    return {
      success: true,
      data: {
        links: Array.isArray(data.links) ? data.links.map(normalizeTelegramLink).filter(Boolean) : [],
        pendingCodeExpiresAt: data.pendingCodeExpiresAt || null,
        botUsername: data.botUsername || "",
      },
    };
  } catch (error) {
    return {
      success: false,
      error: error.message || ERROR_MESSAGES.SERVER_ERROR,
    };
  }
}

export async function createTelegramLinkCode() {
  try {
    const response = await api.post(API_ENDPOINTS.USERS.TELEGRAM_LINK_CODE, {});
    return { success: true, data: response.data };
  } catch (error) {
    return {
      success: false,
      error: error.message || ERROR_MESSAGES.SERVER_ERROR,
    };
  }
}

export async function updateMyTelegramLink(linkId, payload) {
  try {
    const body = buildTelegramLinkPayload(payload);
    const response = await api.put(API_ENDPOINTS.USERS.TELEGRAM_LINK_BY_ID(linkId), body);
    return { success: true, data: normalizeTelegramLink(response.data) };
  } catch (error) {
    return {
      success: false,
      error: error.message || ERROR_MESSAGES.SERVER_ERROR,
    };
  }
}

export async function deleteMyTelegramLink(linkId) {
  try {
    const response = await api.delete(API_ENDPOINTS.USERS.TELEGRAM_LINK_BY_ID(linkId));
    return { success: true, data: response.data };
  } catch (error) {
    return {
      success: false,
      error: error.message || ERROR_MESSAGES.SERVER_ERROR,
    };
  }
}
