"""Khóa batch giữa các tiến trình và container trên cùng máy (A06-07, ADR-0013). Không import pyspark.

`flock` trên một file trong volume `batch_state`: scheduler (service `spark_batch`) và mọi `docker compose run
spark_batch ...` (`make batch`, `make b3`, backfill) cùng gắn volume đó, nên chỉ một job batch chạy tại một thời điểm.
Kernel nhả khóa khi tiến trình giữ nó chết (kể cả bị kill -9), nên không có khóa treo cần dọn.

Khóa gắn với open file description: tiến trình con nhận fd qua `pass_fds` cùng giữ khóa. Cha bị kill thì job con
vẫn giữ khóa tới khi xong. Vì vậy `release` chỉ đóng fd của mình, không `LOCK_UN` (sẽ nhả cả phần của con).
"""
import errno
import fcntl
import json
import os
import socket
import time
from datetime import datetime, timezone
from typing import Callable, Mapping, Optional


class BatchLock:
    def __init__(self, path: str):
        self.path = str(path)
        self._fd: Optional[int] = None

    @property
    def fd(self) -> Optional[int]:
        return self._fd

    def acquire(self, owner: Mapping[str, object], wait_s: float = 0.0, poll_s: float = 2.0,
                on_wait: Optional[Callable[[Optional[dict]], None]] = None) -> bool:
        """Giữ khóa; bận thì chờ tối đa `wait_s` giây (gọi `on_wait(chủ khóa)` mỗi lần thử lại). Ghi chủ khóa vào file."""
        if self._fd is not None:
            raise RuntimeError("khóa đang được giữ bởi chính đối tượng này")
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o664)
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES):
                    os.close(fd)
                    raise
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return False
                if on_wait is not None:
                    on_wait(self.holder())
                time.sleep(max(0.0, min(poll_s, deadline - time.monotonic())))
        info = {**owner, "pid": os.getpid(), "host": socket.gethostname(),
                "acquired_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps(info, ensure_ascii=False).encode("utf-8"), 0)
        os.fsync(fd)
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def holder(self) -> Optional[dict]:
        """Chủ khóa nếu khóa đang bị giữ (kể cả bởi chính tiến trình này), ngược lại None."""
        try:
            fd = os.open(self.path, os.O_RDONLY)
        except FileNotFoundError:
            return None
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES):
                    raise
                raw = os.pread(fd, 65536, 0).decode("utf-8", "replace")
                try:
                    return json.loads(raw)
                except ValueError:
                    return {"raw": raw}
            fcntl.flock(fd, fcntl.LOCK_UN)
            return None
        finally:
            os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
