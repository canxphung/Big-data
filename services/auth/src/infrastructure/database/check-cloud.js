// `make cloud-check CLOUD=mongo`: chỉ đăng nhập/PING, không tạo collection, index, user hay seed dữ liệu.
// Không import config/connection của server để tránh log URI hoặc chạy lifecycle của ứng dụng.
const mongoose = require('mongoose');

const check = async () => {
  if (!process.env.MONGODB_URI) {
    console.error('MongoDB: MONGODB_URI chưa điền');
    process.exitCode = 1;
    return;
  }

  try {
    await mongoose.connect(process.env.MONGODB_URI, {
      serverSelectionTimeoutMS: 10000,
      connectTimeoutMS: 10000,
      socketTimeoutMS: 10000,
      autoCreate: false,
      autoIndex: false
    });
    await mongoose.connection.db.admin().ping();
    console.log('MongoDB: đăng nhập và PING thành công (chỉ đọc)');
  } catch (error) {
    // URI chứa mật khẩu: chỉ báo loại lỗi, không in message/stack/URI.
    console.error(`MongoDB chưa kết nối được (${error.name})`);
    process.exitCode = 1;
  } finally {
    await mongoose.disconnect();
  }
};

check().catch(() => {
  console.error('MongoDB: kiểm tra kết nối không hoàn tất');
  process.exitCode = 1;
});
