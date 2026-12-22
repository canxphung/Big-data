import os
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.database import init_db


def init_database():
    """Khởi tạo tất cả các bảng trong database."""
    print("Đang tạo các bảng trong database...")
    ok = init_db()
    if ok:
        print("✓ Đã tạo bảng sensor_data, irrigation_events, model_metadata, ai_recommendations")
    else:
        print("✗ Khởi tạo database thất bại")


if __name__ == "__main__":
    init_database()
