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

// --- Quyền mặc định theo vai trò -------------------------------------------------------------------------------------
import { readFileSync } from 'node:fs';
import { ROLE_PERMISSION_KEYS } from '../src/utils/roles.js';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');
const constants = read('../src/utils/constants.js');
const permissionBlock = constants.slice(constants.indexOf('export const PERMISSIONS'));
const permissionKeys = new Set([...permissionBlock.slice(0, permissionBlock.indexOf('\n};')).matchAll(/^\s+([A-Z_]+):/gm)].map(m => m[1]));
const backendRoles = JSON.parse(read('../../../services/auth/src/core/users/user.model.js')
  .match(/enum:\s*(\[[^\]]*\])/)[1].replace(/'/g, '"'));
const shell = read('../src/components/AppShell.jsx');
const navPermissions = [...new Set([...shell.slice(0, shell.indexOf('const ROUTE_TITLES')).matchAll(/PERMISSIONS\.([A-Z_]+)/g)].map(m => m[1]))];

test('mọi vai trò auth cấp được đều có quyền mặc định ở web', () => {
  assert.deepEqual(backendRoles.filter(role => !(role in ROLE_PERMISSION_KEYS)), []);
});

test('mọi tên quyền đều có trong PERMISSIONS', () => {
  for (const [role, keys] of Object.entries(ROLE_PERMISSION_KEYS)) {
    assert.deepEqual(keys.filter(key => !permissionKeys.has(key)), [], role);
  }
});

test('user, manager, admin thấy đủ mục menu; manager điều khiển thiết bị nhưng không quản trị', () => {
  assert.ok(navPermissions.length >= 4, navPermissions.join(','));
  for (const role of ['user', 'manager', 'admin']) {
    assert.deepEqual(navPermissions.filter(key => !ROLE_PERMISSION_KEYS[role].includes(key)), [], role);
  }
  assert.ok(ROLE_PERMISSION_KEYS.manager.includes('MANAGE_DEVICES'));
  for (const key of ['ADMIN_ACCESS', 'MANAGE_USERS', 'MANAGE_ROLES', 'MANAGE_PERMISSIONS']) {
    assert.ok(!ROLE_PERMISSION_KEYS.manager.includes(key), key);
  }
});
