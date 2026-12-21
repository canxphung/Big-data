const express = require('express');
const { authenticate } = require('../infrastructure/middlewares/auth.middleware');
const telegramService = require('../core/telegram/telegram.service');
const logger = require('../infrastructure/logging/logger');

const router = express.Router();

function sendError(res, error, fallbackMessage) {
  const status = Number.isInteger(error && error.status) ? error.status : 500;
  if (status >= 500) {
    logger.error(fallbackMessage, { message: error && error.message });
    return res.status(500).json({ error: fallbackMessage });
  }
  return res.status(status).json({ error: error.message || fallbackMessage });
}

/**
 * @route GET /api/v1/users/me/telegram
 * @desc Lấy danh sách chat Telegram đã liên kết và trạng thái mã chờ kích hoạt của người dùng hiện tại.
 */
router.get('/', authenticate, async (req, res) => {
  res.set('Cache-Control', 'no-store');
  try {
    const overview = await telegramService.getUserTelegramOverview(req.user.id);
    return res.status(200).json(overview);
  } catch (error) {
    return sendError(res, error, 'Failed to fetch Telegram links');
  }
});

/**
 * @route POST /api/v1/users/me/telegram/link-code
 * @desc Tạo mã một lần (10 phút) để liên kết tài khoản Telegram cá nhân hoặc nhóm bằng /link <MÃ>.
 */
router.post('/link-code', authenticate, async (req, res) => {
  res.set('Cache-Control', 'no-store');
  try {
    const created = await telegramService.createLinkCodeForUser(req.user.id);
    return res.status(201).json(created);
  } catch (error) {
    return sendError(res, error, 'Failed to generate Telegram link code');
  }
});

/**
 * @route PUT /api/v1/users/me/telegram/links/:linkId
 * @desc Cập nhật bộ lọc cảnh báo riêng cho một chat Telegram của người dùng hiện tại.
 */
router.put('/links/:linkId', authenticate, async (req, res) => {
  res.set('Cache-Control', 'no-store');
  try {
    const updated = await telegramService.updateUserLinkPreferences(
      req.user.id,
      req.params.linkId,
      req.body
    );
    return res.status(200).json(updated);
  } catch (error) {
    return sendError(res, error, 'Failed to update Telegram link');
  }
});

/**
 * @route DELETE /api/v1/users/me/telegram/links/:linkId
 * @desc Hủy liên kết một chat Telegram của người dùng hiện tại.
 */
router.delete('/links/:linkId', authenticate, async (req, res) => {
  res.set('Cache-Control', 'no-store');
  try {
    const result = await telegramService.deleteUserLink(req.user.id, req.params.linkId);
    return res.status(200).json(result);
  } catch (error) {
    return sendError(res, error, 'Failed to unlink Telegram chat');
  }
});

module.exports = router;
