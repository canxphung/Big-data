import test from 'node:test';
import assert from 'node:assert/strict';
import { roleNames } from '../src/utils/roles.js';

// Dạng GET /users/{id} trả cho tài khoản manager trên server: `roles` là ObjectId của vai trò RBAC, chưa populate.
const manager = { _id: '6b286cea0000000000000001', role: 'manager', roles: ['6b286cea0000000000000002'], customPermissions: [] };

test('role là nguồn chuẩn, ObjectId trong roles không bị coi là tên vai trò', () => {
  assert.deepEqual(roleNames(manager), ['manager']);
  assert.deepEqual(roleNames({ ...manager, role: 'admin' }), ['admin']);
});

test('roles đã populate hoặc là tên thì được giữ, không lặp', () => {
  assert.deepEqual(roleNames({ role: 'manager', roles: [{ _id: 'x', name: 'manager' }, { name: 'operator' }] }), ['manager', 'operator']);
  assert.deepEqual(roleNames({ roles: ['admin'] }), ['admin']);
});

test('thiếu dữ liệu thì không có vai trò nào', () => {
  for (const user of [null, undefined, {}, { roles: null }, { role: '', roles: ['6b286cea0000000000000002', null, {}] }]) {
    assert.deepEqual(roleNames(user), []);
  }
});
