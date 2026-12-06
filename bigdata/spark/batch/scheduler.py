"""Lịch chạy tối thiểu B0 → B1 → B2 (ADR-0005, ADR-0007, ADR-0010), service `spark_batch`.

    python3 batch/scheduler.py

Mỗi chu kỳ có việc đến hạn:

1. **B0** (`compact_and_clean.py`): bronze → silver cho `B0_LOOKBACK_DAYS` ngày UTC gần nhất; ngày có bronze không đổi
   được bỏ qua, nên lặp lại rẻ. Lỗi thì không chạy B1 và B2 ở chu kỳ này (không đọc silver cũ hay dở dang).
2. **B1** (`daily_stats.py`): các ngày đến hạn, cộng các ngày địa phương (trong cùng khoảng lookback) có ngày UTC vừa
   được B0 ghi lại, tức có bản ghi tới trễ. Ngày như vậy được giữ trong hàng chờ tới khi B1 chạy thành công.
3. **B2** (`correlation_anomaly.py`): hôm qua (ngày địa phương), một lần sau `B2_RUN_AFTER` (mặc định 01:00;
   `off` để tắt). Lỗi thì thử lại sau `DAILY_STATS_INTERVAL_S`. B2 không phụ thuộc kết quả B1.

Ngày đến hạn của B1:

- Hôm nay (số tạm, `is_partial`): chạy ngay khi khởi động, rồi mỗi `DAILY_STATS_INTERVAL_S` giây (mặc định 900).
- Hôm qua (số chốt): một lần sau `DAILY_STATS_FINALIZE_AFTER` giờ địa phương (mặc định 00:10), để bản ghi tới muộn
  của những phút cuối ngày kịp vào bronze. Khởi động lại thì chốt lại hôm qua một lần (upsert, cùng kết quả); B2 cũng
  chạy lại hôm qua một lần (ghi đè partition, cùng kết quả).

Mỗi job là một tiến trình `spark-submit` riêng: JVM thoát sau khi xong, lúc chờ không giữ bộ nhớ. Không chạy hai job
chồng nhau. Chưa có khóa liên tiến trình (A06-07): chạy tay (`make batch ...`) lúc scheduler đang chạy job có thể ghi
chồng. Không import pyspark.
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
from typing import Dict, Iterable, List, Optional, Set
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

log = logging.getLogger("batch_scheduler")

TICK_S = 30


def local_days_touching(changed_utc: Iterable[str], tz: ZoneInfo, today_local: date, lookback_days: int) -> Set[date]:
    """Ngày địa phương đã qua, trong `lookback_days` ngày gần nhất, có cửa sổ [00:00, 24:00) giao một ngày UTC đã đổi."""
    changed = {date.fromisoformat(d) for d in changed_utc}
    days = set()
    for back in range(1, lookback_days + 2):
        day = today_local - timedelta(days=back)
        start = datetime.combine(day, dtime.min, tzinfo=tz).astimezone(ZoneInfo("UTC"))
        end = datetime.combine(day + timedelta(days=1), dtime.min, tzinfo=tz).astimezone(ZoneInfo("UTC"))
        utc = {start.date(), (end - timedelta(microseconds=1)).date()}
        if utc & changed:
            days.add(day)
    return days


class Plan:
    """Quyết định ngày nào cần chạy; giữ trạng thái giữa các tick. Thuần, test bằng đồng hồ giả."""

    def __init__(self, interval_s: int, finalize_after: dtime, b2_after: Optional[dtime] = None):
        self.interval_s = interval_s
        self.finalize_after = finalize_after
        self.last_attempt: Dict[date, datetime] = {}
        self.finalized: set = set()
        # Ngày đã qua có bản ghi tới trễ (B0 vừa ghi lại silver), chờ B1 tính lại.
        self.pending: Set[date] = set()
        self.b2_after = b2_after
        self.b2_last: Dict[date, datetime] = {}
        self.b2_done: Set[date] = set()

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

    def b1_days(self, due: List[date], touched: Iterable[date]) -> List[date]:
        self.pending |= set(touched)
        return sorted(set(due) | self.pending)

    def b1_done(self, ok: bool) -> None:
        if ok:
            self.pending.clear()

    def b2_due(self, now_local: datetime) -> Optional[date]:
        """Hôm qua, khi đã qua `b2_after` và chưa chạy thành công; lỗi thì chờ `interval_s` rồi thử lại."""
        if self.b2_after is None or now_local.time() < self.b2_after:
            return None
        day = now_local.date() - timedelta(days=1)
        last = self.b2_last.get(day)
        if day in self.b2_done or (last is not None and (now_local - last).total_seconds() < self.interval_s):
            return None
        return day

    def b2_record(self, day: date, now_local: datetime, ok: bool) -> None:
        self.b2_last[day] = now_local
        if ok:
            self.b2_done.add(day)
        cutoff = now_local.date() - timedelta(days=3)
        self.b2_last = {d: t for d, t in self.b2_last.items() if d >= cutoff}
        self.b2_done = {d for d in self.b2_done if d >= cutoff}

    def record(self, day: date, now_local: datetime, ok: bool) -> None:
        self.last_attempt[day] = now_local
        if ok and day < now_local.date():
            self.finalized.add(day)
        cutoff = now_local.date() - timedelta(days=3)
        self.last_attempt = {d: t for d, t in self.last_attempt.items() if d >= cutoff}
        self.finalized = {d for d in self.finalized if d >= cutoff}


def submit_command(script: str, args: List[str], env=os.environ) -> List[str]:
    return [env.get("SPARK_SUBMIT", "/opt/spark/bin/spark-submit"), "--master", env.get("BATCH_MASTER", "local[2]"),
            "--driver-memory", env.get("BATCH_DRIVER_MEMORY", "1g"), f"/opt/app/batch/{script}", *args]


def b1_command(days: List[date], env=os.environ) -> List[str]:
    args = []
    for day in days:
        args += ["--date", day.isoformat()]
    return submit_command("daily_stats.py", args, env)


def b2_command(day: date, env=os.environ) -> List[str]:
    return submit_command("correlation_anomaly.py", ["--date", day.isoformat()], env)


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
    lookback = int(os.environ.get("B0_LOOKBACK_DAYS", "2"))
    b0_result = pathlib.Path(os.environ.get("B0_RESULT_FILE", "/tmp/b0-result.json"))
    b2_after = os.environ.get("B2_RUN_AFTER", "01:00").strip()
    b2_timeout_s = int(os.environ.get("B2_TIMEOUT_S", "2400"))
    plan = Plan(interval_s, finalize_after, None if b2_after in ("", "off") else dtime.fromisoformat(b2_after))
    log.info("B0 → B1 → B2: B1 hôm nay mỗi %d s, chốt hôm qua sau %s; B2 hôm qua sau %s (%s); B0 xét lại %d ngày UTC "
             "gần nhất", interval_s, finalize_after, plan.b2_after or "tắt", tz.key, lookback)

    while True:
        heartbeat.touch()
        now = datetime.now(tz)
        due = plan.due(now)
        b2_day = plan.b2_due(now)
        if due or b2_day:
            status = {"due": [d.isoformat() for d in due], "b2_due": b2_day.isoformat() if b2_day else None}
            started = time.monotonic()
            b0_result.unlink(missing_ok=True)
            b0_ok = run_job(submit_command("compact_and_clean.py", ["--result-file", str(b0_result)]), timeout_s,
                            heartbeat)
            changed = json.loads(b0_result.read_text(encoding="utf-8"))["changed"] if b0_ok else []
            status["b0"] = {"ok": b0_ok, "changed": changed, "duration_s": round(time.monotonic() - started, 1)}
            (log.info if b0_ok else log.error)("B0 %s sau %.0f s, ghi lại %s", "xong" if b0_ok else "LỖI",
                                                status["b0"]["duration_s"], changed or "không ngày nào")
            b1_ok = False
            if b0_ok and due:
                days = plan.b1_days(due, local_days_touching(changed, tz, datetime.now(tz).date(), lookback))
                started = time.monotonic()
                b1_ok = run_job(b1_command(days), timeout_s, heartbeat)
                plan.b1_done(b1_ok)
                status["b1"] = {"ok": b1_ok, "days": [d.isoformat() for d in days],
                                "duration_s": round(time.monotonic() - started, 1)}
                (log.info if b1_ok else log.error)("B1 %s %s sau %.0f s", status["b1"]["days"],
                                                    "xong" if b1_ok else "LỖI", status["b1"]["duration_s"])
            if b2_day is not None:
                started = time.monotonic()
                b2_ok = b0_ok and run_job(b2_command(b2_day), b2_timeout_s, heartbeat)
                plan.b2_record(b2_day, datetime.now(tz), b2_ok)
                status["b2"] = {"ok": b2_ok, "day": b2_day.isoformat(), "skipped": not b0_ok,
                                "duration_s": round(time.monotonic() - started, 1)}
                (log.info if b2_ok else log.error)("B2 %s %s sau %.0f s", b2_day, "xong" if b2_ok else (
                    "LỖI" if b0_ok else "bỏ qua vì B0 lỗi"), status["b2"]["duration_s"])
            now = datetime.now(tz)
            for day in due:
                plan.record(day, now, b1_ok)
            status["finished_at"] = now.isoformat(timespec="seconds")
            status_file.write_text(json.dumps(status), encoding="utf-8")
            heartbeat.touch()
        time.sleep(TICK_S)


if __name__ == "__main__":
    sys.exit(main())
