const request = require('supertest');
const mongoose = require('mongoose');
const app = require('../src/app');
const User = require('../src/core/users/user.model');
const config = require('../src/infrastructure/config');
const { generateAccessToken } = require('../src/core/auth/jwt.utils');

describe('User API authorization', () => {
  let testUser;
  let accessToken;
  let userId;

  beforeAll(async () => {
    if (!/auth_(test|ci)_/.test(config.db.mongo.uri || '')) {
      throw new Error('User tests require a disposable auth_test_* or auth_ci_* database');
    }
    await mongoose.connect(config.db.mongo.uri);
    testUser = await new User({
      email: 'user-api-test@example.com',
      password: 'password123',
      firstName: 'Test',
      lastName: 'User',
      role: 'user'
    }).save();
    userId = testUser._id.toString();
    accessToken = generateAccessToken(testUser);
  });

  afterAll(async () => {
    await User.findByIdAndDelete(testUser._id);
    await mongoose.connection.close();
  });

  test('Rejects user creation without the create permission', async () => {
    const response = await request(app)
      .post(`${config.apiPrefix}/users`)
      .set('Authorization', `Bearer ${accessToken}`)
      .send({
        email: 'another@example.com',
        password: 'password123',
        firstName: 'Another',
        lastName: 'User',
        role: 'user'
      });

    expect(response.statusCode).toBe(403);
  });

  test('Rejects listing users without the read permission', async () => {
    const response = await request(app)
      .get(`${config.apiPrefix}/users`)
      .set('Authorization', `Bearer ${accessToken}`);

    expect(response.statusCode).toBe(403);
  });

  test('Allows a user to read their own profile', async () => {
    const response = await request(app)
      .get(`${config.apiPrefix}/users/${userId}`)
      .set('Authorization', `Bearer ${accessToken}`);

    expect(response.statusCode).toBe(200);
    expect(response.body).toHaveProperty('_id', userId);
    expect(response.body).toHaveProperty('email', 'user-api-test@example.com');
    expect(response.body).not.toHaveProperty('password');
  });

  test('Allows a user to update their own profile without rehashing the password', async () => {
    const passwordBefore = testUser.password;
    const response = await request(app)
      .put(`${config.apiPrefix}/users/${userId}`)
      .set('Authorization', `Bearer ${accessToken}`)
      .send({ firstName: 'Updated', lastName: 'Name' });

    expect(response.statusCode).toBe(200);
    expect(response.body).toHaveProperty('firstName', 'Updated');
    expect(response.body).toHaveProperty('lastName', 'Name');
    expect(response.body).not.toHaveProperty('password');
    const stored = await User.findById(userId);
    expect(stored.password).toBe(passwordBefore);
  });

  test('Rejects reading another user profile', async () => {
    const response = await request(app)
      .get(`${config.apiPrefix}/users/${new mongoose.Types.ObjectId()}`)
      .set('Authorization', `Bearer ${accessToken}`);

    expect(response.statusCode).toBe(403);
  });

  test('Rejects deactivation without the manage permission', async () => {
    const response = await request(app)
      .put(`${config.apiPrefix}/users/${userId}/deactivate`)
      .set('Authorization', `Bearer ${accessToken}`);

    expect(response.statusCode).toBe(403);
  });

  test('Rejects activation without the manage permission', async () => {
    const response = await request(app)
      .put(`${config.apiPrefix}/users/${userId}/activate`)
      .set('Authorization', `Bearer ${accessToken}`);

    expect(response.statusCode).toBe(403);
  });

  test('Rejects deletion without the delete permission', async () => {
    const response = await request(app)
      .delete(`${config.apiPrefix}/users/${userId}`)
      .set('Authorization', `Bearer ${accessToken}`);

    expect(response.statusCode).toBe(403);
  });

  test('Rejects requests without a token', async () => {
    const response = await request(app).get(`${config.apiPrefix}/users/${userId}`);

    expect(response.statusCode).toBe(401);
  });
});
