"""Fail nhanh nếu thiếu runtime/dependency của core; không đọc file credentials."""
import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def main():
    missing_dirs = [path for path in ("src/api", "src/core", "src/adapters", "src/infrastructure", "config")
                    if not (ROOT / path).is_dir()]
    assert not missing_dirs, f"Thiếu thư mục: {missing_dirs}"
    packages = ("fastapi", "uvicorn", "dotenv", "redis", "firebase_admin", "pydantic")
    missing = [package for package in packages if importlib.util.find_spec(package) is None]
    assert not missing, f"Thiếu dependency: {missing}"


if __name__ == "__main__":
    main()
