const crypto = require('crypto');
const express = require('express');
const User = require('../core/users/user.model');
const logger = require('../infrastructure/logging/logger');

const router = express.Router();
const OBJECT_ID_RE = /^[0-9a-fA-F]{24}$/;
const SECRET_HEADER = 'x-telegram-auth-secret';

const sha256 = (value) => crypto.createHash('sha256').update(value, 'utf8').digest();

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

module.exports = router;
