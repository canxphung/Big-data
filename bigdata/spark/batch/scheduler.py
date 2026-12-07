"""Lịch batch: B0 → B1 → B2 hằng ngày, B3 hằng tuần, có khóa, retry và trạng thái lưu lại (A06-07, ADR-0013).

    python3 batch/scheduler.py                                    # service spark_batch (vòng lặp)
    python3 batch/scheduler.py run-day 2026-12-05 [--force] [--jobs b0,b1,b2]
    python3 batch/scheduler.py run [--name N] [--wait S] -- CMD ...  # một job bất kỳ dưới khóa
    python3 batch/scheduler.py status

**Khóa** (`batch/joblock.py`): một `flock` trên `BATCH_LOCK_FILE` trong volume `batch_state`. Scheduler giữ khóa cho
cả một chu kỳ; `make batch`, `make b3`, `make rerun-day`, nạp backfill và B2 backfill đều chạy qua `run`/`run-day`,
chờ khóa (tối đa `--wait`, mặc định `BATCH_LOCK_WAIT_S`). Nhờ vậy không có hai job batch ghi chồng, và container 2 GB
chỉ có một JVM batch. Scheduler không chờ: khóa bận thì thử lại ở tick sau (`TICK_S`).

**Một chu kỳ** (khi có việc đến hạn), đọc lại trạng thái dưới khóa:

1. **B0** (`compact_and_clean.py`): bronze → silver cho `B0_LOOKBACK_DAYS` ngày UTC gần nhất; ngày có bronze không đổi
   được bỏ qua. B0 lỗi thì B1, B2, B3 của chu kỳ không chạy và được tính là một lần lỗi (chờ backoff).
2. **B1** (`daily_stats.py`): hôm nay (số tạm) mỗi `DAILY_STATS_INTERVAL_S`; hôm qua chốt một lần sau
   `DAILY_STATS_FINALIZE_AFTER`; cộng các ngày đã qua có bản ghi trễ (B0 vừa ghi lại ngày UTC chạm ngày đó), giữ trong
   hàng chờ tới khi B1 thành công.
3. **B2** (`correlation_anomaly.py`): hôm qua, sau `B2_RUN_AFTER`, chỉ khi B1 đã chốt hôm qua (DAG B0 → B1 → B2).
   Ngày B2 đã xong mà B0 ghi lại một ngày UTC **đã qua** chạm tới nó (dữ liệu trễ) thì B2 chạy lại ngày đó một lần, sau
   khi B1 tính lại thành công. Ngày UTC hiện tại đổi liên tục vì dữ liệu mới của hôm nay nên không tính là trễ; hệ quả:
   khi ngày UTC chạm hôm qua khép lại (07:00 giờ VN), B2 thường chạy lại hôm qua một lần.
4. **B3** (`train_soil_moisture.py`): mỗi tuần một lần sau `B3_RUN_AT` (vd. `mon 02:00`; `off` để tắt), học trên
   `B3_WINDOW_DAYS` ngày tới hôm qua. Chưa đủ ngày có dữ liệu (`B3_MIN_DAYS_WITH_DATA`) thì tuần đó ghi `insufficient_data`,
   không tính là lỗi.
5. **Retention** (`retention.py`): mỗi ngày một lần sau `RETENTION_RUN_AFTER` (`off` để tắt), xóa partition bronze/silver
   quá `BRONZE_RETENTION_DAYS`/`SILVER_RETENTION_DAYS` (0 = giữ).

Job lỗi sau lần thử cuối thì gửi `BATCH_ALERT_WEBHOOK_URL` (nếu đặt).

**Retry:** mỗi job thử thêm `BATCH_RETRIES` lần trong chu kỳ, cách nhau `BATCH_RETRY_DELAY_S` (quá timeout thì không thử
lại). Hết lượt thì B1 chờ chu kỳ sau; B2/B3 chờ `DAILY_STATS_INTERVAL_S` × 2^(số lần lỗi − 1), tối đa
`BATCH_MAX_BACKOFF_S`.

**Trạng thái** (`BATCH_STATE_FILE`): ngày B1 đã chốt, hàng chờ B1 (kèm ngày có dữ liệu trễ chờ mở lại B2), kết quả B2
theo ngày, B3 theo tuần ISO, lần retention cuối. Lưu sau mỗi
chu kỳ và sau mỗi `run-day`, nên khởi động lại không chạy lại việc đã xong và lần chạy tay được tính. Mỗi job ghi một dòng
vào `BATCH_HISTORY_FILE`; chu kỳ cuối nằm ở `STATUS_FILE`.

Mỗi job là một `spark-submit` riêng: JVM thoát sau khi xong, lúc chờ chỉ còn tiến trình Python. Không import pyspark.
"""
import argparse
import json
import logging
import os
import pathlib
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from batch.joblock import BatchLock  # noqa: E402
from batch.train_soil_moisture import EXIT_INSUFFICIENT_DATA  # noqa: E402  (phần đầu module không cần Spark)

log = logging.getLogger("batch_scheduler")

TICK_S = 30
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
B3_SKIPPED = "insufficient_data"
EXIT_LOCK_BUSY = 75          # EX_TEMPFAIL: không lấy được khóa trong thời gian chờ
B3_JAVA_OPTIONS = "-XX:+UseSerialGC"   # ADR-0012: G1 tốn thêm ~117 MB ngoài heap
HISTORY_KEEP = 2000
UTC = ZoneInfo("UTC")


def local_days_touching(changed_utc: Iterable[str], tz: ZoneInfo, today_local: date, lookback_days: int) -> Set[date]:
    """Ngày địa phương đã qua, trong `lookback_days` ngày gần nhất, có cửa sổ [00:00, 24:00) giao một ngày UTC đã đổi."""
    changed = {date.fromisoformat(d) for d in changed_utc}
    return {day for day in (today_local - timedelta(days=back) for back in range(1, lookback_days + 2))
            if set(utc_dates_of(day, tz)) & changed}


def utc_dates_of(day: date, tz: ZoneInfo) -> List[date]:
    """Các ngày UTC (partition `date` của bronze/silver) mà ngày địa phương `day` chạm tới."""
    start = datetime.combine(day, dtime.min, tzinfo=tz).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), dtime.min, tzinfo=tz).astimezone(UTC)
    return sorted({start.date(), (end - timedelta(microseconds=1)).date()})


def parse_weekly(value: str) -> Optional[Tuple[int, dtime]]:
    """`mon 02:00` → (0, 02:00); rỗng hoặc `off` → None."""
    value = (value or "").strip().lower()
    if value in ("", "off"):
        return None
    day, at = value.split()
    return WEEKDAYS.index(day[:3]), dtime.fromisoformat(at)


def iso_week(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


@dataclass
class Attempts:
    failures: int = 0
    last: Optional[datetime] = None
    done: bool = False
    status: str = ""

    def to_json(self) -> dict:
        return {"failures": self.failures, "last": self.last.isoformat(timespec="seconds") if self.last else None,
                "done": self.done, "status": self.status}

    @classmethod
    def from_json(cls, d: Mapping) -> "Attempts":
        return cls(failures=int(d.get("failures", 0)),
                   last=datetime.fromisoformat(d["last"]) if d.get("last") else None,
                   done=bool(d.get("done")), status=str(d.get("status", "")))


class Plan:
    """Quyết định việc nào đến hạn; giữ trạng thái giữa các tick. Thuần, test bằng đồng hồ giả."""

    def __init__(self, interval_s: int, finalize_after: dtime, b2_after: Optional[dtime] = None,
                 b3_at: Optional[Tuple[int, dtime]] = None, max_backoff_s: int = 14400):
        self.interval_s = interval_s
        self.finalize_after = finalize_after
        self.b2_after = b2_after
        self.b3_at = b3_at
        self.max_backoff_s = max_backoff_s
        self.last_attempt: Dict[date, datetime] = {}     # B1 theo ngày; chỉ trong RAM
        self.finalized: Set[date] = set()                 # B1 đã chốt (ngày đã qua)
        self.pending: Set[date] = set()                   # ngày đã qua có bản ghi trễ, chờ B1 tính lại
        self.late_pending: Set[date] = set()              # trong đó: do ngày UTC đã khép đổi, chờ B1 rồi mở lại B2
        self.b2: Dict[date, Attempts] = {}
        self.b2_pending: Set[date] = set()                # B2 đã xong nhưng có dữ liệu trễ: chạy lại
        self.b3: Dict[str, Attempts] = {}
        self.retention = Attempts()
        self.retention_day: Optional[date] = None

    # B1 -------------------------------------------------------------------------------------------------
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

    def b1_days(self, due: List[date], touched: Iterable[date], late: Iterable[date] = ()) -> List[date]:
        """Ngày B1 cần tính: đến hạn + hàng chờ. `late` ⊆ `touched`: ngày chạm một ngày UTC đã khép vừa đổi."""
        self.pending |= set(touched)
        self.late_pending |= set(late)
        return sorted(set(due) | self.pending)

    def b1_done(self, ok: bool) -> None:
        """B1 thành công: xóa hàng chờ; ngày đã chốt, B2 đã xong mà có dữ liệu trễ thì mở lại B2 cho ngày đó."""
        if not ok:
            return
        for day in self.late_pending:
            att = self.b2.get(day)
            if day in self.finalized and att is not None and att.done:
                att.done, att.last, att.failures, att.status = False, None, 0, "pending_late_data"
                self.b2_pending.add(day)
        self.pending.clear()
        self.late_pending.clear()

    def record(self, day: date, now_local: datetime, ok: bool) -> None:
        self.last_attempt[day] = now_local
        if ok and day < now_local.date():
            self.finalized.add(day)
        cutoff = now_local.date() - timedelta(days=3)
        self.last_attempt = {d: t for d, t in self.last_attempt.items() if d >= cutoff}
        self.finalized = {d for d in self.finalized if d >= cutoff}
        self.late_pending = {d for d in self.late_pending if d >= cutoff}
        self.b2_pending = {d for d in self.b2_pending if d >= cutoff}

    # B2, B3 ---------------------------------------------------------------------------------------------
    def backoff_s(self, failures: int) -> int:
        return min(self.max_backoff_s, self.interval_s * 2 ** max(0, failures - 1))

    def _ready(self, att: Optional[Attempts], now_local: datetime) -> bool:
        if att is None or att.last is None:
            return True
        return not att.done and (now_local - att.last).total_seconds() >= self.backoff_s(att.failures)

    def b2_due(self, now_local: datetime) -> Optional[date]:
        """Hôm qua hoặc ngày được mở lại vì dữ liệu trễ (ngày sớm nhất trước), khi đã qua `b2_after`, B1 đã chốt
        ngày đó, B2 chưa xong và hết thời gian chờ sau lần lỗi."""
        if self.b2_after is None or now_local.time() < self.b2_after:
            return None
        yesterday = now_local.date() - timedelta(days=1)
        candidates = sorted(self.b2_pending | {yesterday})
        return next((day for day in candidates
                     if day in self.finalized and self._ready(self.b2.get(day), now_local)), None)

    def b2_record(self, day: date, now_local: datetime, ok: bool, status: str = "") -> None:
        att = self.b2.setdefault(day, Attempts())
        att.last, att.done = now_local, ok
        att.failures = 0 if ok else att.failures + 1
        att.status = status or ("ok" if ok else "failed")
        if ok:
            self.b2_pending.discard(day)
        cutoff = now_local.date() - timedelta(days=7)
        self.b2 = {d: a for d, a in self.b2.items() if d >= cutoff}

    def b3_due(self, now_local: datetime) -> Optional[str]:
        """Tuần ISO hiện tại, khi đã qua mốc `b3_at` của tuần, chưa xong và hết thời gian chờ sau lần lỗi."""
        if self.b3_at is None:
            return None
        weekday, at = self.b3_at
        monday = now_local.date() - timedelta(days=now_local.weekday())
        if now_local < datetime.combine(monday + timedelta(days=weekday), at, tzinfo=now_local.tzinfo):
            return None
        week = iso_week(now_local.date())
        return week if self._ready(self.b3.get(week), now_local) else None

    def b3_record(self, week: str, now_local: datetime, status: str) -> None:
        att = self.b3.setdefault(week, Attempts())
        ok = status in ("ok", B3_SKIPPED)
        att.last, att.done, att.status = now_local, ok, status
        att.failures = 0 if ok else att.failures + 1
        self.b3 = {w: self.b3[w] for w in sorted(self.b3)[-8:]}

    def retention_due(self, now_local: datetime, after: Optional[dtime]) -> bool:
        if after is None or now_local.time() < after or self.retention_day == now_local.date():
            return False
        last = self.retention.last
        return (last is None or self.retention.done
                or (now_local - last).total_seconds() >= self.backoff_s(self.retention.failures))

    def retention_record(self, day: date, now_local: datetime, ok: bool) -> None:
        self.retention.last = now_local
        self.retention.done = ok
        self.retention.failures = 0 if ok else self.retention.failures + 1
        self.retention.status = "ok" if ok else "failed"
        if ok:
            self.retention_day = day

    # Trạng thái lưu ra file -----------------------------------------------------------------------------
    def to_state(self) -> dict:
        return {"finalized": sorted(d.isoformat() for d in self.finalized),
                "pending": sorted(d.isoformat() for d in self.pending),
                "late_pending": sorted(d.isoformat() for d in self.late_pending),
                "b2": {d.isoformat(): a.to_json() for d, a in sorted(self.b2.items())},
                "b2_pending": sorted(d.isoformat() for d in self.b2_pending),
                "b3": {w: a.to_json() for w, a in sorted(self.b3.items())},
                "retention": {**self.retention.to_json(),
                              "last_success_day": self.retention_day.isoformat() if self.retention_day else None}}

    def load_state(self, state: Mapping) -> None:
        """Thay phần trạng thái lưu được bằng `state`; giữ `last_attempt` (chỉ trong RAM)."""
        self.finalized = {date.fromisoformat(d) for d in state.get("finalized", [])}
        self.pending = {date.fromisoformat(d) for d in state.get("pending", [])}
        self.late_pending = {date.fromisoformat(d) for d in state.get("late_pending", [])}
        self.b2 = {date.fromisoformat(d): Attempts.from_json(a) for d, a in state.get("b2", {}).items()}
        self.b2_pending = {date.fromisoformat(d) for d in state.get("b2_pending", [])}
        self.b3 = {w: Attempts.from_json(a) for w, a in state.get("b3", {}).items()}
        self.retention = Attempts.from_json(state.get("retention", {}))
        last_retention = state.get("retention", {}).get("last_success_day")
        self.retention_day = date.fromisoformat(last_retention) if last_retention else None


# --- Cấu hình, lệnh, chạy job -------------------------------------------------------------------------

@dataclass
class Settings:
    tz: ZoneInfo
    interval_s: int = 900
    finalize_after: dtime = dtime(0, 10)
    timeout_s: int = 1200
    b2_timeout_s: int = 2400
    b3_timeout_s: int = 3600
    lookback: int = 2
    retries: int = 1
    retry_delay_s: int = 60
    max_backoff_s: int = 14400
    lock_wait_s: int = 7200
    b2_after: Optional[dtime] = dtime(1, 0)
    b3_at: Optional[Tuple[int, dtime]] = (0, dtime(2, 0))
    b3_window_days: int = 14
    retention_after: Optional[dtime] = dtime(3, 0)
    state_dir: pathlib.Path = pathlib.Path("/var/lib/batch")
    heartbeat: pathlib.Path = pathlib.Path("/tmp/batch-scheduler.heartbeat")
    env: Mapping[str, str] = field(default_factory=lambda: os.environ)

    @property
    def lock_file(self) -> pathlib.Path:
        return pathlib.Path(self.env.get("BATCH_LOCK_FILE") or self.state_dir / "batch.lock")

    @property
    def state_file(self) -> pathlib.Path:
        return pathlib.Path(self.env.get("BATCH_STATE_FILE") or self.state_dir / "state.json")

    @property
    def status_file(self) -> pathlib.Path:
        return pathlib.Path(self.env.get("STATUS_FILE") or self.state_dir / "status.json")

    @property
    def history_file(self) -> pathlib.Path:
        return pathlib.Path(self.env.get("BATCH_HISTORY_FILE") or self.state_dir / "history.jsonl")

    @classmethod
    def from_env(cls, tz: ZoneInfo, env: Mapping[str, str] = os.environ) -> "Settings":
        b2_after = env.get("B2_RUN_AFTER", "01:00").strip()
        retention_after = env.get("RETENTION_RUN_AFTER", "03:00").strip()
        return cls(tz=tz, interval_s=int(env.get("DAILY_STATS_INTERVAL_S", "900")),
                   finalize_after=dtime.fromisoformat(env.get("DAILY_STATS_FINALIZE_AFTER", "00:10")),
                   timeout_s=int(env.get("DAILY_STATS_TIMEOUT_S", "1200")),
                   b2_timeout_s=int(env.get("B2_TIMEOUT_S", "2400")),
                   b3_timeout_s=int(env.get("B3_TIMEOUT_S", "3600")),
                   lookback=int(env.get("B0_LOOKBACK_DAYS", "2")),
                   retries=int(env.get("BATCH_RETRIES", "1")),
                   retry_delay_s=int(env.get("BATCH_RETRY_DELAY_S", "60")),
                   max_backoff_s=int(env.get("BATCH_MAX_BACKOFF_S", "14400")),
                   lock_wait_s=int(env.get("BATCH_LOCK_WAIT_S", "7200")),
                   b2_after=None if b2_after in ("", "off") else dtime.fromisoformat(b2_after),
                   b3_at=parse_weekly(env.get("B3_RUN_AT", "mon 02:00")),
                   b3_window_days=int(env.get("B3_WINDOW_DAYS", "14")),
                   retention_after=None if retention_after in ("", "off") else dtime.fromisoformat(retention_after),
                   state_dir=pathlib.Path(env.get("BATCH_STATE_DIR", "/var/lib/batch")),
                   heartbeat=pathlib.Path(env.get("HEARTBEAT_FILE", "/tmp/batch-scheduler.heartbeat")), env=env)

    def plan(self) -> Plan:
        return Plan(self.interval_s, self.finalize_after, self.b2_after, self.b3_at, self.max_backoff_s)


def submit_command(script: str, args: List[str], env=os.environ, java_options: Optional[str] = None) -> List[str]:
    cmd = [env.get("SPARK_SUBMIT", "/opt/spark/bin/spark-submit"), "--master", env.get("BATCH_MASTER", "local[2]"),
           "--driver-memory", env.get("BATCH_DRIVER_MEMORY", "1g")]
    if java_options:
        cmd += ["--driver-java-options", java_options]
    return cmd + [f"{env.get('BATCH_APP_DIR', '/opt/app/batch')}/{script}", *args]


def _dates(days: Iterable[date]) -> List[str]:
    return [arg for day in days for arg in ("--date", day.isoformat())]


def b0_command(result_file: pathlib.Path, env=os.environ, days: Sequence[date] = (), force: bool = False) -> List[str]:
    return submit_command("compact_and_clean.py",
                          ["--result-file", str(result_file), *_dates(days), *(["--force"] if force else [])], env)


def b1_command(days: List[date], env=os.environ) -> List[str]:
    return submit_command("daily_stats.py", _dates(days), env)


def b2_command(day: date, env=os.environ) -> List[str]:
    return submit_command("correlation_anomaly.py", ["--date", day.isoformat()], env)


def b3_command(last_day: date, window_days: int, result_file: pathlib.Path, env=os.environ) -> List[str]:
    return submit_command("train_soil_moisture.py", ["--to", last_day.isoformat(), "--days", str(window_days),
                                                     "--result-file", str(result_file)], env, B3_JAVA_OPTIONS)


def retention_command(today_utc: date, result_file: pathlib.Path, env=os.environ) -> List[str]:
    """Partition `date=` của bronze/silver là ngày UTC, nên mốc tính tuổi cũng là ngày UTC."""
    return submit_command("retention.py", ["--today", today_utc.isoformat(), "--result-file", str(result_file)], env)


def run_job(command: List[str], timeout_s: int, heartbeat: pathlib.Path,
            lock_fd: Optional[int] = None) -> Optional[int]:
    """Chạy một job (job con giữ chung khóa qua `pass_fds`), chạm heartbeat mỗi 10 s. Trả mã thoát, None nếu quá
    `timeout_s` (đã dừng job)."""
    proc = subprocess.Popen(command, pass_fds=(lock_fd,) if lock_fd is not None else ())
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            heartbeat.touch()
            if time.monotonic() > deadline:
                proc.kill()
                proc.wait()
                log.error("Job quá %d s, đã dừng: %s", timeout_s, " ".join(command))
                return None


class Runner:
    """Chạy job với retry trong chu kỳ, ghi lịch sử. `run_fn` thay được trong test."""

    def __init__(self, settings: Settings, lock: Optional[BatchLock], by: str,
                 run_fn: Callable[..., Optional[int]] = run_job, sleep: Callable[[float], None] = time.sleep):
        self.s, self.lock, self.by, self.run_fn, self.sleep = settings, lock, by, run_fn, sleep

    def run(self, name: str, command: List[str], timeout_s: int, ok_codes: Sequence[int] = (0,),
            **extra) -> Dict[str, object]:
        """`ok_codes`: mã thoát coi là đã chạy xong (B3 thêm mã "chưa đủ dữ liệu"); mã khác được thử lại."""
        started = time.monotonic()
        attempts, code = 0, None
        while True:
            attempts += 1
            code = self.run_fn(command, timeout_s, self.s.heartbeat, self.lock.fd if self.lock else None)
            if code in ok_codes or code is None or attempts > self.s.retries:
                break
            log.warning("%s lỗi (mã %s), thử lại sau %d s (lần %d/%d)", name, code, self.s.retry_delay_s,
                        attempts + 1, self.s.retries + 1)
            waited = 0.0
            while waited < self.s.retry_delay_s:
                self.s.heartbeat.touch()
                step = min(10.0, self.s.retry_delay_s - waited)
                self.sleep(step)
                waited += step
        result = {"ok": code in ok_codes, "returncode": code, "timed_out": code is None, "attempts": attempts,
                  "duration_s": round(time.monotonic() - started, 1)}
        entry = {"job": name, "by": self.by, **extra, **result,
                 "finished_at": datetime.now(self.s.tz).isoformat(timespec="seconds")}
        append_history(self.s.history_file, entry)
        if not result["ok"]:
            alert_job_failure(self.s, entry)
        (log.info if result["ok"] else log.error)("%s %s: %s sau %.0f s, %d lần chạy", name, extra or "",
                                                   "xong" if result["ok"] else "LỖI", result["duration_s"], attempts)
        return result


def alert_job_failure(settings: Settings, entry: Mapping) -> bool:
    url = settings.env.get("BATCH_ALERT_WEBHOOK_URL", "").strip()
    if not url:
        return False
    payload = json.dumps({"event": "batch_job_failed", **entry}, default=str).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            if not 200 <= response.status < 300:
                raise IOError(f"HTTP {response.status}")
        return True
    except Exception as exc:
        log.error("Không gửi được cảnh báo job batch: %s", exc)
        return False


def append_history(path: pathlib.Path, entry: Mapping) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) > 2 * HISTORY_KEEP:
        write_atomic(path, "\n".join(lines[-HISTORY_KEEP:]) + "\n")


def write_atomic(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: pathlib.Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def read_result(path: pathlib.Path) -> dict:
    """File kết quả JSON của job (B0 `changed`, B3 `status`); thiếu hay hỏng thì {}."""
    return read_json(path)


# --- Chu kỳ của scheduler -----------------------------------------------------------------------------

def cycle(plan: Plan, s: Settings, runner: Runner, now_fn: Callable[[], datetime]) -> Dict[str, object]:
    """Một chu kỳ B0 → B1 → B2 → B3 (đã giữ khóa, trạng thái vừa đọc lại). Cập nhật `plan`, trả status."""
    now = now_fn()
    due = plan.due(now)
    status: Dict[str, object] = {"started_at": now.isoformat(timespec="seconds"), "due": [d.isoformat() for d in due]}
    b0_file = s.state_dir / "b0-result.json"
    b0_file.unlink(missing_ok=True)
    b0 = runner.run("b0", b0_command(b0_file, s.env), s.timeout_s, lookback_days=s.lookback)
    changed = read_result(b0_file).get("changed", []) if b0["ok"] else []
    status["b0"] = {**b0, "changed": changed}

    today, utc_today = now.date(), now.astimezone(UTC).date()
    touched = local_days_touching(changed, s.tz, today, s.lookback)
    # Ngày UTC hiện tại đổi ở mọi lần B0 vì dữ liệu mới (của hôm nay); chỉ ngày UTC đã khép mới là dữ liệu trễ với B2.
    late = local_days_touching([d for d in changed if date.fromisoformat(d) < utc_today], s.tz, today, s.lookback)
    days = plan.b1_days(due, touched, late) if b0["ok"] else due
    if days:
        b1_ok = False
        if b0["ok"]:
            b1 = runner.run("b1", b1_command(days, s.env), s.timeout_s, days=[d.isoformat() for d in days])
            b1_ok = bool(b1["ok"])
            plan.b1_done(b1_ok)
            status["b1"] = {**b1, "days": [d.isoformat() for d in days]}
        else:
            status["b1"] = {"ok": False, "skipped": "b0 lỗi"}
        for day in days:
            plan.record(day, now_fn(), b1_ok)

    b2_day = plan.b2_due(now_fn())
    if b2_day is not None:
        if b0["ok"]:
            b2 = runner.run("b2", b2_command(b2_day, s.env), s.b2_timeout_s, day=b2_day.isoformat())
            plan.b2_record(b2_day, now_fn(), bool(b2["ok"]))
            status["b2"] = {**b2, "day": b2_day.isoformat()}
        else:
            plan.b2_record(b2_day, now_fn(), False, "bỏ qua: b0 lỗi")
            status["b2"] = {"ok": False, "day": b2_day.isoformat(), "skipped": "b0 lỗi"}

    week = plan.b3_due(now_fn())
    if week is not None:
        last_day = now_fn().date() - timedelta(days=1)
        if b0["ok"]:
            b3_file = s.state_dir / "b3-result.json"
            b3_file.unlink(missing_ok=True)
            b3 = runner.run("b3", b3_command(last_day, s.b3_window_days, b3_file, s.env), s.b3_timeout_s,
                            ok_codes=(0, EXIT_INSUFFICIENT_DATA), week=week, to=last_day.isoformat())
            result = read_result(b3_file) if b3["ok"] else {}
            outcome = result.get("status") if result.get("status") in ("ok", B3_SKIPPED) else "failed"
            (log.info if outcome != "failed" else log.error)("B3 tuần %s: %s %s", week, outcome, result)
            plan.b3_record(week, now_fn(), outcome)
            status["b3"] = {**b3, "week": week, "status": outcome, "result": result}
        else:
            plan.b3_record(week, now_fn(), "failed")
            status["b3"] = {"ok": False, "week": week, "skipped": "b0 lỗi"}

    now = now_fn()
    if plan.retention_due(now, s.retention_after):
        if b0["ok"]:
            result_file = s.state_dir / "retention-result.json"
            result_file.unlink(missing_ok=True)
            retention = runner.run("retention", retention_command(now.astimezone(UTC).date(), result_file, s.env),
                                   s.timeout_s)
            plan.retention_record(now.date(), now_fn(), bool(retention["ok"]))
            status["retention"] = retention
        else:
            plan.retention_record(now.date(), now_fn(), False)
            status["retention"] = {"ok": False, "skipped": "b0 lỗi"}
    status["finished_at"] = now_fn().isoformat(timespec="seconds")
    return status


def has_work(plan: Plan, s: Settings, now_local: datetime) -> bool:
    """Có việc đến hạn thì mới lấy khóa và chạy một chu kỳ (B0 chạy đầu mỗi chu kỳ, nên theo nhịp B1)."""
    return bool(plan.due(now_local) or plan.b2_due(now_local) or plan.b3_due(now_local)
                or plan.retention_due(now_local, s.retention_after))


def owner(job: str, **extra) -> Dict[str, object]:
    return {"job": job, **extra}


def serve(s: Settings) -> int:
    lock = BatchLock(str(s.lock_file))
    plan = s.plan()
    now_fn = lambda: datetime.now(s.tz)  # noqa: E731
    log.info("B0 → B1 → B2 → B3: B1 hôm nay mỗi %d s, chốt hôm qua sau %s; B2 hôm qua sau %s (sau khi B1 chốt); B3 %s; "
             "retention sau %s; retry %d lần cách %d s, backoff tối đa %d s; khóa %s (%s)", s.interval_s,
             s.finalize_after, s.b2_after or "tắt", s.env.get("B3_RUN_AT", "mon 02:00") if s.b3_at else "tắt",
             s.retention_after or "tắt", s.retries, s.retry_delay_s, s.max_backoff_s, s.lock_file, s.tz.key)
    waiting_for = None
    while True:
        s.heartbeat.touch()
        plan.load_state(read_json(s.state_file))
        now = now_fn()
        if has_work(plan, s, now):
            if not lock.acquire(owner("scheduler")):
                holder = lock.holder()
                if holder != waiting_for:
                    log.info("Có việc đến hạn nhưng khóa đang bận: %s; thử lại mỗi %d s", holder, TICK_S)
                    waiting_for = holder
                write_atomic(s.status_file, json.dumps({"waiting_for_lock": holder,
                                                         "since": now.isoformat(timespec="seconds")}))
            else:
                waiting_for = None
                try:
                    plan.load_state(read_json(s.state_file))   # lần chạy tay có thể vừa xong
                    status = cycle(plan, s, Runner(s, lock, "scheduler"), now_fn)
                    write_atomic(s.state_file, json.dumps(plan.to_state(), indent=1))
                    write_atomic(s.status_file, json.dumps(status, default=str))
                finally:
                    lock.release()
                s.heartbeat.touch()
        time.sleep(TICK_S)


# --- CLI chạy tay ------------------------------------------------------------------------------------

def acquire_or_report(lock: BatchLock, job: str, wait_s: int, **extra) -> bool:
    last_log = [0.0]

    def on_wait(holder):
        if time.monotonic() - last_log[0] >= 60:
            log.info("Đang chờ khóa batch (%s), giữ bởi: %s", lock.path, holder)
            last_log[0] = time.monotonic()

    if lock.acquire(owner(job, **extra), wait_s=wait_s, on_wait=on_wait):
        return True
    log.error("Không lấy được khóa batch sau %d s; đang giữ bởi: %s", wait_s, lock.holder())
    return False


def run_locked(s: Settings, name: str, command: List[str], wait_s: int) -> int:
    """`run`: một lệnh bất kỳ dưới khóa; mã thoát của lệnh. Không retry (người chạy tay tự quyết)."""
    lock = BatchLock(str(s.lock_file))
    if not acquire_or_report(lock, name, wait_s, command=" ".join(command)[:300]):
        return EXIT_LOCK_BUSY
    try:
        started = time.monotonic()
        proc = subprocess.Popen(command, pass_fds=(lock.fd,))
        code = proc.wait()
        entry = {"job": name, "by": "manual", "command": " ".join(command)[:300],
                 "ok": code == 0, "returncode": code, "attempts": 1,
                 "duration_s": round(time.monotonic() - started, 1),
                 "finished_at": datetime.now(s.tz).isoformat(timespec="seconds")}
        append_history(s.history_file, entry)
        if code != 0:
            alert_job_failure(s, entry)
        return code
    finally:
        lock.release()


def run_day(s: Settings, day: date, jobs: Sequence[str], force: bool, wait_s: int,
            run_fn: Callable[..., Optional[int]] = run_job, now_fn: Optional[Callable[[], datetime]] = None) -> int:
    """`run-day`: chạy lại một ngày địa phương theo DAG B0 (các ngày UTC của nó) → B1 → B2, dừng ở job lỗi đầu tiên.
    Kết quả được ghi vào trạng thái của scheduler (B1 chốt ngày đã qua, B2 xong)."""
    now_fn = now_fn or (lambda: datetime.now(s.tz))
    lock = BatchLock(str(s.lock_file))
    if not acquire_or_report(lock, "run-day", wait_s, day=day.isoformat(), jobs=",".join(jobs)):
        return EXIT_LOCK_BUSY
    try:
        plan = s.plan()
        plan.load_state(read_json(s.state_file))
        runner = Runner(s, lock, "run-day", run_fn)
        utc = utc_dates_of(day, s.tz)
        for job in ("b0", "b1", "b2"):
            if job not in jobs:
                continue
            if job == "b0":
                r = runner.run("b0", b0_command(s.state_dir / "b0-result.json", s.env, utc, force), s.timeout_s,
                               days=[d.isoformat() for d in utc], force=force)
            elif job == "b1":
                r = runner.run("b1", b1_command([day], s.env), s.timeout_s, days=[day.isoformat()])
                if r["ok"] and day < now_fn().date():
                    plan.finalized.add(day)
                    plan.pending.discard(day)
            else:
                r = runner.run("b2", b2_command(day, s.env), s.b2_timeout_s, day=day.isoformat())
                if day >= now_fn().date() - timedelta(days=7):
                    plan.b2_record(day, now_fn(), bool(r["ok"]), "ok (run-day)" if r["ok"] else "failed (run-day)")
            if not r["ok"]:
                write_atomic(s.state_file, json.dumps(plan.to_state(), indent=1))
                log.error("run-day %s dừng ở %s", day, job)
                return 1
        write_atomic(s.state_file, json.dumps(plan.to_state(), indent=1))
        log.info("run-day %s xong: %s", day, ", ".join(j for j in ("b0", "b1", "b2") if j in jobs))
        return 0
    finally:
        lock.release()


def show_status(s: Settings, history: int = 15) -> Dict[str, object]:
    lines = s.history_file.read_text(encoding="utf-8").splitlines() if s.history_file.exists() else []
    return {"lock": {"file": str(s.lock_file), "holder": BatchLock(str(s.lock_file)).holder()},
            "state": read_json(s.state_file), "last_cycle": read_json(s.status_file),
            "history": [json.loads(line) for line in lines[-history:]]}


def main(argv: Optional[Iterable[str]] = None) -> int:
    from batch.daily_stats import parse_day
    from common.catalog import load_catalog

    parser = argparse.ArgumentParser(description="Lịch batch B0 → B1 → B2 (ngày), B3 (tuần), có khóa và retry")
    sub = parser.add_subparsers(dest="cmd")
    p_day = sub.add_parser("run-day", help="chạy lại một ngày địa phương: B0 → B1 → B2")
    p_day.add_argument("day", help="YYYY-MM-DD, today hoặc yesterday")
    p_day.add_argument("--force", action="store_true", help="B0 ghi lại cả ngày UTC có bronze không đổi")
    p_day.add_argument("--jobs", default="b0,b1,b2", help="tập con của b0,b1,b2 (mặc định cả ba)")
    p_day.add_argument("--wait", type=int, help="giây chờ khóa (mặc định BATCH_LOCK_WAIT_S)")
    p_run = sub.add_parser("run", help="chạy một lệnh dưới khóa batch")
    p_run.add_argument("--name", default="manual")
    p_run.add_argument("--wait", type=int, help="giây chờ khóa (mặc định BATCH_LOCK_WAIT_S)")
    p_run.add_argument("command", nargs=argparse.REMAINDER)
    sub.add_parser("status", help="khóa, trạng thái, chu kỳ cuối, lịch sử job")
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    s = Settings.from_env(ZoneInfo(load_catalog()["topology"]["timezone"]))
    if args.cmd == "run-day":
        jobs = [j.strip() for j in args.jobs.split(",") if j.strip()]
        if not jobs or set(jobs) - {"b0", "b1", "b2"}:
            parser.error("--jobs chỉ gồm b0, b1, b2")
        day = parse_day(args.day, datetime.now(s.tz).date())
        return run_day(s, day, jobs, args.force, s.lock_wait_s if args.wait is None else args.wait)
    if args.cmd == "run":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("cần lệnh sau --")
        return run_locked(s, args.name, command, s.lock_wait_s if args.wait is None else args.wait)
    if args.cmd == "status":
        print(json.dumps(show_status(s), ensure_ascii=False, indent=1, default=str))
        return 0
    return serve(s)


if __name__ == "__main__":
    sys.exit(main())
