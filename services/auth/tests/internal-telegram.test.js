const mongoose = require('mongoose');
const request = require('supertest');
const app = require('../src/app');
const User = require('../src/core/users/user.model');

const SECRET = 'unit-test-internal-secret-value';
const VALID_ID = new mongoose.Types.ObjectId().toString();

function mockFindById(result, rejectWith = null) {
  const chain = {
    select: jest.fn().mockReturnThis(),
    lean: rejectWith
      ? jest.fn().mockRejectedValue(rejectWith)
      : jest.fn().mockResolvedValue(result)
  };
  const spy = jest.spyOn(User, 'findById').mockReturnValue(chain);
  return { spy, chain };
}

describe('Internal Telegram user lookup route', () => {
  const originalSecret = process.env.TELEGRAM_AUTH_SECRET;

  beforeEach(() => {
    process.env.TELEGRAM_AUTH_SECRET = SECRET;
  });

  afterEach(() => {
    jest.restoreAllMocks();
    if (originalSecret === undefined) {
      delete process.env.TELEGRAM_AUTH_SECRET;
    } else {
      process.env.TELEGRAM_AUTH_SECRET = originalSecret;
    }
  });

  test('fails closed with 503 when TELEGRAM_AUTH_SECRET is not configured', async () => {
    delete process.env.TELEGRAM_AUTH_SECRET;
    const res = await request(app)
      .get(`/internal/telegram/users/${VALID_ID}`)
      .set('X-Telegram-Auth-Secret', SECRET);

    expect(res.statusCode).toBe(503);
    expect(res.headers['cache-control']).toBe('no-store');
  });

  test('rejects missing or wrong service secret with 401', async () => {
    const missing = await request(app).get(`/internal/telegram/users/${VALID_ID}`);
    expect(missing.statusCode).toBe(401);

    const wrong = await request(app)
      .get(`/internal/telegram/users/${VALID_ID}`)
      .set('X-Telegram-Auth-Secret', 'wrong-secret');
    expect(wrong.statusCode).toBe(401);
  });

  test('rejects requests marked as coming from the API gateway', async () => {
    const res = await request(app)
      .get(`/internal/telegram/users/${VALID_ID}`)
      .set('X-Telegram-Auth-Secret', SECRET)
      .set('X-Gateway-Service', 'user-auth');

    expect(res.statusCode).toBe(403);
  });

  test('is not exposed under /api/v1 prefix used by the gateway proxy', async () => {
    const res = await request(app)
      .get(`/api/v1/internal/telegram/users/${VALID_ID}`)
      .set('X-Telegram-Auth-Secret', SECRET);

    expect(res.statusCode).toBe(404);
  });

  test('returns only isActive and role for an existing user', async () => {
    const { spy, chain } = mockFindById({
      _id: VALID_ID,
      email: 'secret@example.com',
      password: 'hashed-password',
      isActive: true,
      role: 'manager',
      refreshTokens: [{ token: 'should-not-leak' }]
    });

    const res = await request(app)
      .get(`/internal/telegram/users/${VALID_ID}`)
      .set('X-Telegram-Auth-Secret', SECRET);

    expect(res.statusCode).toBe(200);
    expect(res.headers['cache-control']).toBe('no-store');
    expect(res.body).toEqual({ isActive: true, role: 'manager' });
    expect(Object.keys(res.body).sort()).toEqual(['isActive', 'role']);
    expect(spy).toHaveBeenCalledWith(VALID_ID);
    expect(chain.select).toHaveBeenCalledWith({ isActive: 1, role: 1, _id: 0 });
  });

  test('returns inactive user status accurately', async () => {
    mockFindById({ isActive: false, role: 'admin' });

    const res = await request(app)
      .get(`/internal/telegram/users/${VALID_ID}`)
      .set('X-Telegram-Auth-Secret', SECRET);

    expect(res.statusCode).toBe(200);
    expect(res.body).toEqual({ isActive: false, role: 'admin' });
  });

  test('returns 404 for invalid ObjectId format or missing user', async () => {
    const badId = await request(app)
      .get('/internal/telegram/users/not-an-object-id')
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(badId.statusCode).toBe(404);

    mockFindById(null);
    const missing = await request(app)
      .get(`/internal/telegram/users/${VALID_ID}`)
      .set('X-Telegram-Auth-Secret', SECRET);
    expect(missing.statusCode).toBe(404);
  });

  test('returns 500 without leaking internal error details on DB failure', async () => {
    mockFindById(null, new Error('mongo connection secret-detail'));

    const res = await request(app)
      .get(`/internal/telegram/users/${VALID_ID}`)
      .set('X-Telegram-Auth-Secret', SECRET);

    expect(res.statusCode).toBe(500);
    expect(res.body).toEqual({ error: 'Failed to lookup user' });
  });
});
