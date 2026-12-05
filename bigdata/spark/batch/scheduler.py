"""Lịch chạy tối thiểu cho B1 (ADR-0005), service `spark_batch`.

    python3 batch/scheduler.py

- Hôm nay (số tạm, `is_partial`): chạy ngay khi khởi động, rồi mỗi `DAILY_STATS_INTERVAL_S` giây (mặc định 900).
- Hôm qua (số chốt): một lần sau `DAILY_STATS_FINALIZE_AFTER` giờ địa phương (mặc định 00:10), để bản ghi tới muộn
  của những phút cuối ngày kịp vào Cassandra. Khởi động lại thì chốt lại hôm qua một lần (upsert, cùng kết quả).
- Mỗi lần chạy là một tiến trình `spark-submit` riêng: JVM thoát sau khi xong, lúc chờ không giữ bộ nhớ. Lần chạy lỗi
  được thử lại ở chu kỳ sau; không chạy hai job chồng nhau.

Đây chưa phải scheduler B0→B1→B2 có phụ thuộc/khóa của A06-07; ngày cũ hơn chạy tay bằng `make batch JOB=daily DATE=...`.
Không import pyspark.
"""
import json
import logging
import os
import pathlib
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Dict, List
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

log = logging.getLogger("batch_scheduler")

TICK_S = 30


class Plan:
    """Quyết định ngày nào cần chạy; giữ trạng thái giữa các tick. Thuần, test bằng đồng hồ giả."""

    def __init__(self, interval_s: int, finalize_after: dtime):
        self.interval_s = interval_s
        self.finalize_after = finalize_after
        self.last_attempt: Dict[date, datetime] = {}
        self.finalized: set = set()

    def due(self, now_local: datetime) -> List[date]:
        today = now_local.date()
        yesterday = today - timedelta(days=1)
        days = []
        if (yesterday not in self.finalized and now_local.time() >= self.finalize_after
                and self._waited(yesterday, now_local)):
            days.append(yesterday)
        if self._waited(today, now_local):
            days.append(today)
        return days

    def _waited(self, day: date, now_local: datetime) -> bool:
        last = self.last_attempt.get(day)
        return last is None or (now_local - last).total_seconds() >= self.interval_s

    def record(self, day: date, now_local: datetime, ok: bool) -> None:
        self.last_attempt[day] = now_local
        if ok and day < now_local.date():
            self.finalized.add(day)
        cutoff = now_local.date() - timedelta(days=3)
        self.last_attempt = {d: t for d, t in self.last_attempt.items() if d >= cutoff}
        self.finalized = {d for d in self.finalized if d >= cutoff}


def submit_command(day: date, env=os.environ) -> List[str]:
    return [env.get("SPARK_SUBMIT", "/opt/spark/bin/spark-submit"), "--master", env.get("BATCH_MASTER", "local[2]"),
            "--driver-memory", env.get("BATCH_DRIVER_MEMORY", "1g"), "/opt/app/batch/daily_stats.py",
            "--date", day.isoformat()]


def run_job(command: List[str], timeout_s: int, heartbeat: pathlib.Path) -> bool:
    """Chạy một job, chạm heartbeat mỗi 10 s trong lúc chờ (healthcheck không báo hỏng khi job chạy lâu)."""
    proc = subprocess.Popen(command)
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return proc.wait(timeout=10) == 0
        except subprocess.TimeoutExpired:
            heartbeat.touch()
            if time.monotonic() > deadline:
                proc.kill()
                proc.wait()
                log.error("Job quá %d s, đã dừng: %s", timeout_s, " ".join(command))
                return False


def main() -> int:
    from common.catalog import load_catalog

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    tz = ZoneInfo(load_catalog()["topology"]["timezone"])
    interval_s = int(os.environ.get("DAILY_STATS_INTERVAL_S", "900"))
    finalize_after = dtime.fromisoformat(os.environ.get("DAILY_STATS_FINALIZE_AFTER", "00:10"))
    timeout_s = int(os.environ.get("DAILY_STATS_TIMEOUT_S", "1200"))
    heartbeat = pathlib.Path(os.environ.get("HEARTBEAT_FILE", "/tmp/batch-scheduler.heartbeat"))
    status_file = pathlib.Path(os.environ.get("STATUS_FILE", "/tmp/batch-scheduler.status.json"))
    plan = Plan(interval_s, finalize_after)
    log.info("B1 daily stats: hôm nay mỗi %d s, chốt hôm qua sau %s (%s)", interval_s, finalize_after, tz.key)

    while True:
        heartbeat.touch()
        for day in plan.due(datetime.now(tz)):
            started = time.monotonic()
            ok = run_job(submit_command(day), timeout_s, heartbeat)
            now = datetime.now(tz)
            plan.record(day, now, ok)
            last_status = {"day": day.isoformat(), "ok": ok, "finished_at": now.isoformat(timespec="seconds"),
                           "duration_s": round(time.monotonic() - started, 1)}
            status_file.write_text(json.dumps(last_status), encoding="utf-8")
            (log.info if ok else log.error)("B1 %s %s sau %.0f s", day, "xong" if ok else "LỖI",
                                             last_status["duration_s"])
            heartbeat.touch()
        time.sleep(TICK_S)


if __name__ == "__main__":
    sys.exit(main())
