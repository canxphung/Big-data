const crypto = require('crypto');
const {
  TelegramLink,
  TelegramLinkCode,
  TelegramIdentity,
  ALERT_SEVERITIES,
  ALERT_RULES,
  CHAT_TYPES,
  DELIVERY_ERROR_CODES,
  TELEGRAM_USER_ID_RE,
  CHAT_ID_RE,
  GREENHOUSE_ID_RE,
  OBJECT_ID_RE,
  LINK_CODE_ALPHABET,
  LINK_CODE_LENGTH,
  LINK_CODE_TTL_SECONDS
} = require('./telegram.models');
const User = require('../users/user.model');

const SEVERITY_SET = new Set(ALERT_SEVERITIES);
const RULE_SET = new Set(ALERT_RULES);
const CHAT_TYPE_SET = new Set(CHAT_TYPES);
const DELIVERY_ERROR_CODE_SET = new Set(DELIVERY_ERROR_CODES.filter(Boolean));

function getBotUsername() {
  const raw = String(process.env.TELEGRAM_BOT_USERNAME || '').trim().replace(/^@+/, '');
  return /^[A-Za-z0-9_]{3,64}$/.test(raw) ? raw : '';
}

function normalizeLinkCode(raw) {
  if (typeof raw !== 'string') return '';
  return raw.toUpperCase().replace(/[^A-Z0-9]/g, '');
}

function hashLinkCode(code) {
  return crypto.createHash('sha256').update(code, 'utf8').digest('hex');
}

function generateLinkCode() {
  const bytes = crypto.randomBytes(LINK_CODE_LENGTH);
  let out = '';
  for (let i = 0; i < LINK_CODE_LENGTH; i += 1) {
    out += LINK_CODE_ALPHABET[bytes[i] % LINK_CODE_ALPHABET.length];
  }
  return out;
}

function sanitizeText(value, maxLen) {
  if (typeof value !== 'string') return '';
  return value.replace(/[\r\n\t]+/g, ' ').trim().slice(0, maxLen);
}

function serializeLink(doc) {
  if (!doc) return null;
  return {
    id: String(doc._id),
    chatId: String(doc.chatId),
    chatType: doc.chatType || 'private',
    chatTitle: doc.chatTitle || '',
    telegramUserId: String(doc.telegramUserId),
    telegramUsername: doc.telegramUsername || '',
    alertsEnabled: doc.alertsEnabled !== false,
    severities: Array.isArray(doc.severities) ? [...doc.severities] : [...ALERT_SEVERITIES],
    rules: Array.isArray(doc.rules) ? [...doc.rules] : [...ALERT_RULES],
    notifyResolved: doc.notifyResolved !== false,
    greenhouses: Array.isArray(doc.greenhouses) ? [...doc.greenhouses] : [],
    deliveryError: typeof doc.deliveryError === 'string' ? doc.deliveryError : '',
    deliveryErrorMessage: typeof doc.deliveryErrorMessage === 'string' ? doc.deliveryErrorMessage : '',
    deliveryErrorAt: doc.deliveryErrorAt ? new Date(doc.deliveryErrorAt).toISOString() : null,
    createdAt: doc.createdAt ? new Date(doc.createdAt).toISOString() : null,
    updatedAt: doc.updatedAt ? new Date(doc.updatedAt).toISOString() : null
  };
}

function validateEnumArray(value, allowedSet, fieldName) {
  if (!Array.isArray(value)) {
    const err = new Error(`${fieldName} must be an array`);
    err.status = 400;
    throw err;
  }
  const seen = new Set();
  const out = [];
  for (const item of value) {
    if (typeof item !== 'string' || !allowedSet.has(item)) {
      const err = new Error(`Invalid value in ${fieldName}`);
      err.status = 400;
      throw err;
    }
    if (!seen.has(item)) {
      seen.add(item);
      out.push(item);
    }
  }
  return out;
}

function validateGreenhouseArray(value) {
  if (!Array.isArray(value)) {
    const err = new Error('greenhouses must be an array');
    err.status = 400;
    throw err;
  }
  const seen = new Set();
  const out = [];
  for (const item of value) {
    const norm = typeof item === 'string' ? item.trim().toLowerCase() : '';
    if (!GREENHOUSE_ID_RE.test(norm)) {
      const err = new Error('Invalid greenhouse ID; expected format gh01');
      err.status = 400;
      throw err;
    }
    if (!seen.has(norm)) {
      seen.add(norm);
      out.push(norm);
    }
  }
  return out;
}

function validateLinkPreferences(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    const err = new Error('Invalid request body');
    err.status = 400;
    throw err;
  }
  const allowed = new Set(['alertsEnabled', 'severities', 'rules', 'notifyResolved', 'greenhouses']);
  const patch = {};
  for (const key of Object.keys(body)) {
    if (!allowed.has(key)) {
      const err = new Error(`Field '${key}' is not allowed`);
      err.status = 400;
      throw err;
    }
  }
  if ('alertsEnabled' in body) {
    if (typeof body.alertsEnabled !== 'boolean') {
      const err = new Error('alertsEnabled must be a boolean');
      err.status = 400;
      throw err;
    }
    patch.alertsEnabled = body.alertsEnabled;
  }
  if ('notifyResolved' in body) {
    if (typeof body.notifyResolved !== 'boolean') {
      const err = new Error('notifyResolved must be a boolean');
      err.status = 400;
      throw err;
    }
    patch.notifyResolved = body.notifyResolved;
  }
  if ('severities' in body) {
    patch.severities = validateEnumArray(body.severities, SEVERITY_SET, 'severities');
  }
  if ('rules' in body) {
    patch.rules = validateEnumArray(body.rules, RULE_SET, 'rules');
  }
  if ('greenhouses' in body) {
    patch.greenhouses = validateGreenhouseArray(body.greenhouses);
  }
  return patch;
}

async function assertActiveUser(userId) {
  if (!OBJECT_ID_RE.test(String(userId || ''))) {
    const err = new Error('User not found');
    err.status = 404;
    throw err;
  }
  const user = await User.findById(userId)
    .select({ isActive: 1, role: 1 })
    .lean();
  if (!user) {
    const err = new Error('User not found');
    err.status = 404;
    throw err;
  }
  if (!user.isActive) {
    const err = new Error('Account is inactive');
    err.status = 403;
    throw err;
  }
  return user;
}

async function getUserTelegramOverview(userId) {
  await assertActiveUser(userId);
  const now = new Date();
  const [links, pendingCode] = await Promise.all([
    TelegramLink.find({ userId }).sort({ createdAt: 1 }).lean(),
    TelegramLinkCode.findOne({ userId, usedAt: null, expiresAt: { $gt: now } })
      .sort({ createdAt: -1 })
      .select({ expiresAt: 1, _id: 0 })
      .lean()
  ]);
  return {
    links: links.map(serializeLink),
    pendingCodeExpiresAt: pendingCode && pendingCode.expiresAt
      ? new Date(pendingCode.expiresAt).toISOString()
      : null,
    botUsername: getBotUsername(),
    availableSeverities: [...ALERT_SEVERITIES],
    availableRules: [...ALERT_RULES]
  };
}

async function createLinkCodeForUser(userId) {
  await assertActiveUser(userId);
  const now = new Date();
  const expiresAt = new Date(now.getTime() + LINK_CODE_TTL_SECONDS * 1000);
  const code = generateLinkCode();
  const codeHash = hashLinkCode(code);

  await TelegramLinkCode.deleteMany({ userId, usedAt: null });
  await TelegramLinkCode.create({
    userId,
    codeHash,
    expiresAt,
    usedAt: null
  });

  return {
    code,
    expiresAt: expiresAt.toISOString(),
    ttlSeconds: LINK_CODE_TTL_SECONDS,
    botUsername: getBotUsername()
  };
}

async function updateUserLinkPreferences(userId, linkId, body) {
  await assertActiveUser(userId);
  if (!OBJECT_ID_RE.test(String(linkId || ''))) {
    const err = new Error('Telegram link not found');
    err.status = 404;
    throw err;
  }
  const patch = validateLinkPreferences(body);
  if (patch.alertsEnabled === true) {
    patch.deliveryError = '';
    patch.deliveryErrorMessage = '';
    patch.deliveryErrorAt = null;
  }
  if (Object.keys(patch).length === 0) {
    const existing = await TelegramLink.findOne({ _id: linkId, userId }).lean();
    if (!existing) {
      const err = new Error('Telegram link not found');
      err.status = 404;
      throw err;
    }
    return serializeLink(existing);
  }
  const updated = await TelegramLink.findOneAndUpdate(
    { _id: linkId, userId },
    { $set: patch },
    { new: true, runValidators: true }
  ).lean();
  if (!updated) {
    const err = new Error('Telegram link not found');
    err.status = 404;
    throw err;
  }
  return serializeLink(updated);
}

async function releaseIdentityIfUnused(telegramUserId, userId) {
  if (!telegramUserId) return;
  const stillLinked = await TelegramLink.findOne({ telegramUserId })
    .select({ _id: 1 })
    .lean();
  if (!stillLinked) {
    const filter = userId ? { telegramUserId, userId } : { telegramUserId };
    await TelegramIdentity.deleteOne(filter);
  }
}

async function deleteUserLink(userId, linkId) {
  await assertActiveUser(userId);
  if (!OBJECT_ID_RE.test(String(linkId || ''))) {
    const err = new Error('Telegram link not found');
    err.status = 404;
    throw err;
  }
  const deleted = await TelegramLink.findOneAndDelete({ _id: linkId, userId }).lean();
  if (!deleted) {
    const err = new Error('Telegram link not found');
    err.status = 404;
    throw err;
  }
  await releaseIdentityIfUnused(deleted.telegramUserId, deleted.userId || userId);
  return { success: true, id: String(deleted._id) };
}

async function consumeLinkCode({ code, telegramUserId, chatId, chatType, chatTitle, telegramUsername }) {
  const normalizedCode = normalizeLinkCode(code);
  const tgUserId = typeof telegramUserId === 'string' || typeof telegramUserId === 'number'
    ? String(telegramUserId).trim()
    : '';
  const normChatId = typeof chatId === 'string' || typeof chatId === 'number'
    ? String(chatId).trim()
    : '';
  const normChatType = typeof chatType === 'string' && CHAT_TYPE_SET.has(chatType) ? chatType : 'private';

  if (normalizedCode.length < 6 || normalizedCode.length > 32) {
    return { ok: false, status: 400, error: 'invalid_or_expired_code' };
  }
  if (!TELEGRAM_USER_ID_RE.test(tgUserId) || !CHAT_ID_RE.test(normChatId)) {
    return { ok: false, status: 400, error: 'invalid_telegram_identity' };
  }

  const now = new Date();
  const codeHash = hashLinkCode(normalizedCode);
  const codeDoc = await TelegramLinkCode.findOne({
    codeHash,
    usedAt: null,
    expiresAt: { $gt: now }
  }).lean();

  if (!codeDoc) {
    return { ok: false, status: 404, error: 'invalid_or_expired_code' };
  }

  const user = await User.findById(codeDoc.userId)
    .select({ isActive: 1, role: 1 })
    .lean();

  if (!user || !user.isActive) {
    await TelegramLinkCode.findOneAndUpdate(
      { _id: codeDoc._id, usedAt: null },
      { $set: { usedAt: now } }
    );
    return { ok: false, status: 403, error: 'account_inactive' };
  }

  // Một tài khoản Telegram chỉ được ánh xạ tới một tài khoản SmartWater duy nhất.
  const [conflict, existingIdentity] = await Promise.all([
    TelegramLink.findOne({
      telegramUserId: tgUserId,
      userId: { $ne: user._id }
    }).select({ _id: 1 }).lean(),
    TelegramIdentity.findOne({ telegramUserId: tgUserId }).select({ userId: 1 }).lean()
  ]);

  if (conflict || (existingIdentity && String(existingIdentity.userId) !== String(user._id))) {
    return { ok: false, status: 409, error: 'telegram_user_already_linked' };
  }

  // Tiêu thụ mã nguyên tử để tránh race condition dùng lặp 1 mã 2 lần.
  const consumed = await TelegramLinkCode.findOneAndUpdate(
    { _id: codeDoc._id, usedAt: null, expiresAt: { $gt: now } },
    { $set: { usedAt: now } },
    { new: true }
  ).lean();

  if (!consumed) {
    return { ok: false, status: 404, error: 'invalid_or_expired_code' };
  }

  // Giành quyền sở hữu telegramUserId bằng unique index để chặn hai yêu cầu song song từ hai user khác nhau.
  try {
    await TelegramIdentity.findOneAndUpdate(
      { telegramUserId: tgUserId, userId: user._id },
      { $setOnInsert: { telegramUserId: tgUserId, userId: user._id } },
      { upsert: true, new: true }
    );
  } catch (err) {
    if (err && err.code === 11000) {
      const owner = await TelegramIdentity.findOne({ telegramUserId: tgUserId })
        .select({ userId: 1 })
        .lean();
      if (!owner || String(owner.userId) !== String(user._id)) {
        return { ok: false, status: 409, error: 'telegram_user_already_linked' };
      }
    } else {
      throw err;
    }
  }

  const safeTitle = sanitizeText(chatTitle, 160);
  const safeUsername = sanitizeText(telegramUsername, 64).replace(/^@+/, '');

  // Bot nhận được /link trong chat này nên chat đã gửi được tin: luôn xóa lỗi gửi cũ.
  // Chỉ bật lại cảnh báo khi chính lỗi gửi đã tắt nó; người dùng tự tắt thì giữ nguyên.
  const existingLink = await TelegramLink.findOne({ userId: user._id, chatId: normChatId })
    .select({ deliveryError: 1 })
    .lean();
  const setFields = {
    telegramUserId: tgUserId,
    chatType: normChatType,
    chatTitle: safeTitle,
    telegramUsername: safeUsername,
    deliveryError: '',
    deliveryErrorMessage: '',
    deliveryErrorAt: null
  };
  const setOnInsertFields = {
    severities: [...ALERT_SEVERITIES],
    rules: [...ALERT_RULES],
    notifyResolved: true,
    greenhouses: []
  };
  if (!existingLink) {
    setOnInsertFields.alertsEnabled = true;
  } else if (existingLink.deliveryError) {
    setFields.alertsEnabled = true;
  }

  let link;
  try {
    link = await TelegramLink.findOneAndUpdate(
      { userId: user._id, chatId: normChatId },
      { $set: setFields, $setOnInsert: setOnInsertFields },
      { upsert: true, new: true, runValidators: true }
    ).lean();
  } catch (err) {
    await releaseIdentityIfUnused(tgUserId, user._id);
    throw err;
  }

  return {
    ok: true,
    status: 200,
    data: {
      userId: String(user._id),
      isActive: Boolean(user.isActive),
      role: typeof user.role === 'string' ? user.role : null,
      link: serializeLink(link)
    }
  };
}

async function unlinkByTelegramIdentity({ telegramUserId, chatId }) {
  const tgUserId = typeof telegramUserId === 'string' || typeof telegramUserId === 'number'
    ? String(telegramUserId).trim()
    : '';
  const normChatId = typeof chatId === 'string' || typeof chatId === 'number'
    ? String(chatId).trim()
    : '';

  if (!TELEGRAM_USER_ID_RE.test(tgUserId) || !CHAT_ID_RE.test(normChatId)) {
    return { ok: false, status: 400, error: 'invalid_telegram_identity' };
  }

  const deleted = await TelegramLink.findOneAndDelete({
    telegramUserId: tgUserId,
    chatId: normChatId
  }).lean();

  if (deleted) {
    await releaseIdentityIfUnused(tgUserId, deleted.userId);
  }

  return { ok: true, status: 200, data: { removed: Boolean(deleted) } };
}

async function resolveTelegramBinding({ chatId, telegramUserId }) {
  const tgUserId = typeof telegramUserId === 'string' || typeof telegramUserId === 'number'
    ? String(telegramUserId).trim()
    : '';
  const normChatId = typeof chatId === 'string' || typeof chatId === 'number'
    ? String(chatId).trim()
    : '';

  if (!TELEGRAM_USER_ID_RE.test(tgUserId) || !CHAT_ID_RE.test(normChatId)) {
    return { linked: false };
  }

  const link = await TelegramLink.findOne({
    chatId: normChatId,
    telegramUserId: tgUserId
  }).select({ userId: 1 }).lean();

  if (!link) {
    return { linked: false };
  }

  const user = await User.findById(link.userId)
    .select({ isActive: 1, role: 1 })
    .lean();

  if (!user) {
    return { linked: true, userId: String(link.userId), isActive: false, role: null, userFound: false };
  }

  return {
    linked: true,
    userId: String(link.userId),
    isActive: Boolean(user.isActive),
    role: typeof user.role === 'string' ? user.role : null,
    userFound: true
  };
}

async function listActiveAlertTargets() {
  const links = await TelegramLink.find({
    alertsEnabled: true,
    $or: [
      { deliveryError: '' },
      { deliveryError: { $exists: false } }
    ]
  })
    .select({
      userId: 1,
      chatId: 1,
      chatType: 1,
      severities: 1,
      rules: 1,
      notifyResolved: 1,
      greenhouses: 1
    })
    .lean();

  if (!links.length) {
    return [];
  }

  const uniqueUserIds = [...new Set(links.map((item) => String(item.userId)))];
  const activeUsers = await User.find({
    _id: { $in: uniqueUserIds },
    isActive: true
  }).select({ _id: 1 }).lean();
  const activeSet = new Set(activeUsers.map((u) => String(u._id)));

  return links
    .filter((item) => activeSet.has(String(item.userId)))
    .map((item) => ({
      chatId: String(item.chatId),
      chatType: item.chatType || 'private',
      severities: Array.isArray(item.severities) ? [...item.severities] : [...ALERT_SEVERITIES],
      rules: Array.isArray(item.rules) ? [...item.rules] : [...ALERT_RULES],
      notifyResolved: item.notifyResolved !== false,
      greenhouses: Array.isArray(item.greenhouses) ? [...item.greenhouses] : []
    }));
}

async function listLinkedChatIds() {
  const chatIds = await TelegramLink.distinct('chatId');
  return Array.isArray(chatIds) ? chatIds.map((id) => String(id)) : [];
}

// Chat đã liên kết của một tài khoản còn hoạt động, dùng cho nút "Gửi thử" khi không có nhóm vận hành.
// Gồm cả chat đang tắt cảnh báo hoặc đang lỗi gửi: gửi thử chính là cách kiểm tra lại chat đó.
async function listUserChatIds(userId) {
  await assertActiveUser(userId);
  const links = await TelegramLink.find({ userId })
    .sort({ createdAt: 1 })
    .select({ chatId: 1, _id: 0 })
    .lean();
  const seen = new Set();
  const chatIds = [];
  for (const link of links || []) {
    const chatId = String(link.chatId || '');
    if (CHAT_ID_RE.test(chatId) && !seen.has(chatId)) {
      seen.add(chatId);
      chatIds.push(chatId);
    }
  }
  return chatIds;
}

async function migrateChatId({ oldChatId, newChatId }) {
  const oldId = typeof oldChatId === 'string' || typeof oldChatId === 'number'
    ? String(oldChatId).trim()
    : '';
  const newId = typeof newChatId === 'string' || typeof newChatId === 'number'
    ? String(newChatId).trim()
    : '';

  if (!CHAT_ID_RE.test(oldId) || !CHAT_ID_RE.test(newId) || oldId === newId) {
    return { ok: false, status: 400, error: 'invalid_chat_migration' };
  }

  const docs = await TelegramLink.find({ chatId: oldId })
    .select({ _id: 1, userId: 1 })
    .lean();

  let migrated = 0;
  let deduplicated = 0;
  for (const doc of docs) {
    const existing = await TelegramLink.findOne({ userId: doc.userId, chatId: newId })
      .select({ _id: 1 })
      .lean();
    if (existing) {
      await TelegramLink.deleteOne({ _id: doc._id });
      deduplicated += 1;
      continue;
    }
    try {
      const updated = await TelegramLink.updateOne(
        { _id: doc._id, chatId: oldId },
        {
          $set: {
            chatId: newId,
            chatType: 'supergroup',
            deliveryError: '',
            deliveryErrorMessage: '',
            deliveryErrorAt: null
          }
        }
      );
      if (updated && updated.modifiedCount > 0) {
        migrated += 1;
      }
    } catch (err) {
      if (err && err.code === 11000) {
        await TelegramLink.deleteOne({ _id: doc._id });
        deduplicated += 1;
      } else {
        throw err;
      }
    }
  }

  return {
    ok: true,
    status: 200,
    data: { migrated, deduplicated, oldChatId: oldId, newChatId: newId }
  };
}

async function markChatDeliveryError({ chatId, errorCode, errorMessage }) {
  const normChatId = typeof chatId === 'string' || typeof chatId === 'number'
    ? String(chatId).trim()
    : '';
  const code = typeof errorCode === 'string' ? errorCode.trim() : '';

  if (!CHAT_ID_RE.test(normChatId) || !DELIVERY_ERROR_CODE_SET.has(code)) {
    return { ok: false, status: 400, error: 'invalid_delivery_error' };
  }

  const safeMessage = sanitizeText(errorMessage, 200);
  const result = await TelegramLink.updateMany(
    { chatId: normChatId },
    {
      $set: {
        alertsEnabled: false,
        deliveryError: code,
        deliveryErrorMessage: safeMessage,
        deliveryErrorAt: new Date()
      }
    }
  );

  return {
    ok: true,
    status: 200,
    data: {
      chatId: normChatId,
      errorCode: code,
      updated: Number(result && result.modifiedCount) || 0
    }
  };
}

async function getLinkStats() {
  const [distinctChats, distinctUsers, activeAlertTargets] = await Promise.all([
    TelegramLink.distinct('chatId'),
    TelegramLink.distinct('userId'),
    TelegramLink.countDocuments({
      alertsEnabled: true,
      $or: [
        { deliveryError: '' },
        { deliveryError: { $exists: false } }
      ]
    })
  ]);
  return {
    linkedChats: Array.isArray(distinctChats) ? distinctChats.length : 0,
    linkedUsers: Array.isArray(distinctUsers) ? distinctUsers.length : 0,
    activeAlertTargets: Number(activeAlertTargets) || 0
  };
}

module.exports = {
  getBotUsername,
  normalizeLinkCode,
  hashLinkCode,
  generateLinkCode,
  serializeLink,
  getUserTelegramOverview,
  createLinkCodeForUser,
  updateUserLinkPreferences,
  deleteUserLink,
  consumeLinkCode,
  unlinkByTelegramIdentity,
  resolveTelegramBinding,
  listActiveAlertTargets,
  listLinkedChatIds,
  listUserChatIds,
  migrateChatId,
  markChatDeliveryError,
  getLinkStats
};
