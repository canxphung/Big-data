const userRepository = require('./user.repository');
const authorizationService = require('../auth/authorization.service');

// Trường hồ sơ: chủ tài khoản hoặc người có quyền user:update được sửa qua PUT /users/:id.
const PROFILE_FIELDS = ['email', 'firstName', 'lastName', 'phoneNumber', 'address', 'profileImage'];

// Trường cấp quyền: chỉ người có quyền user:manage được đặt hoặc đổi, giống các route
// /users/:id/roles, /users/:id/permissions, /users/:id/activate và /users/:id/deactivate.
const PRIVILEGED_FIELDS = ['role', 'roles', 'customPermissions', 'isActive'];

// Giá trị mặc định khi tạo người dùng (khớp user.model.js): đặt đúng giá trị này thì không cần user:manage.
const PRIVILEGED_DEFAULTS = { role: 'user', roles: [], customPermissions: [], isActive: true };

const httpError = (status, message) => Object.assign(new Error(message), { status });

const idOf = (value) => String(value && value._id ? value._id : value);

const sameValue = (current, next) => {
  if (Array.isArray(current) || Array.isArray(next)) {
    if (!Array.isArray(current) || !Array.isArray(next) || current.length !== next.length) {
      return false;
    }
    const a = current.map(idOf).sort();
    const b = next.map(idOf).sort();
    return a.every((value, i) => value === b[i]);
  }
  return String(current) === String(next);
};

/**
 * Trả về các trường cấp quyền mà request muốn đổi khác giá trị hiện có,
 * và ném 403 nếu người gửi không có quyền user:manage.
 */
const assertCanChangePrivileges = async (current, data, actorId) => {
  const changed = PRIVILEGED_FIELDS.filter(
    (field) => data[field] !== undefined && !sameValue(current[field], data[field])
  );
  if (changed.length === 0) {
    return changed;
  }
  const canManage = actorId
    ? await authorizationService.checkUserPermission(actorId, 'user', 'manage')
    : false;
  if (!canManage) {
    throw httpError(403, `Changing ${changed.join(', ')} requires the user:manage permission`);
  }
  return changed;
};

/**
 * Service xử lý logic nghiệp vụ người dùng
 */
class UserService {
  /**
   * Lấy danh sách người dùng với phân trang
   * @param {Object} query - Truy vấn từ request
   * @returns {Promise<Object>} Danh sách người dùng và thông tin phân trang
   */
  async getUsers(query = {}) {
    const { page, limit, role, isActive, search } = query;
    
    // Xây dựng filter dựa trên query
    const filter = {};
    
    if (role) filter.role = role;
    if (isActive !== undefined) filter.isActive = isActive === 'true';
    
    // Nếu có từ khóa tìm kiếm, gọi phương thức search
    if (search) {
      return userRepository.search(search, { page, limit });
    }
    
    // Nếu không, lấy tất cả theo filter
    return userRepository.findAll(filter, { page, limit });
  }
  
  /**
   * Lấy thông tin chi tiết người dùng
   * @param {String} id - ID người dùng
   * @returns {Promise<Object>} Thông tin người dùng
   */
  async getUserById(id) {
    const user = await userRepository.findById(id);
    
    if (!user) {
      throw new Error('User not found');
    }
    
    return user;
  }
  
  /**
   * Tạo người dùng mới
   * @param {Object} userData - Dữ liệu người dùng
   * @param {Object} [options]
   * @param {String} [options.actorId] - ID người gửi request; tạo tài khoản có role hoặc quyền khác mặc định cần user:manage
   * @returns {Promise<Object>} Người dùng đã tạo
   */
  async createUser(userData, { actorId } = {}) {
    await assertCanChangePrivileges(PRIVILEGED_DEFAULTS, userData, actorId);

    // Kiểm tra email đã tồn tại chưa
    const existingUser = await userRepository.findByEmail(userData.email);
    
    if (existingUser) {
      throw new Error('Email already in use');
    }
    
    // Tạo người dùng mới
    return userRepository.create(userData);
  }
  
  /**
   * Cập nhật thông tin người dùng
   * @param {String} id - ID người dùng
   * @param {Object} updateData - Dữ liệu cần cập nhật
   * @param {Object} [options]
   * @param {String} [options.actorId] - ID người gửi request; đổi role, roles, customPermissions hay isActive cần user:manage
   * @returns {Promise<Object>} Người dùng đã cập nhật
   */
  async updateUser(id, updateData, { actorId } = {}) {
    // Kiểm tra người dùng tồn tại
    const user = await userRepository.findById(id);
    
    if (!user) {
      throw new Error('User not found');
    }
    
    // Chỉ ghi các trường được phép. Mật khẩu không nằm trong danh sách: findByIdAndUpdate bỏ qua
    // hook băm, nên mật khẩu chỉ đổi qua /users/change-password. Trường cấp quyền gửi kèm nhưng
    // không đổi giá trị thì bỏ qua, để form gửi lại cả hồ sơ không bị chặn.
    const changes = {};
    for (const field of PROFILE_FIELDS) {
      if (updateData[field] !== undefined) {
        changes[field] = updateData[field];
      }
    }
    const privileged = await assertCanChangePrivileges(user, updateData, actorId);
    for (const field of privileged) {
      changes[field] = updateData[field];
    }

    // Không cho phép cập nhật email thành email đã tồn tại của người dùng khác
    if (changes.email && changes.email !== user.email) {
      const existingUser = await userRepository.findByEmail(changes.email);
      
      if (existingUser) {
        throw new Error('Email already in use');
      }
    }

    return userRepository.update(id, changes);
  }
  
  /**
   * Thay đổi mật khẩu người dùng
   * @param {String} id - ID người dùng
   * @param {String} currentPassword - Mật khẩu hiện tại
   * @param {String} newPassword - Mật khẩu mới
   * @returns {Promise<Object>} Kết quả thay đổi
   */
  async changePassword(id, currentPassword, newPassword) {
    // Tìm người dùng
    const user = await userRepository.findById(id);
    
    if (!user) {
      throw new Error('User not found');
    }
    
    // Kiểm tra mật khẩu hiện tại
    const isMatch = await user.comparePassword(currentPassword);
    
    if (!isMatch) {
      throw new Error('Current password is incorrect');
    }
    
    // Thay đổi mật khẩu
    user.password = newPassword;
    await user.save();
    
    return { success: true, message: 'Password changed successfully' };
  }
  
  /**
   * Vô hiệu hóa tài khoản người dùng
   * @param {String} id - ID người dùng
   * @returns {Promise<Object>} Người dùng đã cập nhật
   */
  async deactivateUser(id) {
    const user = await userRepository.findById(id);
    
    if (!user) {
      throw new Error('User not found');
    }
    
    return userRepository.deactivate(id);
  }
  
  /**
   * Kích hoạt tài khoản người dùng
   * @param {String} id - ID người dùng
   * @returns {Promise<Object>} Người dùng đã cập nhật
   */
  async activateUser(id) {
    const user = await userRepository.findById(id);
    
    if (!user) {
      throw new Error('User not found');
    }
    
    return userRepository.activate(id);
  }
  
  /**
   * Xóa người dùng (cẩn thận với thao tác này)
   * @param {String} id - ID người dùng
   * @returns {Promise<Object>} Kết quả xóa
   */
  async deleteUser(id) {
    const user = await userRepository.findById(id);
    
    if (!user) {
      throw new Error('User not found');
    }
    
    // Thường nên sử dụng soft delete (deactivateUser) thay vì xóa hoàn toàn
    return userRepository.delete(id);
  }
  // user.service.js - Thêm method này nếu chưa có
  async getUserByEmail(email) {
    return userRepository.findByEmail(email);
  }
}

module.exports = new UserService();