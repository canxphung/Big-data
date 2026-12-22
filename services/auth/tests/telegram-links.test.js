const mongoose = require('mongoose');
const jwt = require('jsonwebtoken');
const request = require('supertest');
const app = require('../src/app');
const User = require('../src/core/users/user.model');
const { TelegramLink, TelegramLinkCode, TelegramIdentity } = require('../src/core/telegram/telegram.models');
const { hashLinkCode } = require('../src/core/telegram/telegram.service');
const config = require('../src/infrastructure/config');

const SECRET = 'unit-test-internal-secret-value';
const USER_A = new mongoose.Types.ObjectId().toString();
const USER_B = new mongoose.Types.ObjectId().toString();
const LINK_ID = new mongoose.Types.ObjectId().toString();
const CODE_ID = new mongoose.Types.ObjectId().toString();

function makeAccessToken(userId, role = 'user') {
  return jwt.sign(
    { sub: userId, email: 'test@example.com', role, type: 'access' },
    config.jwt.secret,
    { expiresIn: '1h' }
  );
}

function mockQuery(result) {
  return {
    select: jest.fn().mockReturnThis(),
    sort: jest.fn().mockReturnThis(),
    lean: jest.fn().mockResolvedValue(result)
  };
}

describe('Telegram self-linking user and internal routes', () => {
  const originalSecret = process.env.TELEGRAM_AUTH_SECRET;
  const originalBot = process.env.TELEGRAM_BOT_USERNAME;
  const originalJwt = config.jwt.secret;

  beforeEach(() => {
    process.env.TELEGRAM_AUTH_SECRET = SECRET;
    process.env.TELEGRAM_BOT_USERNAME = '@SmartWaterBot';
    config.jwt.secret = 'test-jwt-secret-key-at-least-32-chars-long';
  });

  afterEach(() => {
    jest.restoreAllMocks();
    if (originalSecret === undefined) delete process.env.TELEGRAM_AUTH_SECRET;
    else process.env.TELEGRAM_AUTH_SECRET = originalSecret;
    if (originalBot === undefined) delete process.env.TELEGRAM_BOT_USERNAME;
    else process.env.TELEGRAM_BOT_USERNAME = originalBot;
    config.jwt.secret = originalJwt;
  });

  test('GET /api/v1/users/me/telegram requires JWT and returns user links without code hashes', async () => {
    const unauth = await request(app).get('/api/v1/users/me/telegram');
    expect(unauth.statusCode).toBe(401);

    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: true, role: 'user' }));
    jest.spyOn(TelegramLink, 'find').mockReturnValue(mockQuery([
      {
        _id: LINK_ID,
        userId: USER_A,
        telegramUserId: '123456',
        chatId: '-100777',
        chatType: 'supergroup',
        chatTitle: 'Nhom GH01',
        telegramUsername: 'alice',
        alertsEnabled: true,
        severities: ['critical'],
        rules: ['leak'],
        notifyResolved: false,
        greenhouses: ['gh01'],
        createdAt: new Date('2026-12-21T00:00:00Z'),
        updatedAt: new Date('2026-12-21T00:00:00Z')
      }
    ]));
    jest.spyOn(TelegramLinkCode, 'findOne').mockReturnValue(mockQuery({
      expiresAt: new Date('2026-12-21T10:10:00Z')
    }));

    const res = await request(app)
      .get('/api/v1/users/me/telegram')
      .set('Authorization', `Bearer ${makeAccessToken(USER_A, 'user')}`);

    expect(res.statusCode).toBe(200);
    expect(res.headers['cache-control']).toBe('no-store');
    expect(res.body.botUsername).toBe('SmartWaterBot');
    expect(res.body.links).toHaveLength(1);
    expect(res.body.links[0]).toMatchObject({
      id: LINK_ID,
      chatId: '-100777',
      chatType: 'supergroup',
      chatTitle: 'Nhom GH01',
      greenhouses: ['gh01'],
      severities: ['critical'],
      rules: ['leak'],
      notifyResolved: false
    });
    expect(JSON.stringify(res.body)).not.toContain('codeHash');
  });

  test('POST /api/v1/users/me/telegram/link-code stores only SHA-256 hash and replaces old unused codes', async () => {
    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: true, role: 'user' }));
    const deleteSpy = jest.spyOn(TelegramLinkCode, 'deleteMany').mockResolvedValue({ deletedCount: 1 });
    const createSpy = jest.spyOn(TelegramLinkCode, 'create').mockResolvedValue({});

    const res = await request(app)
      .post('/api/v1/users/me/telegram/link-code')
      .set('Authorization', `Bearer ${makeAccessToken(USER_A, 'user')}`);

    expect(res.statusCode).toBe(201);
    expect(res.body.code).toMatch(/^[A-HJ-NP-Z2-9]{10}$/);
    expect(res.body.ttlSeconds).toBe(600);
    expect(res.body.botUsername).toBe('SmartWaterBot');
    expect(deleteSpy).toHaveBeenCalledWith({ userId: USER_A, usedAt: null });
    expect(createSpy).toHaveBeenCalledTimes(1);
    const saved = createSpy.mock.calls[0][0];
    expect(saved.codeHash).toBe(hashLinkCode(res.body.code));
    expect(saved.codeHash).not.toBe(res.body.code);
  });

  test('PUT and DELETE /api/v1/users/me/telegram/links/:linkId enforce validation and ownership', async () => {
    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: true, role: 'user' }));

    const badField = await request(app)
      .put(`/api/v1/users/me/telegram/links/${LINK_ID}`)
      .set('Authorization', `Bearer ${makeAccessToken(USER_A)}`)
      .send({ chatId: '-999' });
    expect(badField.statusCode).toBe(400);

    const badGh = await request(app)
      .put(`/api/v1/users/me/telegram/links/${LINK_ID}`)
      .set('Authorization', `Bearer ${makeAccessToken(USER_A)}`)
      .send({ greenhouses: ['invalid-gh'] });
    expect(badGh.statusCode).toBe(400);

    const updateSpy = jest.spyOn(TelegramLink, 'findOneAndUpdate').mockReturnValue(mockQuery({
      _id: LINK_ID,
      userId: USER_A,
      chatId: '555',
      telegramUserId: '555',
      alertsEnabled: false,
      severities: ['critical'],
      rules: ['leak'],
      notifyResolved: false,
      greenhouses: ['gh01']
    }));
    const ok = await request(app)
      .put(`/api/v1/users/me/telegram/links/${LINK_ID}`)
      .set('Authorization', `Bearer ${makeAccessToken(USER_A)}`)
      .send({
        alertsEnabled: false,
        severities: ['critical', 'critical'],
        rules: ['leak'],
        notifyResolved: false,
        greenhouses: ['GH01', 'gh01']
      });
    expect(ok.statusCode).toBe(200);
    expect(ok.body.greenhouses).toEqual(['gh01']);
    expect(ok.body.severities).toEqual(['critical']);
    expect(updateSpy.mock.calls[0][0]).toEqual({ _id: LINK_ID, userId: USER_A });

    const delSpy = jest.spyOn(TelegramLink, 'findOneAndDelete').mockReturnValue(mockQuery(null));
    const missing = await request(app)
      .delete(`/api/v1/users/me/telegram/links/${LINK_ID}`)
      .set('Authorization', `Bearer ${makeAccessToken(USER_A)}`);
    expect(missing.statusCode).toBe(404);
    expect(delSpy).toHaveBeenCalledWith({ _id: LINK_ID, userId: USER_A });
  });

  test('rejects inactive user from generating link codes', async () => {
    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: false, role: 'user' }));
    const res = await request(app)
      .post('/api/v1/users/me/telegram/link-code')
      .set('Authorization', `Bearer ${makeAccessToken(USER_A)}`);
    expect(res.statusCode).toBe(403);
  });

  test('internal consume rejects conflicting telegramUserId mapped to another user, and links cleanly otherwise', async () => {
    const code = 'AB23CD45EF';
    jest.spyOn(TelegramLinkCode, 'findOne').mockReturnValue(mockQuery({
      _id: CODE_ID,
      userId: USER_A,
      codeHash: hashLinkCode(code),
      usedAt: null,
      expiresAt: new Date(Date.now() + 60_000)
    }));
    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: true, role: 'manager' }));

    // Conflict: telegramUserId already linked to USER_B.
    jest.spyOn(TelegramLink, 'findOne').mockReturnValueOnce(mockQuery({ _id: LINK_ID, userId: USER_B }));
    jest.spyOn(TelegramIdentity, 'findOne').mockReturnValueOnce(mockQuery(null));
    const conflict = await request(app)
      .post('/internal/telegram/link/consume')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({
        code,
        telegramUserId: '777',
        chatId: '-100999',
        chatType: 'group',
        chatTitle: 'Ops'
      });
    expect(conflict.statusCode).toBe(409);
    expect(conflict.body).toEqual({ error: 'telegram_user_already_linked' });

    // No conflict -> atomically consumes code, claims identity, and upserts link.
    // TelegramLink.findOne: lần 1 kiểm tra xung đột, lần 2 tra liên kết cũ của (user, chat) -> chưa có.
    jest.spyOn(TelegramLink, 'findOne')
      .mockReturnValueOnce(mockQuery(null))
      .mockReturnValueOnce(mockQuery(null));
    jest.spyOn(TelegramIdentity, 'findOne').mockReturnValueOnce(mockQuery(null));
    jest.spyOn(TelegramLinkCode, 'findOneAndUpdate').mockReturnValue(mockQuery({ _id: CODE_ID, userId: USER_A }));
    jest.spyOn(TelegramIdentity, 'findOneAndUpdate').mockReturnValue(mockQuery({ telegramUserId: '777', userId: USER_A }));
    const upsertSpy = jest.spyOn(TelegramLink, 'findOneAndUpdate').mockReturnValue(mockQuery({
      _id: LINK_ID,
      userId: USER_A,
      telegramUserId: '777',
      chatId: '-100999',
      chatType: 'group',
      chatTitle: 'Ops',
      alertsEnabled: true,
      severities: ['warning', 'critical'],
      rules: ['threshold', 'out_of_range', 'stuck_sensor', 'device_silent', 'pump_no_flow', 'leak'],
      notifyResolved: true,
      greenhouses: []
    }));

    const ok = await request(app)
      .post('/internal/telegram/link/consume')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({
        code: 'ab23-cd45ef',
        telegramUserId: '777',
        chatId: '-100999',
        chatType: 'group',
        chatTitle: 'Ops',
        telegramUsername: '@alice'
      });
    expect(ok.statusCode).toBe(200);
    expect(ok.body.userId).toBe(USER_A);
    expect(ok.body.role).toBe('manager');
    expect(ok.body.link.chatId).toBe('-100999');
    // Liên kết mới: bật cảnh báo lúc tạo, không ghi đè alertsEnabled trong $set.
    const [, newUpdate] = upsertSpy.mock.calls[upsertSpy.mock.calls.length - 1];
    expect(newUpdate.$setOnInsert.alertsEnabled).toBe(true);
    expect(newUpdate.$set).not.toHaveProperty('alertsEnabled');
    expect(newUpdate.$set).toMatchObject({ deliveryError: '', deliveryErrorMessage: '', deliveryErrorAt: null });
  });

  test('re-linking clears delivery errors but keeps alerts the user turned off', async () => {
    const consume = (code) => request(app)
      .post('/internal/telegram/link/consume')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({ code, telegramUserId: '777', chatId: '-100999', chatType: 'group', chatTitle: 'Ops' });
    const linkDoc = { _id: LINK_ID, userId: USER_A, telegramUserId: '777', chatId: '-100999', chatType: 'group' };

    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: true, role: 'manager' }));
    jest.spyOn(TelegramIdentity, 'findOne').mockReturnValue(mockQuery({ telegramUserId: '777', userId: USER_A }));
    jest.spyOn(TelegramLinkCode, 'findOneAndUpdate').mockReturnValue(mockQuery({ _id: CODE_ID, userId: USER_A }));
    jest.spyOn(TelegramIdentity, 'findOneAndUpdate').mockReturnValue(mockQuery({ telegramUserId: '777', userId: USER_A }));
    const upsertSpy = jest.spyOn(TelegramLink, 'findOneAndUpdate').mockReturnValue(mockQuery(linkDoc));
    const codeSpy = jest.spyOn(TelegramLinkCode, 'findOne');
    const findLinkSpy = jest.spyOn(TelegramLink, 'findOne');

    // 1. Liên kết cũ bị tắt do lỗi gửi (bot bị xóa khỏi nhóm) -> /link lại bật lại cảnh báo.
    codeSpy.mockReturnValueOnce(mockQuery({ _id: CODE_ID, userId: USER_A, usedAt: null }));
    findLinkSpy
      .mockReturnValueOnce(mockQuery(null))
      .mockReturnValueOnce(mockQuery({ _id: LINK_ID, deliveryError: 'bot_kicked' }));
    const fixed = await consume('AB23CD45EF');
    expect(fixed.statusCode).toBe(200);
    const [, fixedUpdate] = upsertSpy.mock.calls[upsertSpy.mock.calls.length - 1];
    expect(fixedUpdate.$set).toMatchObject({ alertsEnabled: true, deliveryError: '', deliveryErrorAt: null });
    expect(fixedUpdate.$setOnInsert).not.toHaveProperty('alertsEnabled');

    // 2. Người dùng tự tắt cảnh báo (không có lỗi gửi) -> /link lại giữ nguyên trạng thái tắt.
    codeSpy.mockReturnValueOnce(mockQuery({ _id: CODE_ID, userId: USER_A, usedAt: null }));
    findLinkSpy
      .mockReturnValueOnce(mockQuery(null))
      .mockReturnValueOnce(mockQuery({ _id: LINK_ID, deliveryError: '' }));
    const kept = await consume('GH67JK89MN');
    expect(kept.statusCode).toBe(200);
    const [, keptUpdate] = upsertSpy.mock.calls[upsertSpy.mock.calls.length - 1];
    expect(keptUpdate.$set).not.toHaveProperty('alertsEnabled');
    expect(keptUpdate.$setOnInsert).not.toHaveProperty('alertsEnabled');
    expect(keptUpdate.$set.deliveryError).toBe('');
  });

  test('internal resolve, targets, unlink, and stats respect secret auth and filter inactive users', async () => {
    const blocked = await request(app)
      .get('/internal/telegram/targets')
      .set('X-Telegram-Auth-Secret', SECRET)
      .set('X-Gateway-Service', 'user-auth');
    expect(blocked.statusCode).toBe(403);

    jest.spyOn(TelegramLink, 'findOne').mockReturnValue(mockQuery({ userId: USER_A }));
    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: true, role: 'admin' }));
    const resolved = await request(app)
      .get('/internal/telegram/resolve?chatId=-100999&telegramUserId=777')
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(resolved.statusCode).toBe(200);
    expect(resolved.body).toEqual({
      linked: true,
      userId: USER_A,
      isActive: true,
      role: 'admin',
      userFound: true
    });

    jest.spyOn(TelegramLink, 'find').mockReturnValue(mockQuery([
      {
        userId: USER_A,
        chatId: '-100999',
        chatType: 'group',
        severities: ['critical'],
        rules: ['leak'],
        notifyResolved: true,
        greenhouses: ['gh01']
      },
      {
        userId: USER_B,
        chatId: '888',
        chatType: 'private',
        severities: ['warning'],
        rules: ['leak'],
        notifyResolved: false,
        greenhouses: []
      }
    ]));
    jest.spyOn(User, 'find').mockReturnValue(mockQuery([{ _id: USER_A }])); // USER_B inactive
    const targets = await request(app)
      .get('/internal/telegram/targets')
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(targets.statusCode).toBe(200);
    expect(targets.body.targets).toEqual([
      {
        chatId: '-100999',
        chatType: 'group',
        severities: ['critical'],
        rules: ['leak'],
        notifyResolved: true,
        greenhouses: ['gh01']
      }
    ]);

    jest.spyOn(TelegramLink, 'distinct')
      .mockResolvedValueOnce(['-100999', '555'])
      .mockResolvedValueOnce([USER_A]);
    jest.spyOn(TelegramLink, 'countDocuments').mockResolvedValue(2);
    const stats = await request(app)
      .get('/internal/telegram/stats')
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(stats.statusCode).toBe(200);
    expect(stats.body).toEqual({
      linkedChats: 2,
      linkedUsers: 1,
      activeAlertTargets: 2
    });

    jest.spyOn(TelegramLink, 'findOneAndDelete').mockReturnValue(mockQuery({
      _id: LINK_ID,
      userId: USER_A,
      telegramUserId: '777'
    }));
    jest.spyOn(TelegramLink, 'findOne').mockReturnValueOnce(mockQuery(null));
    const delIdentityForUnlink = jest.spyOn(TelegramIdentity, 'deleteOne').mockResolvedValueOnce({ deletedCount: 1 });
    const unlinked = await request(app)
      .post('/internal/telegram/unlink')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({ telegramUserId: '777', chatId: '-100999' });
    expect(unlinked.statusCode).toBe(200);
    expect(unlinked.body).toEqual({ removed: true });
    expect(delIdentityForUnlink).toHaveBeenCalledWith({ telegramUserId: '777', userId: USER_A });
  });

  test('enforces single SmartWater account per telegramUserId under concurrent consume via unique identity index', async () => {
    const code = 'RACE123456';
    const indexes = TelegramIdentity.schema.path('telegramUserId').options;
    expect(indexes.unique).toBe(true);

    jest.spyOn(TelegramLinkCode, 'findOne').mockReturnValue(mockQuery({
      _id: CODE_ID,
      userId: USER_A,
      codeHash: hashLinkCode(code),
      usedAt: null,
      expiresAt: new Date(Date.now() + 60_000)
    }));
    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: true, role: 'user' }));
    jest.spyOn(TelegramLink, 'findOne').mockReturnValue(mockQuery(null));
    jest.spyOn(TelegramLinkCode, 'findOneAndUpdate').mockReturnValue(mockQuery({ _id: CODE_ID, userId: USER_A }));

    // Parallel race lost to USER_B (duplicate key error on unique telegramUserId).
    const dupErr = Object.assign(new Error('E11000 duplicate key'), { code: 11000 });
    jest.spyOn(TelegramIdentity, 'findOneAndUpdate').mockReturnValueOnce({
      lean: jest.fn().mockRejectedValue(dupErr),
      then: (_res, rej) => Promise.reject(dupErr).catch(rej)
    });
    jest.spyOn(TelegramIdentity, 'findOne')
      .mockReturnValueOnce(mockQuery(null))
      .mockReturnValueOnce(mockQuery({ userId: USER_B }));
    const linkUpsertSpy = jest.spyOn(TelegramLink, 'findOneAndUpdate');

    const lost = await request(app)
      .post('/internal/telegram/link/consume')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({ code, telegramUserId: '777', chatId: '-100111', chatType: 'group' });
    expect(lost.statusCode).toBe(409);
    expect(lost.body).toEqual({ error: 'telegram_user_already_linked' });
    expect(linkUpsertSpy).not.toHaveBeenCalled();

    // Parallel race with SAME user (USER_A linking DM and group simultaneously) succeeds.
    jest.spyOn(TelegramIdentity, 'findOneAndUpdate').mockRejectedValueOnce(dupErr);
    jest.spyOn(TelegramIdentity, 'findOne')
      .mockReturnValueOnce(mockQuery(null))
      .mockReturnValueOnce(mockQuery({ userId: USER_A }));
    linkUpsertSpy.mockReturnValueOnce(mockQuery({
      _id: LINK_ID,
      userId: USER_A,
      telegramUserId: '777',
      chatId: '-100222',
      chatType: 'group'
    }));

    const sameUser = await request(app)
      .post('/internal/telegram/link/consume')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({ code, telegramUserId: '777', chatId: '-100222', chatType: 'group' });
    expect(sameUser.statusCode).toBe(200);
    expect(sameUser.body.userId).toBe(USER_A);
  });

  test('releases TelegramIdentity only when the last link for that telegramUserId is removed', async () => {
    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: true, role: 'user' }));
    const delIdentitySpy = jest.spyOn(TelegramIdentity, 'deleteOne').mockResolvedValue({ deletedCount: 1 });

    // Still has another link -> keep identity lock.
    jest.spyOn(TelegramLink, 'findOneAndDelete').mockReturnValueOnce(mockQuery({
      _id: LINK_ID,
      userId: USER_A,
      telegramUserId: '777'
    }));
    jest.spyOn(TelegramLink, 'findOne').mockReturnValueOnce(mockQuery({ _id: 'other' }));
    const kept = await request(app)
      .delete(`/api/v1/users/me/telegram/links/${LINK_ID}`)
      .set('Authorization', `Bearer ${makeAccessToken(USER_A)}`);
    expect(kept.statusCode).toBe(200);
    expect(delIdentitySpy).not.toHaveBeenCalled();

    // Last link removed -> release identity lock so user can re-link later.
    jest.spyOn(TelegramLink, 'findOneAndDelete').mockReturnValueOnce(mockQuery({
      _id: LINK_ID,
      userId: USER_A,
      telegramUserId: '777'
    }));
    jest.spyOn(TelegramLink, 'findOne').mockReturnValueOnce(mockQuery(null));
    const released = await request(app)
      .delete(`/api/v1/users/me/telegram/links/${LINK_ID}`)
      .set('Authorization', `Bearer ${makeAccessToken(USER_A)}`);
    expect(released.statusCode).toBe(200);
    expect(delIdentitySpy).toHaveBeenCalledWith({ telegramUserId: '777', userId: USER_A });
  });

  test('internal chats and chat/migrate routes enforce secret and handle supergroup upgrades', async () => {
    const blocked = await request(app)
      .get('/internal/telegram/chats')
      .set('X-Telegram-Auth-Secret', SECRET)
      .set('X-Gateway-Service', 'user-auth');
    expect(blocked.statusCode).toBe(403);

    jest.spyOn(TelegramLink, 'distinct').mockResolvedValueOnce(['-12345', '555']);
    const chatsRes = await request(app)
      .get('/internal/telegram/chats')
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(chatsRes.statusCode).toBe(200);
    expect(chatsRes.body).toEqual({ chatIds: ['-12345', '555'] });

    const invalidMig = await request(app)
      .post('/internal/telegram/chat/migrate')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({ oldChatId: '-12345', newChatId: '-12345' });
    expect(invalidMig.statusCode).toBe(400);

    const linkA = new mongoose.Types.ObjectId();
    const linkB = new mongoose.Types.ObjectId();
    jest.spyOn(TelegramLink, 'find').mockReturnValueOnce(mockQuery([
      { _id: linkA, userId: USER_A },
      { _id: linkB, userId: USER_B }
    ]));
    jest.spyOn(TelegramLink, 'findOne')
      .mockReturnValueOnce(mockQuery(null)) // USER_A not yet linked to new supergroup
      .mockReturnValueOnce(mockQuery({ _id: new mongoose.Types.ObjectId() })); // USER_B already linked to new supergroup
    const updateSpy = jest.spyOn(TelegramLink, 'updateOne').mockResolvedValueOnce({ modifiedCount: 1 });
    const deleteSpy = jest.spyOn(TelegramLink, 'deleteOne').mockResolvedValueOnce({ deletedCount: 1 });

    const migRes = await request(app)
      .post('/internal/telegram/chat/migrate')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({ oldChatId: '-12345', newChatId: '-100999888' });
    expect(migRes.statusCode).toBe(200);
    expect(migRes.body).toEqual({
      migrated: 1,
      deduplicated: 1,
      oldChatId: '-12345',
      newChatId: '-100999888'
    });
    expect(updateSpy).toHaveBeenCalledWith(
      { _id: linkA, chatId: '-12345' },
      {
        $set: {
          chatId: '-100999888',
          chatType: 'supergroup',
          deliveryError: '',
          deliveryErrorMessage: '',
          deliveryErrorAt: null
        }
      }
    );
    expect(deleteSpy).toHaveBeenCalledWith({ _id: linkB });
  });

  test('internal chat/delivery-error marks broken links and re-enabling alerts clears the error', async () => {
    const blocked = await request(app)
      .post('/internal/telegram/chat/delivery-error')
      .set('X-Telegram-Auth-Secret', SECRET)
      .set('X-Gateway-Service', 'user-auth')
      .send({ chatId: '-100999', errorCode: 'bot_kicked', errorMessage: 'removed' });
    expect(blocked.statusCode).toBe(403);

    const badCode = await request(app)
      .post('/internal/telegram/chat/delivery-error')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({ chatId: '-100999', errorCode: 'unknown_code', errorMessage: 'nope' });
    expect(badCode.statusCode).toBe(400);

    const updateManySpy = jest.spyOn(TelegramLink, 'updateMany').mockResolvedValueOnce({ modifiedCount: 2 });
    const marked = await request(app)
      .post('/internal/telegram/chat/delivery-error')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({ chatId: '-100999', errorCode: 'bot_kicked', errorMessage: 'Bot đã bị xóa khỏi nhóm.' });
    expect(marked.statusCode).toBe(200);
    expect(marked.body).toEqual({ chatId: '-100999', errorCode: 'bot_kicked', updated: 2 });
    expect(updateManySpy.mock.calls[0][0]).toEqual({ chatId: '-100999' });
    expect(updateManySpy.mock.calls[0][1].$set).toMatchObject({
      alertsEnabled: false,
      deliveryError: 'bot_kicked',
      deliveryErrorMessage: 'Bot đã bị xóa khỏi nhóm.'
    });
    expect(updateManySpy.mock.calls[0][1].$set.deliveryErrorAt).toBeInstanceOf(Date);

    // Re-enabling alertsEnabled clears deliveryError fields.
    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: true, role: 'user' }));
    const updateOneSpy = jest.spyOn(TelegramLink, 'findOneAndUpdate').mockReturnValueOnce(mockQuery({
      _id: LINK_ID,
      userId: USER_A,
      chatId: '-100999',
      telegramUserId: '777',
      alertsEnabled: true,
      severities: ['critical'],
      rules: ['leak'],
      notifyResolved: true,
      greenhouses: [],
      deliveryError: '',
      deliveryErrorMessage: '',
      deliveryErrorAt: null
    }));
    const cleared = await request(app)
      .put(`/api/v1/users/me/telegram/links/${LINK_ID}`)
      .set('Authorization', `Bearer ${makeAccessToken(USER_A)}`)
      .send({ alertsEnabled: true });
    expect(cleared.statusCode).toBe(200);
    expect(cleared.body.deliveryError).toBe('');
    expect(updateOneSpy.mock.calls[0][1].$set).toMatchObject({
      alertsEnabled: true,
      deliveryError: '',
      deliveryErrorMessage: '',
      deliveryErrorAt: null
    });

    // Active alert targets exclude links with deliveryError.
    const findSpy = jest.spyOn(TelegramLink, 'find').mockReturnValueOnce(mockQuery([]));
    await request(app)
      .get('/internal/telegram/targets')
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(findSpy.mock.calls[0][0]).toEqual({
      alertsEnabled: true,
      $or: [{ deliveryError: '' }, { deliveryError: { $exists: false } }]
    });
  });

  test('internal user chats lists a user\'s linked chats and refuses missing or inactive users', async () => {
    const noSecret = await request(app).get(`/internal/telegram/users/${USER_A}/chats`);
    expect(noSecret.statusCode).toBe(401);

    const viaGateway = await request(app)
      .get(`/internal/telegram/users/${USER_A}/chats`)
      .set('X-Telegram-Auth-Secret', SECRET)
      .set('X-Gateway-Service', 'user-auth');
    expect(viaGateway.statusCode).toBe(403);

    const badId = await request(app)
      .get('/internal/telegram/users/not-an-id/chats')
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(badId.statusCode).toBe(404);

    jest.spyOn(User, 'findById').mockReturnValue(mockQuery({ _id: USER_A, isActive: true, role: 'admin' }));
    const findSpy = jest.spyOn(TelegramLink, 'find').mockReturnValue(mockQuery([
      { chatId: '555' },
      { chatId: '-100999' },
      { chatId: '555' },
      { chatId: 'garbage' }
    ]));
    const ok = await request(app)
      .get(`/internal/telegram/users/${USER_A}/chats`)
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(ok.statusCode).toBe(200);
    expect(ok.body).toEqual({ chatIds: ['555', '-100999'] });
    expect(findSpy).toHaveBeenCalledWith({ userId: USER_A });

    User.findById.mockReturnValue(mockQuery({ _id: USER_B, isActive: false, role: 'user' }));
    const inactive = await request(app)
      .get(`/internal/telegram/users/${USER_B}/chats`)
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(inactive.statusCode).toBe(403);

    User.findById.mockReturnValue(mockQuery(null));
    const missing = await request(app)
      .get(`/internal/telegram/users/${USER_B}/chats`)
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(missing.statusCode).toBe(404);
  });
});
