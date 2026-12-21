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
