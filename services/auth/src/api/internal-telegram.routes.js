const crypto = require('crypto');
const express = require('express');
const User = require('../core/users/user.model');
const telegramService = require('../core/telegram/telegram.service');
const logger = require('../infrastructure/logging/logger');

const router = express.Router();
const OBJECT_ID_RE = /^[0-9a-fA-F]{24}$/;
const SECRET_HEADER = 'x-telegram-auth-secret';

const sha256 = (value) => crypto.createHash('sha256').update(value, 'utf8').digest();

// app.js gắn router này trước express.json() toàn cục để tránh CORS/rate-limit trình duyệt.
router.use(express.json({ limit: '64kb' }));

const verifyInternalSecret = (req, res, next) => {
  res.set('Cache-Control', 'no-store');

  if (req.get('x-gateway-service')) {
    return res.status(403).json({ error: 'Forbidden' });
  }

  const expected = process.env.TELEGRAM_AUTH_SECRET || '';
  if (!expected.trim()) {
    return res.status(503).json({ error: 'Internal lookup is not configured' });
  }

  const provided = req.get(SECRET_HEADER);
  if (typeof provided !== 'string' || !provided) {
    return res.status(401).json({ error: 'Unauthorized' });
  }

  if (!crypto.timingSafeEqual(sha256(expected), sha256(provided))) {
    return res.status(401).json({ error: 'Unauthorized' });
  }

  return next();
};

/**
 * @route GET /internal/telegram/users/:id
 * @desc Tra cứu nội bộ trạng thái hoạt động và vai trò hiện tại cho bot Telegram.
 * Không gắn dưới /api/v1 nên API gateway không công khai route này.
 * Chỉ trả { isActive, role }.
 */
router.get('/users/:id', verifyInternalSecret, async (req, res) => {
  const userId = req.params.id;
  if (!OBJECT_ID_RE.test(userId)) {
    return res.status(404).json({ error: 'User not found' });
  }

  try {
    const user = await User.findById(userId)
      .select({ isActive: 1, role: 1, _id: 0 })
      .lean();

    if (!user) {
      return res.status(404).json({ error: 'User not found' });
    }

    return res.status(200).json({
      isActive: Boolean(user.isActive),
      role: typeof user.role === 'string' ? user.role : null
    });
  } catch (error) {
    logger.error('Internal Telegram user lookup failed', { message: error.message });
    return res.status(500).json({ error: 'Failed to lookup user' });
  }
});

/**
 * @route GET /internal/telegram/users/:id/chats
 * @desc Danh sách chatId mà tài khoản này đã liên kết (cho nút "Gửi thử" của quản trị viên).
 * 404 khi không có tài khoản, 403 khi tài khoản đã bị khóa.
 */
router.get('/users/:id/chats', verifyInternalSecret, async (req, res) => {
  const userId = req.params.id;
  if (!OBJECT_ID_RE.test(userId)) {
    return res.status(404).json({ error: 'User not found' });
  }

  try {
    const chatIds = await telegramService.listUserChatIds(userId);
    return res.status(200).json({ chatIds });
  } catch (error) {
    if (error && (error.status === 403 || error.status === 404)) {
      return res.status(error.status).json({ error: error.message });
    }
    logger.error('Internal Telegram user chats lookup failed', { message: error.message });
    return res.status(500).json({ error: 'Failed to list user Telegram chats' });
  }
});

/**
 * @route POST /internal/telegram/link/consume
 * @desc Xác thực và tiêu thụ mã một lần để gắn (telegramUserId, chatId) với tài khoản ứng dụng.
 */
router.post('/link/consume', verifyInternalSecret, async (req, res) => {
  try {
    const body = req.body || {};
    const result = await telegramService.consumeLinkCode({
      code: body.code,
      telegramUserId: body.telegramUserId,
      chatId: body.chatId,
      chatType: body.chatType,
      chatTitle: body.chatTitle,
      telegramUsername: body.telegramUsername
    });
    if (!result.ok) {
      return res.status(result.status).json({ error: result.error });
    }
    return res.status(200).json(result.data);
  } catch (error) {
    logger.error('Internal Telegram link consume failed', { message: error.message });
    return res.status(500).json({ error: 'Failed to consume link code' });
  }
});

/**
 * @route POST /internal/telegram/unlink
 * @desc Hủy liên kết chat hiện tại theo (telegramUserId, chatId).
 */
router.post('/unlink', verifyInternalSecret, async (req, res) => {
  try {
    const body = req.body || {};
    const result = await telegramService.unlinkByTelegramIdentity({
      telegramUserId: body.telegramUserId,
      chatId: body.chatId
    });
    if (!result.ok) {
      return res.status(result.status).json({ error: result.error });
    }
    return res.status(200).json(result.data);
  } catch (error) {
    logger.error('Internal Telegram unlink failed', { message: error.message });
    return res.status(500).json({ error: 'Failed to unlink Telegram chat' });
  }
});

/**
 * @route GET /internal/telegram/resolve
 * @desc Kiểm tra liên kết (chatId, telegramUserId) và trả trạng thái/vai trò hiện tại từ DB.
 */
router.get('/resolve', verifyInternalSecret, async (req, res) => {
  try {
    const result = await telegramService.resolveTelegramBinding({
      chatId: req.query.chatId,
      telegramUserId: req.query.telegramUserId
    });
    return res.status(200).json(result);
  } catch (error) {
    logger.error('Internal Telegram binding resolve failed', { message: error.message });
    return res.status(500).json({ error: 'Failed to resolve Telegram binding' });
  }
});

/**
 * @route GET /internal/telegram/targets
 * @desc Danh sách các chat đang bật cảnh báo thuộc tài khoản còn hoạt động.
 */
router.get('/targets', verifyInternalSecret, async (_req, res) => {
  try {
    const targets = await telegramService.listActiveAlertTargets();
    return res.status(200).json({ targets });
  } catch (error) {
    logger.error('Internal Telegram targets lookup failed', { message: error.message });
    return res.status(500).json({ error: 'Failed to list Telegram targets' });
  }
});

/**
 * @route GET /internal/telegram/chats
 * @desc Danh sách chatId đang có ít nhất một liên kết (không chứa thông tin cá nhân).
 */
router.get('/chats', verifyInternalSecret, async (_req, res) => {
  try {
    const chatIds = await telegramService.listLinkedChatIds();
    return res.status(200).json({ chatIds });
  } catch (error) {
    logger.error('Internal Telegram linked chats lookup failed', { message: error.message });
    return res.status(500).json({ error: 'Failed to list linked Telegram chats' });
  }
});

/**
 * @route POST /internal/telegram/chat/migrate
 * @desc Cập nhật chatId khi Telegram nâng nhóm thường lên supergroup (migrate_to_chat_id).
 */
router.post('/chat/migrate', verifyInternalSecret, async (req, res) => {
  try {
    const body = req.body || {};
    const result = await telegramService.migrateChatId({
      oldChatId: body.oldChatId,
      newChatId: body.newChatId
    });
    if (!result.ok) {
      return res.status(result.status).json({ error: result.error });
    }
    return res.status(200).json(result.data);
  } catch (error) {
    logger.error('Internal Telegram chat migration failed', { message: error.message });
    return res.status(500).json({ error: 'Failed to migrate Telegram chat' });
  }
});

/**
 * @route POST /internal/telegram/chat/delivery-error
 * @desc Đánh dấu liên kết chat bị lỗi gửi riêng (ví dụ bot bị xóa khỏi nhóm, người dùng chặn bot)
 * để ngừng gửi cảnh báo tới chat đó và hiển thị trạng thái trên trang /profile.
 */
router.post('/chat/delivery-error', verifyInternalSecret, async (req, res) => {
  try {
    const body = req.body || {};
    const result = await telegramService.markChatDeliveryError({
      chatId: body.chatId,
      errorCode: body.errorCode,
      errorMessage: body.errorMessage
    });
    if (!result.ok) {
      return res.status(result.status).json({ error: result.error });
    }
    return res.status(200).json(result.data);
  } catch (error) {
    logger.error('Internal Telegram chat delivery error mark failed', { message: error.message });
    return res.status(500).json({ error: 'Failed to mark Telegram delivery error' });
  }
});

/**
 * @route GET /internal/telegram/stats
 * @desc Số lượng thống kê tổng hợp (không chứa chatId, telegramUserId hay thông tin cá nhân).
 */
router.get('/stats', verifyInternalSecret, async (_req, res) => {
  try {
    const stats = await telegramService.getLinkStats();
    return res.status(200).json(stats);
  } catch (error) {
    logger.error('Internal Telegram stats lookup failed', { message: error.message });
    return res.status(500).json({ error: 'Failed to fetch Telegram stats' });
  }
});

module.exports = router;
