/**
 * Tạo hoặc nâng quyền một tài khoản admin, không xóa dữ liệu nào (khác seed.js).
 *
 *   docker compose --profile bigdata exec \
 *     -e ADMIN_EMAIL=you@example.com -e ADMIN_PASSWORD='…' \
 *     user_auth_service npm run create-admin
 *
 * - Email chưa có: tạo user role `admin`.
 * - Email đã có: đặt role `admin` và kích hoạt; chỉ đổi mật khẩu khi ADMIN_RESET_PASSWORD=true.
 * Không in mật khẩu ra log. Chạy lại nhiều lần cho cùng kết quả.
 */
const mongoose = require('mongoose');
const User = require('../../core/users/user.model');
const { connectToDatabase } = require('./connection');

const MIN_ADMIN_PASSWORD_LENGTH = 12;

const fail = (message) => {
  console.error(`create-admin: ${message}`);
  process.exit(1);
};

const createAdmin = async () => {
  const email = (process.env.ADMIN_EMAIL || '').trim().toLowerCase();
  const password = process.env.ADMIN_PASSWORD || '';
  const resetPassword = process.env.ADMIN_RESET_PASSWORD === 'true';

  if (!email || !email.includes('@')) {
    fail('ADMIN_EMAIL is required');
  }

  await connectToDatabase();
  try {
    let user = await User.findOne({ email });
    if (!user && password.length < MIN_ADMIN_PASSWORD_LENGTH) {
      fail(`ADMIN_PASSWORD must be at least ${MIN_ADMIN_PASSWORD_LENGTH} characters`);
    }
    if (user && resetPassword && password.length < MIN_ADMIN_PASSWORD_LENGTH) {
      fail(`ADMIN_PASSWORD must be at least ${MIN_ADMIN_PASSWORD_LENGTH} characters`);
    }

    let action;
    if (!user) {
      user = new User({
        email,
        password,
        firstName: process.env.ADMIN_FIRST_NAME || 'Admin',
        lastName: process.env.ADMIN_LAST_NAME || 'User',
        role: 'admin',
        isActive: true
      });
      action = 'created';
    } else {
      user.role = 'admin';
      user.isActive = true;
      if (resetPassword) {
        user.password = password; // pre-save hook băm lại
      }
      action = resetPassword ? 'promoted, password reset' : 'promoted';
    }
    await user.save();
    console.log(`create-admin: ${email} ${action} (role=admin)`);
  } finally {
    await mongoose.connection.close();
  }
};

createAdmin()
  .then(() => process.exit(0))
  .catch((error) => fail(error.message));
