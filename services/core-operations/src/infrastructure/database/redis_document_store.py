"""Hierarchical (path-based) document storage in Redis.

All paths share one JSON tree so parent/child writes are consistent. WATCH
serializes concurrent mutations. Redis AOF/volume and backup are still required
for durability; this implementation is intended for small configuration and
history datasets, not high-volume telemetry: every read, whatever the path, loads
and decodes the whole tree. Histories therefore keep only their newest entries.
"""
import copy
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Tuple

from redis.exceptions import WatchError

HISTORY_KEEP = 200  # bản ghi mới nhất giữ lại cho mỗi danh sách lịch sử


class RedisDocumentStore:
    KEY = "core:document_store:v1"

    def __init__(self, base_path: str = "", redis_client: Any = None):
        if redis_client is None:
            from src.infrastructure.database.connections import get_redis_client
            redis_client = get_redis_client()
        self.redis_client = redis_client
        self.base_path = base_path or ""

    def _parts(self, path):
        return [part for part in (self.base_path + "/" + (path or "")).split("/") if part]

    @staticmethod
    def _read(root, parts):
        for part in parts:
            if not isinstance(root, dict) or part not in root:
                return None
            root = root[part]
        return root

    @staticmethod
    def _write(root, parts, value):
        if not parts:
            return value
        if not isinstance(root, dict):
            root = {}
        current = root
        for part in parts[:-1]:
            if not isinstance(current.get(part), dict):
                current[part] = {}
            current = current[part]
        if value is None:
            current.pop(parts[-1], None)
        else:
            current[parts[-1]] = value
        return root

    def _mutate(self, operation):
        client = self.redis_client.redis
        while True:
            with client.pipeline() as pipe:
                try:
                    pipe.watch(self.KEY)
                    raw = pipe.get(self.KEY)
                    root = json.loads(raw) if raw else {}
                    result, root = operation(root)
                    pipe.multi()
                    pipe.set(self.KEY, json.dumps(root, ensure_ascii=False))
                    pipe.execute()
                    return result
                except WatchError:
                    continue

    def transact(self, path: str, operation: Callable[[Any], Tuple[Any, Any]]) -> Any:
        """Đọc, kiểm tra và ghi `path` trong cùng một giao dịch WATCH.

        `operation(giá trị hiện tại)` nhận một bản sao và trả `(kết quả, giá trị mới)`. Nếu người khác ghi trước khi
        giao dịch xong, `operation` chạy lại trên dữ liệu mới, nên mọi kiểm tra (trùng mã, phiên bản) đều dựa trên
        đúng dữ liệu được ghi. Ngoại lệ trong `operation` hủy giao dịch, không ghi gì.
        """
        parts = self._parts(path)

        def apply(root):
            result, value = operation(copy.deepcopy(self._read(root, parts)))
            return result, self._write(root, parts, value)
        return self._mutate(apply)

    def get(self, path: str, default: Any = None) -> Any:
        raw = self.redis_client.redis.get(self.KEY)
        value = self._read(json.loads(raw) if raw else {}, self._parts(path))
        return default if value is None else value

    def set(self, path: str, data: Any) -> None:
        self._mutate(lambda root: (None, self._write(root, self._parts(path), data)))

    def update(self, path: str, data: Dict[str, Any]) -> None:
        def apply(root):
            parts = self._parts(path)
            for relative_path, value in data.items():
                root = self._write(root, parts + [p for p in relative_path.split("/") if p], value)
            return None, root
        self._mutate(apply)

    def push(self, path: str, data: Any, keep: int = HISTORY_KEEP) -> str:
        """Thêm vào danh sách ở `path`, chỉ giữ `keep` phần tử mới nhất (id bắt đầu bằng thời gian nên xếp được)."""
        item_id = f"{time.time_ns():020d}_{uuid.uuid4().hex}"

        def append(items):
            items = items if isinstance(items, dict) else {}
            items[item_id] = data
            return item_id, {key: items[key] for key in sorted(items)[-keep:]}
        return self.transact(path, append)

    def move_out(self, path: str, key: str, ttl_s: int) -> bool:
        """Chuyển nhánh `path` ra key Redis riêng, tự hết hạn sau `ttl_s`. False nếu nhánh không tồn tại."""
        client, parts = self.redis_client.redis, self._parts(path)
        while True:
            with client.pipeline() as pipe:
                try:
                    pipe.watch(self.KEY)
                    raw = pipe.get(self.KEY)
                    root = json.loads(raw) if raw else {}
                    branch = self._read(root, parts)
                    if branch is None:
                        return False
                    pipe.multi()
                    pipe.set(key, json.dumps(branch, ensure_ascii=False), ex=ttl_s)
                    pipe.set(self.KEY, json.dumps(self._write(root, parts, None), ensure_ascii=False))
                    pipe.execute()
                    return True
                except WatchError:
                    continue

    def delete(self, path: str) -> None:
        self.set(path, None)

    def store_irrigation_event(self, event_data: Dict[str, Any]) -> str:
        event_data.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        return self.push("irrigation_events", event_data)

    def get_irrigation_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        return self._history("irrigation_events", limit)

    def _history(self, path: str, limit: int) -> List[Dict[str, Any]]:
        if limit <= 0:
            return []
        data = self.get(path, {})
        if not isinstance(data, dict):
            return []
        result = []
        for key in sorted(data)[-limit:]:
            value = data[key]
            entry = dict(value) if isinstance(value, dict) else {"value": value}
            entry["id"] = key
            result.append(entry)
        return sorted(result, key=lambda entry: entry.get("timestamp", ""), reverse=True)
