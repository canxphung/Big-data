const request = require('supertest');
const mongoose = require('mongoose');
const app = require('../src/app');
const User = require('../src/core/users/user.model');
const Role = require('../src/core/auth/role.model');
const Permission = require('../src/core/auth/permission.model');
const config = require('../src/infrastructure/config');
const { generateAccessToken } = require('../src/core/auth/jwt.utils');

// Quyền như seed-permissions.js: admin có user:manage, manager chỉ có user:create và user:update.
describe('User API privilege fields', () => {
  const suffix = new mongoose.Types.ObjectId().toString();
  const created = { users: [], roles: [], permissions: [] };
  let plain;
  let manager;
  let admin;
  let target;
  let adminRole;
  let managePermission;

  const usersUrl = (id = '') => `${config.apiPrefix}/users${id ? `/${id}` : ''}`;
  const tokenFor = (user) => `Bearer ${generateAccessToken(user)}`;

  const permission = async (action) => {
    const existing = await Permission.findOne({ resource: 'user', action });
    if (existing) return existing;
    const doc = await new Permission({
      name: `user:${action}:${suffix}`,
      description: `test user:${action}`,
      resource: 'user',
      action
    }).save();
    created.permissions.push(doc._id);
    return doc;
  };

  const role = async (name, permissions) => {
    const doc = await new Role({
      name: `${name}-${suffix}`,
      description: `test ${name}`,
      permissions: permissions.map((p) => p._id)
    }).save();
    created.roles.push(doc._id);
    return doc;
  };

  const user = async (key, fields) => {
    const doc = await new User({
      email: `${key}-${suffix}@example.com`,
      password: 'password123',
      firstName: key,
      lastName: 'Test',
      ...fields
    }).save();
    created.users.push(doc._id);
    return doc;
  };

  beforeAll(async () => {
    if (!/auth_(test|ci)_/.test(config.db.mongo.uri || '')) {
      throw new Error('User tests require a disposable auth_test_* or auth_ci_* database');
    }
    await mongoose.connect(config.db.mongo.uri);
    const [create, update, manage] = await Promise.all(
      ['create', 'update', 'manage'].map(permission)
    );
    managePermission = manage;
    adminRole = await role('admin', [create, update, manage]);
    const managerRole = await role('manager', [create, update]);
    plain = await user('plain', { role: 'user' });
    manager = await user('manager', { role: 'manager', roles: [managerRole._id] });
    admin = await user('admin', { role: 'admin', roles: [adminRole._id] });
    target = await user('target', { role: 'user' });
  });

  afterAll(async () => {
    await User.deleteMany({ email: { $regex: `-${suffix}@example\\.com$` } });
    await Role.deleteMany({ _id: { $in: created.roles } });
    await Permission.deleteMany({ _id: { $in: created.permissions } });
    await mongoose.connection.close();
  });

  test('A plain user cannot make themselves admin', async () => {
    const response = await request(app)
      .put(usersUrl(plain._id))
      .set('Authorization', tokenFor(plain))
      .send({ role: 'admin' });

    expect(response.statusCode).toBe(403);
    expect(response.body.error).toMatch(/user:manage/);
    expect((await User.findById(plain._id)).role).toBe('user');
  });

  test('A plain user cannot give themselves RBAC roles or custom permissions', async () => {
    for (const body of [{ roles: [adminRole._id] }, { customPermissions: [managePermission._id] }]) {
      const response = await request(app)
        .put(usersUrl(plain._id))
        .set('Authorization', tokenFor(plain))
        .send(body);

      expect(response.statusCode).toBe(403);
    }
    const stored = await User.findById(plain._id);
    expect(stored.roles).toHaveLength(0);
    expect(stored.customPermissions).toHaveLength(0);
  });

  test('A plain user cannot change their own active flag', async () => {
    const response = await request(app)
      .put(usersUrl(plain._id))
      .set('Authorization', tokenFor(plain))
      .send({ isActive: false });

    expect(response.statusCode).toBe(403);
    expect((await User.findById(plain._id)).isActive).toBe(true);
  });

  test('A plain user can still edit their profile when the form echoes their current role', async () => {
    const response = await request(app)
      .put(usersUrl(plain._id))
      .set('Authorization', tokenFor(plain))
      .send({ firstName: 'Renamed', phoneNumber: '0900000000', role: 'user', isActive: true, lastLogin: new Date(0) });

    expect(response.statusCode).toBe(200);
    expect(response.body).toHaveProperty('firstName', 'Renamed');
    expect(response.body).toHaveProperty('phoneNumber', '0900000000');
    const stored = await User.findById(plain._id);
    expect(stored.role).toBe('user');
    expect(stored.lastLogin).toBeUndefined();
  });

  test('Passwords cannot be set through the profile update', async () => {
    const before = (await User.findById(plain._id)).password;
    const response = await request(app)
      .put(usersUrl(plain._id))
      .set('Authorization', tokenFor(plain))
      .send({ password: 'newpassword123' });

    expect(response.statusCode).toBe(400);
    expect((await User.findById(plain._id)).password).toBe(before);
  });

  test('A manager can edit another user but cannot promote anyone', async () => {
    const edit = await request(app)
      .put(usersUrl(target._id))
      .set('Authorization', tokenFor(manager))
      .send({ lastName: 'Edited' });
    expect(edit.statusCode).toBe(200);
    expect(edit.body).toHaveProperty('lastName', 'Edited');

    for (const id of [manager._id, target._id]) {
      const promote = await request(app)
        .put(usersUrl(id))
        .set('Authorization', tokenFor(manager))
        .send({ role: 'admin' });
      expect(promote.statusCode).toBe(403);
    }
    expect((await User.findById(manager._id)).role).toBe('manager');
    expect((await User.findById(target._id)).role).toBe('user');
  });

  test('A manager can create plain users but not admins', async () => {
    const email = `made-by-manager-${suffix}@example.com`;
    const asAdmin = await request(app)
      .post(usersUrl())
      .set('Authorization', tokenFor(manager))
      .send({ email, password: 'Passw0rd!new', firstName: 'New', lastName: 'Admin', role: 'admin' });
    expect(asAdmin.statusCode).toBe(403);
    expect(await User.findOne({ email })).toBeNull();

    const asUser = await request(app)
      .post(usersUrl())
      .set('Authorization', tokenFor(manager))
      .send({ email, password: 'Passw0rd!new', firstName: 'New', lastName: 'User', role: 'user' });
    expect(asUser.statusCode).toBe(201);
    expect((await User.findOne({ email })).role).toBe('user');
  });

  test('An admin can change role and active flag, and create managers', async () => {
    const response = await request(app)
      .put(usersUrl(target._id))
      .set('Authorization', tokenFor(admin))
      .send({ role: 'manager', isActive: false });

    expect(response.statusCode).toBe(200);
    const stored = await User.findById(target._id);
    expect(stored.role).toBe('manager');
    expect(stored.isActive).toBe(false);

    const email = `made-by-admin-${suffix}@example.com`;
    const createdUser = await request(app)
      .post(usersUrl())
      .set('Authorization', tokenFor(admin))
      .send({ email, password: 'Passw0rd!new', firstName: 'New', lastName: 'Manager', role: 'manager' });
    expect(createdUser.statusCode).toBe(201);
    expect((await User.findOne({ email })).role).toBe('manager');
  });
});
