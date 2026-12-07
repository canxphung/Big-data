"""Scheduler batch (A06-07, ADR-0013): DAG B0 → B1 → B2, B3 hằng tuần, backoff, trạng thái lưu lại, khóa liên tiến
trình, retry, `run-day` và `run`. Không cần Spark: job là hàm giả hoặc tiến trình Python nhỏ."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from datetime import date, datetime, timedelta
from datetime import time as dtime
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

from batch import scheduler as sch  # noqa: E402
from batch.joblock import BatchLock  # noqa: E402

TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def at(day, hh, mm=0):
    return datetime(2026, 12, day, hh, mm, tzinfo=TZ)


class PlanTest(unittest.TestCase):
    def test_b2_waits_for_b1_to_finalize_yesterday(self):
        plan = sch.Plan(900, dtime(0, 10), dtime(1, 0))
        self.assertIsNone(plan.b2_due(at(7, 1, 5)))
        plan.record(date(2026, 12, 6), at(7, 1, 5), False)          # B1 chốt lỗi: B2 vẫn chờ
        self.assertIsNone(plan.b2_due(at(7, 1, 6)))
        plan.record(date(2026, 12, 6), at(7, 1, 20), True)
        self.assertEqual(plan.b2_due(at(7, 1, 20)), date(2026, 12, 6))

    def test_backoff_doubles_up_to_the_cap(self):
        plan = sch.Plan(900, dtime(0, 10), dtime(1, 0), max_backoff_s=3600)
        plan.finalized.add(date(2026, 12, 6))
        t = at(7, 1, 0)
        waits = []
        for _ in range(4):
            self.assertEqual(plan.b2_due(t), date(2026, 12, 6))
            plan.b2_record(date(2026, 12, 6), t, False)
            wait = plan.backoff_s(plan.b2[date(2026, 12, 6)].failures)
            self.assertIsNone(plan.b2_due(t + timedelta(seconds=wait - 1)))
            t += timedelta(seconds=wait)
            waits.append(wait)
        self.assertEqual(waits, [900, 1800, 3600, 3600])
        plan.b2_record(date(2026, 12, 6), t, True)
        self.assertEqual(plan.b2[date(2026, 12, 6)].failures, 0)
        self.assertIsNone(plan.b2_due(t + timedelta(hours=5)))

    def test_b3_weekly_with_catch_up_skip_and_retry(self):
        plan = sch.Plan(900, dtime(0, 10), None, sch.parse_weekly("mon 02:00"))
        self.assertIsNone(plan.b3_due(at(14, 1, 59)))                  # thứ Hai 14/12 trước 02:00
        self.assertEqual(plan.b3_due(at(14, 2, 0)), "2026-W51")
        plan.b3_record("2026-W51", at(14, 2, 0), "failed")
        self.assertIsNone(plan.b3_due(at(14, 2, 10)))
        self.assertEqual(plan.b3_due(at(14, 2, 15)), "2026-W51")       # thử lại sau backoff
        plan.b3_record("2026-W51", at(14, 2, 15), sch.B3_SKIPPED)      # chưa đủ ngày: xong cho tuần này
        self.assertIsNone(plan.b3_due(at(20, 23, 0)))
        self.assertEqual(plan.b3_due(at(22, 9, 0)), "2026-W52")        # máy tắt cả thứ Hai: thứ Ba vẫn chạy bù
        self.assertIsNone(sch.Plan(900, dtime(0, 10)).b3_due(at(14, 3)))

    def test_state_round_trip_keeps_work_done(self):
        plan = sch.Plan(900, dtime(0, 10), dtime(1, 0), sch.parse_weekly("mon 02:00"))
        plan.record(date(2026, 12, 13), at(14, 0, 15), True)
        plan.pending.add(date(2026, 12, 12))
        plan.b2_record(date(2026, 12, 13), at(14, 1, 5), True)
        plan.b3_record("2026-W51", at(14, 2, 5), "ok")
        state = json.loads(json.dumps(plan.to_state()))
        again = sch.Plan(900, dtime(0, 10), dtime(1, 0), sch.parse_weekly("mon 02:00"))
        again.load_state(state)
        self.assertEqual(again.to_state(), plan.to_state())
        self.assertNotIn(date(2026, 12, 13), again.due(at(14, 3)))       # đã chốt: không chốt lại sau khởi động
        self.assertIsNone(again.b2_due(at(14, 3)))
        self.assertIsNone(again.b3_due(at(14, 3)))

    def test_helpers(self):
        self.assertEqual(sch.utc_dates_of(date(2026, 12, 6), TZ), [date(2026, 12, 5), date(2026, 12, 6)])
        self.assertEqual(sch.parse_weekly("Sun 23:30"), (6, dtime(23, 30)))
        self.assertIsNone(sch.parse_weekly("off"))
        self.assertEqual(sch.iso_week(date(2026, 12, 31)), "2026-W53")
        env = {"SPARK_SUBMIT": "spark-submit"}
        cmd = sch.b3_command(date(2026, 12, 13), 14, pathlib.Path("/x/r.json"), env)
        self.assertEqual(cmd[cmd.index("--driver-java-options") + 1], "-XX:+UseSerialGC")
        self.assertEqual(cmd[-6:], ["--to", "2026-12-13", "--days", "14", "--result-file", "/x/r.json"])
        cmd = sch.b0_command(pathlib.Path("/x/b0.json"), env, [date(2026, 12, 5), date(2026, 12, 6)], True)
        self.assertEqual(cmd[-6:], ["/x/b0.json", "--date", "2026-12-05", "--date", "2026-12-06", "--force"])


HOLD = ("import fcntl, os, sys, time\n"
        "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "os.write(fd, b'{\"job\": \"other\"}')\n"
        "print('held', flush=True)\n"
        "time.sleep(60)\n")


class LockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "state", "batch.lock")
        os.makedirs(os.path.dirname(self.path))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_one_holder_at_a_time(self):
        a, b = BatchLock(self.path), BatchLock(self.path)
        self.assertIsNone(a.holder())
        self.assertTrue(a.acquire({"job": "b0"}))
        self.assertFalse(b.acquire({"job": "b1"}))
        self.assertEqual(b.holder()["job"], "b0")
        started = time.monotonic()
        self.assertFalse(b.acquire({"job": "b1"}, wait_s=0.5, poll_s=0.1))
        self.assertGreaterEqual(time.monotonic() - started, 0.5)
        a.release()
        self.assertIsNone(b.holder())
        self.assertTrue(b.acquire({"job": "b1"}))
        self.assertEqual(a.holder()["job"], "b1")
        b.release()

    def test_released_when_the_holding_process_dies(self):
        proc = subprocess.Popen([sys.executable, "-c", HOLD, self.path], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "held")
            lock = BatchLock(self.path)
            self.assertFalse(lock.acquire({"job": "b0"}))
            self.assertEqual(lock.holder(), {"job": "other"})
            proc.kill()                                                  # kill -9: không kịp dọn gì
            proc.wait()
            self.assertTrue(lock.acquire({"job": "b0"}))
            lock.release()
        finally:
            proc.kill()
            proc.wait()

    def test_child_keeps_the_lock_after_parent_releases(self):
        parent = BatchLock(self.path)
        self.assertTrue(parent.acquire({"job": "scheduler"}))
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], pass_fds=(parent.fd,))
        try:
            parent.release()                         # như tiến trình cha bị kill giữa chừng
            other = BatchLock(self.path)
            self.assertFalse(other.acquire({"job": "manual"}))
            child.kill()
            child.wait()
            self.assertTrue(other.acquire({"job": "manual"}))
            other.release()
        finally:
            child.kill()
            child.wait()


class FakeJobs:
    """run_fn giả: ghi lại lệnh, trả mã thoát theo script; ghi file kết quả như job thật."""

    def __init__(self, codes=None, b0_changed=(), b3_status="ok"):
        self.calls, self.codes, self.b0_changed, self.b3_status = [], dict(codes or {}), list(b0_changed), b3_status

    def __call__(self, command, timeout_s, heartbeat, lock_fd):
        script = next(pathlib.Path(c).name for c in command if c.endswith(".py"))
        self.calls.append((script, command, lock_fd))
        queue = self.codes.get(script, [0])
        code = queue.pop(0) if len(queue) > 1 else queue[0]
        if code in (0, 3) and "--result-file" in command:
            out = pathlib.Path(command[command.index("--result-file") + 1])
            body = {"changed": self.b0_changed} if script == "compact_and_clean.py" else {"status": self.b3_status}
            out.write_text(json.dumps(body))
        return code

    def scripts(self):
        return [c[0] for c in self.calls]


class CycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        env = {"SPARK_SUBMIT": "spark-submit", "BATCH_STATE_DIR": str(self.tmp)}
        self.s = sch.Settings(tz=TZ, retry_delay_s=0, state_dir=self.tmp, heartbeat=self.tmp / "hb", env=env)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def runner(self, jobs):
        return sch.Runner(self.s, None, "scheduler", jobs, sleep=lambda _: None)

    def test_dag_in_one_cycle_after_b2_time(self):
        plan = self.s.plan()
        plan.record(date(2026, 12, 13), at(14, 0, 15), True)            # hôm qua đã chốt lúc 00:15
        jobs = FakeJobs(b0_changed=["2026-12-12"])
        now = at(14, 1, 5)                                              # thứ Hai: B3 cũng đến hạn
        status = sch.cycle(plan, self.s, self.runner(jobs), lambda: now)
        self.assertEqual(jobs.scripts(), ["compact_and_clean.py", "daily_stats.py", "correlation_anomaly.py"])
        # B0 vừa ghi lại ngày UTC 12/12, chạm ngày địa phương 12 và 13 (13 đã chốt nhưng có bản ghi trễ).
        self.assertEqual(status["b1"]["days"], ["2026-12-12", "2026-12-13", "2026-12-14"])
        self.assertTrue(plan.b2[date(2026, 12, 13)].done)
        self.assertNotIn("b3", status)                                  # B3 sau 02:00
        jobs2 = FakeJobs(codes={"train_soil_moisture.py": [sch.EXIT_INSUFFICIENT_DATA]}, b3_status=sch.B3_SKIPPED)
        status = sch.cycle(plan, self.s, self.runner(jobs2), lambda: at(14, 2, 5))
        self.assertEqual(status["b3"]["attempts"], 1)                  # mã "chưa đủ dữ liệu" không được thử lại
        self.assertEqual(jobs2.scripts(), ["compact_and_clean.py", "daily_stats.py", "train_soil_moisture.py"])
        self.assertEqual((status["b3"]["status"], plan.b3["2026-W51"].done), (sch.B3_SKIPPED, True))
        b3_cmd = jobs2.calls[2][1]
        self.assertEqual(b3_cmd[b3_cmd.index("--to") + 1], "2026-12-13")
        history = [json.loads(line) for line in self.s.history_file.read_text().splitlines()]
        self.assertEqual([h["job"] for h in history], ["b0", "b1", "b2", "b0", "b1", "b3"])

    def test_late_data_in_a_closed_utc_day_reruns_b1_then_b2(self):
        plan = self.s.plan()
        yesterday = date(2026, 12, 13)
        plan.record(yesterday, at(14, 0, 15), True)
        plan.record(date(2026, 12, 14), at(14, 1, 0), True)
        plan.b2_record(yesterday, at(14, 1, 5), True)
        # 01:10 giờ VN = 18:10Z ngày 13: ngày UTC 12 đã khép; nó chạm ngày địa phương 12 và 13.
        jobs = FakeJobs(b0_changed=["2026-12-12"])
        now = at(14, 1, 10)
        self.assertEqual(plan.due(now), [])
        status = sch.cycle(plan, self.s, self.runner(jobs), lambda: now)
        self.assertEqual(status["b1"]["days"], ["2026-12-12", "2026-12-13"])
        self.assertEqual(status["b2"]["day"], "2026-12-13")
        self.assertEqual(jobs.scripts(), ["compact_and_clean.py", "daily_stats.py", "correlation_anomaly.py"])
        self.assertTrue(plan.b2[yesterday].done)
        self.assertEqual((plan.b2_pending, plan.late_pending), (set(), set()))
        state = json.loads(json.dumps(plan.to_state()))
        restored = self.s.plan()
        restored.load_state(state)
        self.assertIsNone(restored.b2_due(now + timedelta(minutes=5)))

    def test_current_utc_day_changes_do_not_reopen_b2(self):
        plan = self.s.plan()
        yesterday = date(2026, 12, 13)
        plan.record(yesterday, at(14, 0, 15), True)
        plan.b2_record(yesterday, at(14, 1, 5), True)
        # 01:20 giờ VN: ngày UTC 13 vẫn đang mở, đổi vì dữ liệu mới của hôm nay. B1 tính lại hôm qua, B2 không chạy lại.
        jobs = FakeJobs(b0_changed=["2026-12-13"])
        status = sch.cycle(plan, self.s, self.runner(jobs), lambda: at(14, 1, 20))
        self.assertEqual(status["b1"]["days"], ["2026-12-13", "2026-12-14"])
        self.assertNotIn("b2", status)
        self.assertTrue(plan.b2[yesterday].done)

    def test_late_b1_failure_keeps_b2_done_until_correction_succeeds(self):
        plan = self.s.plan()
        yesterday = date(2026, 12, 13)
        plan.record(yesterday, at(14, 0, 15), True)
        plan.b2_record(yesterday, at(14, 1, 5), True)
        jobs = FakeJobs(codes={"daily_stats.py": [1]}, b0_changed=["2026-12-12"])
        status = sch.cycle(plan, self.s, self.runner(jobs), lambda: at(14, 1, 10))
        self.assertFalse(status["b1"]["ok"])
        self.assertNotIn("b2", status)
        self.assertTrue(plan.b2[yesterday].done)
        # Chu kỳ sau B0 không thấy gì mới, nhưng hàng chờ vẫn nhớ dữ liệu trễ: B1 thành công thì B2 chạy lại.
        plan.load_state(json.loads(json.dumps(plan.to_state())))
        status = sch.cycle(plan, self.s, self.runner(FakeJobs()), lambda: at(14, 1, 30))
        self.assertEqual(status["b1"]["days"], ["2026-12-12", "2026-12-13", "2026-12-14"])
        self.assertEqual(status["b2"]["day"], "2026-12-13")

    def test_one_night_runs_b2_for_yesterday_twice_at_most(self):
        """Tick như `serve`: chu kỳ chỉ khi có việc. B0 luôn thấy ngày UTC hiện tại đổi (Q1 ghi mỗi phút), cộng ngày
        UTC vừa khép ở lần B0 đầu tiên sau 00:00Z. B2 cho hôm qua: lúc 01:00 và một lần khi ngày UTC đó khép (07:00)."""
        plan = self.s.plan()
        plan.b3_at = None
        self.s.retention_after = None
        last_b0 = [None]
        runs = []

        def jobs(command, timeout_s, heartbeat, lock_fd):
            script = next(pathlib.Path(c).name for c in command if c.endswith(".py"))
            utc_now = now.astimezone(sch.UTC)
            runs.append((script, now))
            if script == "compact_and_clean.py":
                changed = {utc_now.date()}
                if last_b0[0] is not None and last_b0[0].date() < utc_now.date():
                    changed.add(last_b0[0].date())
                last_b0[0] = utc_now
                out = pathlib.Path(command[command.index("--result-file") + 1])
                out.write_text(json.dumps({"changed": sorted(d.isoformat() for d in changed)}))
            return 0

        runner = sch.Runner(self.s, None, "scheduler", jobs, sleep=lambda _: None)
        now = at(13, 23, 0)
        while now < at(14, 12, 0):
            if sch.has_work(plan, self.s, now):
                sch.cycle(plan, self.s, runner, lambda: now)
            now += timedelta(seconds=sch.TICK_S)
        b2_at = [t for script, t in runs if script == "correlation_anomaly.py" and t.date() == date(2026, 12, 14)]
        self.assertEqual([t.strftime("%H:%M") for t in b2_at], ["01:00", "07:00"])
        b0 = [t for script, t in runs if script == "compact_and_clean.py"]
        self.assertLessEqual(len(b0), 13 * 4 + 2)               # B0 theo nhịp B1 (15 phút), không theo từng tick

    def test_b0_failure_stops_dependents_and_counts_as_attempt(self):
        plan = self.s.plan()
        plan.record(date(2026, 12, 13), at(14, 0, 15), True)
        jobs = FakeJobs(codes={"compact_and_clean.py": [1]})
        status = sch.cycle(plan, self.s, self.runner(jobs), lambda: at(14, 2, 5))
        self.assertEqual(jobs.scripts(), ["compact_and_clean.py", "compact_and_clean.py"])   # 1 lần thử lại
        self.assertEqual(status["b0"]["attempts"], 2)
        self.assertEqual((status["b1"]["skipped"], status["b2"]["skipped"], status["b3"]["skipped"]),
                         ("b0 lỗi", "b0 lỗi", "b0 lỗi"))
        self.assertEqual(plan.b2[date(2026, 12, 13)].failures, 1)
        self.assertIsNone(plan.b2_due(at(14, 2, 10)))                  # chờ backoff, không lặp mỗi tick
        self.assertEqual(plan.b3["2026-W51"].status, "failed")

    def test_b3_failure_without_result_is_failed(self):
        plan = self.s.plan()
        jobs = FakeJobs(codes={"train_soil_moisture.py": [1]})
        status = sch.cycle(plan, self.s, self.runner(jobs), lambda: at(14, 2, 5))
        self.assertEqual((status["b3"]["status"], status["b3"]["attempts"]), ("failed", 2))
        self.assertFalse(plan.b3["2026-W51"].done)

    def test_retry_succeeds_and_timeout_is_not_retried(self):
        jobs = FakeJobs(codes={"daily_stats.py": [1, 0]})
        r = self.runner(jobs).run("b1", sch.b1_command([date(2026, 12, 14)], self.s.env), 60)
        self.assertEqual((r["ok"], r["attempts"]), (True, 2))
        jobs = FakeJobs(codes={"daily_stats.py": [None]})
        r = self.runner(jobs).run("b1", sch.b1_command([date(2026, 12, 14)], self.s.env), 60)
        self.assertEqual((r["ok"], r["attempts"], r["timed_out"]), (False, 1, True))

    def test_retention_runs_daily_under_the_same_lock(self):
        plan = self.s.plan()
        plan.b2_after = None
        plan.b3_at = None
        jobs = FakeJobs()
        status = sch.cycle(plan, self.s, self.runner(jobs), lambda: at(14, 3, 5))
        self.assertTrue(status["retention"]["ok"])
        self.assertEqual(jobs.scripts(), ["compact_and_clean.py", "daily_stats.py", "retention.py"])
        self.assertFalse(plan.retention_due(at(14, 3, 10), self.s.retention_after))
        state = json.loads(json.dumps(plan.to_state()))
        restored = self.s.plan()
        restored.load_state(state)
        self.assertFalse(restored.retention_due(at(14, 3, 10), self.s.retention_after))
        self.assertTrue(restored.retention_due(at(15, 3, 0), self.s.retention_after))

    def test_final_failure_sends_webhook_without_exposing_url(self):
        self.s.env = {**self.s.env, "BATCH_ALERT_WEBHOOK_URL": "http://alerts.internal/hook"}
        jobs = FakeJobs(codes={"daily_stats.py": [1]})
        response = type("Response", (), {"status": 202, "__enter__": lambda self: self,
                                        "__exit__": lambda self, *args: None})()
        with patch("urllib.request.urlopen", return_value=response) as send:
            result = self.runner(jobs).run("b1", sch.b1_command([date(2026, 12, 14)], self.s.env), 60)
        self.assertFalse(result["ok"])
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "http://alerts.internal/hook")
        body = json.loads(request.data)
        self.assertEqual((body["event"], body["job"], body["returncode"]), ("batch_job_failed", "b1", 1))
        self.assertNotIn("BATCH_ALERT_WEBHOOK_URL", request.data.decode())

    def test_b2_failure_is_retried_in_cycle_then_backs_off(self):
        plan = self.s.plan()
        plan.record(date(2026, 12, 13), at(14, 0, 15), True)
        jobs = FakeJobs(codes={"correlation_anomaly.py": [1]})
        sch.cycle(plan, self.s, self.runner(jobs), lambda: at(14, 1, 5))
        self.assertEqual(jobs.scripts().count("correlation_anomaly.py"), 2)
        self.assertEqual(plan.b2[date(2026, 12, 13)].failures, 1)
        self.assertEqual(plan.b2_due(at(14, 1, 20)), date(2026, 12, 13))


class ManualTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        env = {"SPARK_SUBMIT": "spark-submit", "BATCH_STATE_DIR": str(self.tmp)}
        self.s = sch.Settings(tz=TZ, retry_delay_s=0, state_dir=self.tmp, heartbeat=self.tmp / "hb", env=env)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_run_day_follows_the_dag_and_updates_state(self):
        jobs = FakeJobs()
        code = sch.run_day(self.s, date(2026, 12, 13), ["b0", "b1", "b2"], True, 0, jobs, lambda: at(14, 9))
        self.assertEqual(code, 0)
        self.assertEqual(jobs.scripts(), ["compact_and_clean.py", "daily_stats.py", "correlation_anomaly.py"])
        b0 = jobs.calls[0][1]
        self.assertEqual(b0[b0.index("--result-file") + 2:], ["--date", "2026-12-12", "--date", "2026-12-13",
                                                              "--force"])
        self.assertTrue(all(fd is not None for _, _, fd in jobs.calls))   # job con giữ chung khóa
        state = json.loads(self.s.state_file.read_text())
        self.assertIn("2026-12-13", state["finalized"])
        self.assertTrue(state["b2"]["2026-12-13"]["done"])
        # Scheduler đọc trạng thái đó: không chốt lại, không chạy lại B2.
        plan = self.s.plan()
        plan.load_state(state)
        self.assertIsNone(plan.b2_due(at(14, 9)))
        self.assertEqual(plan.due(at(14, 9)), [date(2026, 12, 14)])

    def test_run_day_stops_at_first_failure(self):
        jobs = FakeJobs(codes={"daily_stats.py": [1]})
        self.assertEqual(sch.run_day(self.s, date(2026, 12, 13), ["b0", "b1", "b2"], False, 0, jobs,
                                     lambda: at(14, 9)), 1)
        self.assertEqual(jobs.scripts(), ["compact_and_clean.py", "daily_stats.py", "daily_stats.py"])
        self.assertNotIn("2026-12-13", json.loads(self.s.state_file.read_text())["finalized"])

    def test_busy_lock(self):
        holder = BatchLock(str(self.s.lock_file))
        self.assertTrue(holder.acquire({"job": "scheduler"}))
        try:
            jobs = FakeJobs()
            self.assertEqual(sch.run_day(self.s, date(2026, 12, 13), ["b1"], False, 0, jobs), sch.EXIT_LOCK_BUSY)
            self.assertEqual(jobs.calls, [])
            self.assertEqual(sch.run_locked(self.s, "b3", [sys.executable, "-c", "pass"], 0), sch.EXIT_LOCK_BUSY)
            self.assertEqual(sch.show_status(self.s)["lock"]["holder"]["job"], "scheduler")
        finally:
            holder.release()

    def test_run_passes_exit_code_and_holds_the_lock(self):
        probe = ("import sys; sys.path.insert(0, sys.argv[2]); from batch.joblock import BatchLock; "
                 "sys.exit(7 if BatchLock(sys.argv[1]).holder()['job'] == 'b3' else 1)")
        code = sch.run_locked(self.s, "b3", [sys.executable, "-c", probe, str(self.s.lock_file),
                                             str(ROOT / "bigdata" / "spark")], 0)
        self.assertEqual(code, 7)                                      # lệnh thấy khóa đang do "b3" giữ
        self.assertIsNone(BatchLock(str(self.s.lock_file)).holder())   # xong thì nhả
        last = sch.show_status(self.s)["history"][-1]
        self.assertEqual((last["job"], last["by"], last["returncode"]), ("b3", "manual", 7))


if __name__ == "__main__":
    unittest.main()
