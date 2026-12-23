// Tên vai trò của một người dùng, để giao diện ẩn/hiện chức năng (hasRole) và hiển thị.
//
// Nguồn chuẩn là trường `role` (user | manager | admin): auth ghi nó vào JWT và gateway dựa vào đó để cho ghi vào core
// (CORE_WRITE_ROLES, mặc định admin,manager). Mảng `roles` là liên kết tới vai trò RBAC; GET /users/{id} trả các phần tử
// dạng ObjectId khi chưa populate, nên chỉ lấy tên từ object có `name` hoặc chuỗi không phải ObjectId. Trước đây mảng này
// được ưu tiên và ObjectId bị coi là tên vai trò, nên tài khoản manager/admin bị ẩn nút điều khiển bơm.
const OBJECT_ID = /^[0-9a-f]{24}$/i;

export function roleNames(user) {
  const names = [];
  const add = (name) => {
    if (typeof name === 'string' && name.trim() && !OBJECT_ID.test(name) && !names.includes(name.trim())) {
      names.push(name.trim());
    }
  };
  if (!user || typeof user !== 'object') return names;
  add(user.role);
  for (const item of Array.isArray(user.roles) ? user.roles : []) {
    add(typeof item === 'string' ? item : item?.name);
  }
  return names;
}

// Quyền mặc định của từng vai trò khi tài khoản không có quyền riêng, ghi bằng TÊN KHÓA của PERMISSIONS
// (utils/constants.js; contexts/authContextStore.js đổi ra giá trị). Mọi vai trò trong enum User.role của auth phải có
// mặt: thiếu thì mọi mục menu và trang bọc PermissionGate bị ẩn với vai trò đó (manager từng bị như vậy). Khớp backend
// (services/auth seed-permissions): manager có mọi quyền trừ xóa và quản trị người dùng/vai trò/quyền; gateway cũng cho
// manager ghi vào core (CORE_WRITE_ROLES), nên manager điều khiển được thiết bị.
const USER_PERMISSION_KEYS = ["VIEW_DASHBOARD", "VIEW_REPORTS", "MANAGE_SCHEDULES", "VIEW_SETTINGS", "EDIT_PROFILE"];

export const ROLE_PERMISSION_KEYS = {
  admin: ["ADMIN_ACCESS", "MANAGE_USERS", "MANAGE_DEVICES", ...USER_PERMISSION_KEYS, "MANAGE_ROLES", "MANAGE_PERMISSIONS"],
  manager: [...USER_PERMISSION_KEYS, "MANAGE_DEVICES"],
  user: USER_PERMISSION_KEYS,
  customer: ["VIEW_DASHBOARD", "VIEW_REPORTS", "EDIT_PROFILE"],
};

// Vai trò mà gateway cho ghi vào core (CORE_WRITE_ROLES, mặc định admin,manager): bật/tắt bơm, sửa lịch, cấu hình tưới
// tự động. Giao diện ẩn/hiện nút ghi theo đúng danh sách này; đừng dựa vào quyền chi tiết (ví dụ device:configure) mà
// không vai trò mặc định nào có, vì nút sẽ bị ẩn với mọi người.
export const CORE_WRITE_ROLES = ['admin', 'manager'];

export function canWriteCore(hasRole) {
  return typeof hasRole === 'function' && CORE_WRITE_ROLES.some((role) => Boolean(hasRole(role)));
}
