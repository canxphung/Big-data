const mongoose = require('mongoose');
const jwt = require('jsonwebtoken');
const request = require('supertest');
const app = require('../src/app');
const User = require('../src/core/users/user.model');
const { TelegramLink, TelegramLinkCode } = require('../src/core/telegram/telegram.models');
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

    // No conflict -> atomically consumes code and upserts link.
    jest.spyOn(TelegramLink, 'findOne').mockReturnValueOnce(mockQuery(null));
    jest.spyOn(TelegramLinkCode, 'findOneAndUpdate').mockReturnValue(mockQuery({ _id: CODE_ID, userId: USER_A }));
    jest.spyOn(TelegramLink, 'findOneAndUpdate').mockReturnValue(mockQuery({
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

    jest.spyOn(TelegramLink, 'findOneAndDelete').mockReturnValue(mockQuery({ _id: LINK_ID }));
    const unlinked = await request(app)
      .post('/internal/telegram/unlink')
      .set('X-Telegram-Auth-Secret', SECRET)
      .send({ telegramUserId: '777', chatId: '-100999' });
    expect(unlinked.statusCode).toBe(200);
    expect(unlinked.body).toEqual({ removed: true });
  });
});
