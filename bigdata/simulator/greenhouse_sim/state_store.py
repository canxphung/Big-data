"""Lưu bền trạng thái lệnh của bơm (như flash/NVS của vi điều khiển) để chống trùng qua restart.

File JSON: với mỗi bơm do core điều khiển, các `command_id` đã xử lý kèm nguyên văn kết quả đã gửi,
lệnh gần nhất và thời điểm tự tắt (`off_at`). Ghi atomic: file tạm → fsync → rename → fsync thư mục,
nên mất điện giữa chừng chỉ để lại bản cũ hoặc bản mới, không có bản dở.

File hỏng hoặc khác phiên bản: đổi tên thành `<file>.corrupt` để giữ lại xem, rồi chạy với trạng thái
rỗng (log ERROR). Không im lặng ghi đè.
"""
import json
import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

STATE_VERSION = 1


class CommandStateStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> Optional[dict]:
        if not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != STATE_VERSION or not isinstance(data.get("pumps"), dict):
                raise ValueError(f"không phải trạng thái phiên bản {STATE_VERSION}")
            return data
        except (OSError, ValueError) as exc:
            aside = self.path.with_name(self.path.name + ".corrupt")
            os.replace(self.path, aside)
            logger.error("Trạng thái lệnh %s không đọc được (%s); đã chuyển sang %s, chạy với trạng thái rỗng "
                         "(lệnh gửi lại sau restart có thể bị chạy lại)", self.path, exc, aside)
            return None

    def save(self, snapshot: dict) -> None:
        """Ghi bền trước khi phản hồi lệnh. Lỗi ghi được ném ra: không phản hồi điều chưa lưu được."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(snapshot, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)
        directory = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
