const mongoose = require('mongoose');

const ALERT_SEVERITIES = Object.freeze(['warning', 'critical']);
const ALERT_RULES = Object.freeze([
  'threshold',
  'out_of_range',
  'stuck_sensor',
  'device_silent',
  'pump_no_flow',
  'leak'
]);
const CHAT_TYPES = Object.freeze(['private', 'group', 'supergroup', 'channel']);
const DELIVERY_ERROR_CODES = Object.freeze([
  '',
  'bot_kicked',
  'bot_blocked',
  'user_deactivated',
  'chat_deactivated',
  'no_send_rights',
  'chat_not_found',
  'forbidden'
]);

const TELEGRAM_USER_ID_RE = /^[1-9][0-9]*$/;
const CHAT_ID_RE = /^-?[0-9]+$/;
const GREENHOUSE_ID_RE = /^gh[0-9]{2}$/;
const OBJECT_ID_RE = /^[0-9a-fA-F]{24}$/;
const LINK_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
const LINK_CODE_LENGTH = 10;
const LINK_CODE_TTL_SECONDS = 600;

const telegramLinkSchema = new mongoose.Schema({
  userId: {
    type: mongoose.Schema.Types.ObjectId,
    ref: 'User',
    required: true,
    index: true
  },
  telegramUserId: {
    type: String,
    required: true,
    match: [TELEGRAM_USER_ID_RE, 'Invalid Telegram user ID'],
    index: true
  },
  chatId: {
    type: String,
    required: true,
    match: [CHAT_ID_RE, 'Invalid Telegram chat ID'],
    index: true
  },
  chatType: {
    type: String,
    enum: CHAT_TYPES,
    default: 'private'
  },
  chatTitle: {
    type: String,
    trim: true,
    maxlength: 160,
    default: ''
  },
  telegramUsername: {
    type: String,
    trim: true,
    maxlength: 64,
    default: ''
  },
  alertsEnabled: {
    type: Boolean,
    default: true
  },
  severities: {
    type: [String],
    enum: ALERT_SEVERITIES,
    default: () => [...ALERT_SEVERITIES]
  },
  rules: {
    type: [String],
    enum: ALERT_RULES,
    default: () => [...ALERT_RULES]
  },
  notifyResolved: {
    type: Boolean,
    default: true
  },
  greenhouses: {
    type: [String],
    default: () => [],
    validate: {
      validator: (arr) => Array.isArray(arr) && arr.every((gh) => typeof gh === 'string' && GREENHOUSE_ID_RE.test(gh)),
      message: 'Greenhouse IDs must match ghXX'
    }
  },
  deliveryError: {
    type: String,
    enum: DELIVERY_ERROR_CODES,
    default: ''
  },
  deliveryErrorMessage: {
    type: String,
    trim: true,
    maxlength: 200,
    default: ''
  },
  deliveryErrorAt: {
    type: Date,
    default: null
  }
}, {
  collection: 'telegram_links',
  timestamps: true
});

telegramLinkSchema.index({ userId: 1, chatId: 1 }, { unique: true });
telegramLinkSchema.index({ chatId: 1, telegramUserId: 1 });

const telegramLinkCodeSchema = new mongoose.Schema({
  userId: {
    type: mongoose.Schema.Types.ObjectId,
    ref: 'User',
    required: true,
    index: true
  },
  codeHash: {
    type: String,
    required: true,
    unique: true
  },
  expiresAt: {
    type: Date,
    required: true
  },
  usedAt: {
    type: Date,
    default: null
  }
}, {
  collection: 'telegram_link_codes',
  timestamps: true
});

telegramLinkCodeSchema.index({ expiresAt: 1 }, { expireAfterSeconds: 0 });

// Khóa duy nhất theo telegramUserId để đảm bảo ở mức DB rằng một tài khoản Telegram
// chỉ có thể thuộc về tối đa một tài khoản SmartWater (kể cả khi hai yêu cầu /link chạy song song),
// trong khi cùng một userId vẫn có thể liên kết nhiều chatId khác nhau trong telegram_links.
const telegramIdentitySchema = new mongoose.Schema({
  telegramUserId: {
    type: String,
    required: true,
    unique: true,
    match: [TELEGRAM_USER_ID_RE, 'Invalid Telegram user ID']
  },
  userId: {
    type: mongoose.Schema.Types.ObjectId,
    ref: 'User',
    required: true,
    index: true
  }
}, {
  collection: 'telegram_identities',
  timestamps: true
});

const TelegramLink = mongoose.models.TelegramLink || mongoose.model('TelegramLink', telegramLinkSchema);
const TelegramLinkCode = mongoose.models.TelegramLinkCode || mongoose.model('TelegramLinkCode', telegramLinkCodeSchema);
const TelegramIdentity = mongoose.models.TelegramIdentity || mongoose.model('TelegramIdentity', telegramIdentitySchema);

module.exports = {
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
};
