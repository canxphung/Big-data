#!/usr/bin/env python3
"""E6: nhiều người dùng đồng thời trên hệ thống đang chạy (local hoặc cloud), đo từ phía client qua gateway.

Mỗi "người dùng" mở một trang web và gọi đúng các API, đúng nhịp làm mới của trang đó (apps/web/src/pages): tổng quan
(15 s), bảng zone (5 s, 1 + số zone request mỗi lần), chi tiết zone (5 s), cảnh báo (15 s). Trong lúc đó lấy
`/pipeline/metrics` để biết tải đọc có làm chậm nhánh tốc độ (Spark) hay không.

Chỉ gọi GET sau khi đăng nhập: không bật bơm, không sửa cấu hình. Tự dừng khi tỷ lệ lỗi vượt --max-error-rate hoặc
pipeline hết `ok`. Người dùng ảo dùng chung vài tài khoản vì auth giới hạn 10 lần đăng ký/giờ/IP; API đọc không phân
biệt tài khoản nên tải lên core không đổi, nhưng tải đăng nhập đồng thời thì KHÔNG được đo ở đây.

    pip install aiohttp
    python3 scripts/bench_users.py --base-url https://DOMAIN --accounts accounts.json --steps 10,50,100,200

E7 (cả kiến trúc cùng lúc): thêm `--watch-batch` và giữ tải đủ dài để một lượt batch B0 → B1 rơi vào giữa, ví dụ
`--steps 50 --hold-s 720`. Khi đó dữ liệu cảm biến vẫn vào, Spark streaming vẫn chạy, batch chạy, người dùng vẫn đọc.

accounts.json: [{"email": "...", "password": "..."}], để ngoài repo.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import itertools
import json
import os
import random
import resource
import sys
import time
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.a07_harness import new_run_id, summarize_series, write_json  # noqa: E402

API = "/api/v1"
BIGDATA = f"{API}/core-operations/bigdata"
MAX_USERS = 200
# Tỷ lệ trang giả định, không phải số liệu người dùng thật.
PAGE_WEIGHTS = {"home": 0.25, "dashboard": 0.25, "zone_detail": 0.40, "alerts": 0.10}
HISTORY_RANGES = (("1h", 1, "raw"), ("6h", 6, "raw"), ("24h", 24, "agg"), ("7d", 168, "agg"))
SENSORS = ("temperature", "humidity", "soil_moisture", "light", "co2")
CLIENT_TIMEOUT_S = 30.0


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_steps(raw: str, max_users: int = MAX_USERS) -> List[int]:
    steps = [int(part) for part in raw.split(",") if part.strip()]
    if not steps or any(s <= 0 for s in steps):
        raise ValueError("--steps cần các số dương, ví dụ 10,50,100")
    if steps != sorted(steps):
        raise ValueError("--steps phải tăng dần để dừng được trước khi quá tải nặng hơn")
    if steps[-1] > max_users:
        raise ValueError(f"tối đa {max_users} người dùng ảo (nâng bằng --max-users)")
    return steps


def pick_page(rng: random.Random) -> str:
    return rng.choices(list(PAGE_WEIGHTS), weights=list(PAGE_WEIGHTS.values()))[0]


def error_rate(outcomes: Iterable[bool]) -> float:
    items = list(outcomes)
    return (sum(1 for ok in items if not ok) / len(items)) if items else 0.0


def should_abort(recent_ok: Sequence[bool], pipeline_not_ok_streak: int, max_error_rate: float,
                 min_samples: int = 50) -> Optional[str]:
    """Lý do phải dừng, hoặc None. Cần đủ mẫu để một lỗi lẻ không dừng cả lượt đo."""
    if len(recent_ok) >= min_samples and error_rate(recent_ok) > max_error_rate:
        return f"tỷ lệ lỗi {error_rate(recent_ok):.1%} > {max_error_rate:.0%} trong {len(recent_ok)} request gần nhất"
    if pipeline_not_ok_streak >= 3:
        return f"pipeline không còn ok trong {pipeline_not_ok_streak} lần đọc liên tiếp"
    return None


def summarize_requests(rows: Sequence[Mapping[str, Any]], duration_s: float) -> Dict[str, Any]:
    """Tổng hợp theo endpoint và chung. Độ trễ chỉ tính request thành công; lỗi đếm riêng theo loại."""

    def block(items: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        good = [r["ms"] for r in items if r["ok"]]
        return {
            "requests": len(items),
            "rps": round(len(items) / duration_s, 2) if duration_s > 0 else None,
            "errors": len(items) - len(good),
            "error_rate": round(error_rate(r["ok"] for r in items), 4),
            "errors_by_kind": dict(Counter(str(r["status"]) for r in items if not r["ok"])),
            "latency_ms": summarize_series(good),
        }

    names = sorted({r["endpoint"] for r in rows})
    return {
        "all": block(rows),
        "by_endpoint": {n: block([r for r in rows if r["endpoint"] == n]) for n in names},
        "client_queue_ms": summarize_series([r["queue_ms"] for r in rows]),
        "bytes": sum(int(r.get("bytes") or 0) for r in rows),
    }


def summarize_pipeline(samples: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    ok = [s for s in samples if s.get("status") == "ok"]
    return {
        "samples": len(samples),
        "samples_ok": len(ok),
        **{f: summarize_series([s[f] for s in ok if s.get(f) is not None])
           for f in ("ingest_rate_1m", "p50_latency_ms", "p95_latency_ms", "spark_lag_events")},
    }


def batch_runs(samples: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Các lần B1 ghi kết quả mới trong lúc đo: `computed_at` của /daily-stats đổi giá trị. `seen_at` là lúc API lần đầu
    trả kết quả mới, `freshness_s` là tuổi của bản tin cuối cùng batch đã đọc tính tới lúc đó."""
    runs, last = [], None
    for s in samples:
        current = s.get("batch_computed_at")
        if not current:
            continue
        if last and current != last:
            event = s.get("batch_last_event")
            runs.append({"computed_at": current, "last_event": event, "seen_at": s["t"],
                         "freshness_s": round(s["t"] - parse_iso(event), 1) if event else None})
        last = current
    return runs


def parse_iso(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def timeline(rows: Sequence[Mapping[str, Any]], samples: Sequence[Mapping[str, Any]], bucket_s: float = 60.0) -> List[Dict[str, Any]]:
    """Mỗi `bucket_s` giây: tải người dùng, lỗi, độ trễ API, và Spark cùng lúc, để thấy lượt batch có làm chậm hai bên không."""
    times = [r["t"] for r in rows] + [s["t"] for s in samples]
    if not times:
        return []
    begin, out = min(times), []
    for n in range(int((max(times) - begin) // bucket_s) + 1):
        inside = lambda x: begin + n * bucket_s <= x["t"] < begin + (n + 1) * bucket_s  # noqa: E731,B023
        load = [r for r in rows if r["user_load"] and inside(r)]
        pipe = [s for s in samples if inside(s) and s.get("status") == "ok"]
        api = summarize_series([r["ms"] for r in load if r["ok"]])
        peak = lambda field: max((s[field] for s in pipe if s.get(field) is not None), default=None)  # noqa: E731,B023
        out.append({"start": iso(datetime.fromtimestamp(begin + n * bucket_s, timezone.utc)), "requests": len(load),
                    "error_rate": round(error_rate(r["ok"] for r in load), 4), "api_p50_ms": api["p50"],
                    "api_p95_ms": api["p95"], "spark_p95_max_ms": peak("p95_latency_ms"),
                    "spark_lag_max": peak("spark_lag_events"), "ingest_rate_max": peak("ingest_rate_1m")})
    return out


class Session:
    """Client HTTP dùng chung: đo riêng thời gian chờ kết nối ở client và thời gian phục vụ."""

    def __init__(self, base_url: str, connections: int):
        import aiohttp

        self._aiohttp = aiohttp
        self.base = base_url.rstrip("/")
        trace = aiohttp.TraceConfig()

        async def ready(_session, ctx, _params):
            ctx.trace_request_ctx["ready"] = time.perf_counter()

        trace.on_connection_reuseconn.append(ready)
        trace.on_connection_create_end.append(ready)
        self.http = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=connections, keepalive_timeout=60),
            timeout=aiohttp.ClientTimeout(total=CLIENT_TIMEOUT_S), trust_env=True, trace_configs=[trace],
            headers={"User-Agent": "greenhouse-bench", "Accept-Encoding": "gzip"})
        self.rows: List[Dict[str, Any]] = []
        self.recent: deque = deque(maxlen=200)
        self.recording = False
        self.abandoned: Counter = Counter()

    async def login(self, account: Mapping[str, str]) -> str:
        async with self.http.post(f"{self.base}{API}/user-auth/auth/login", json=dict(account),
                                  trace_request_ctx={}) as resp:
            if resp.status != 200:
                raise RuntimeError(f"đăng nhập lỗi {resp.status}")
            return (await resp.json())["tokens"]["accessToken"]

    async def get(self, endpoint: str, path: str, token: Optional[str] = None,
                  params: Optional[Mapping[str, Any]] = None, user_load: bool = True) -> Optional[Any]:
        ctx: Dict[str, float] = {}
        begin = time.perf_counter()
        status: Any = None
        body = b""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            async with self.http.get(self.base + path, params=params, headers=headers, trace_request_ctx=ctx) as resp:
                status = resp.status
                body = await resp.read()
        except asyncio.TimeoutError:
            status = "timeout"
        except self._aiohttp.ClientError as exc:
            status = type(exc).__name__
        except asyncio.CancelledError:  # người dùng rời trang khi chưa có trả lời: trình duyệt cũng hủy
            if self.recording and user_load:
                self.abandoned[endpoint] += 1
            raise
        end = time.perf_counter()
        ready = ctx.get("ready", begin)
        ok = status == 200
        if user_load:
            self.recent.append(ok)
        if self.recording:
            self.rows.append({"t": time.time(), "endpoint": endpoint, "status": status, "ok": ok,
                              "ms": round((end - ready) * 1000, 1), "queue_ms": round((ready - begin) * 1000, 1),
                              "bytes": len(body), "user_load": user_load})
        return json.loads(body) if ok and body[:1] in (b"{", b"[") else None


class VirtualUser:
    """Một tab trình duyệt: các request của một lần làm mới chạy song song, lần sau chờ lần trước xong rồi mới đếm nhịp."""

    def __init__(self, session: Session, token: str, topology: List[Tuple[str, str]], seed: int):
        self.s, self.token, self.topology = session, token, topology
        self.rng = random.Random(seed)
        self.houses = sorted({gh for gh, _ in topology})

    def _get(self, name: str, path: str, params: Optional[Mapping[str, Any]] = None):
        return self.s.get(name, BIGDATA + path, self.token, params)

    def latest(self, gh: str, zone: str):
        return self._get("latest", f"/zones/{gh}/{zone}/latest")

    async def active_alerts(self, gh: str) -> None:
        now = datetime.now(timezone.utc)
        params = {"gh": gh, "status": "active", "limit": 500, "from": iso(now - timedelta(days=7)), "to": iso(now)}
        while True:
            page = await self._get("alerts", "/alerts", params)
            if not page or not page.get("next_cursor"):
                return
            params["cursor"] = page["next_cursor"]

    async def history(self, gh: str, zone: Optional[str], hours: int, source: str, sensor: str) -> None:
        now = datetime.now(timezone.utc)
        params: Dict[str, Any] = {"gh": gh, "sensor_type": sensor, "limit": 2000,
                                  "from": iso(now - timedelta(hours=hours)), "to": iso(now)}
        if zone:
            params["zone"] = zone
        name = "readings" if source == "raw" else "aggregates"
        while True:
            page = await self._get(name, f"/{name}", params)
            if not page or not page.get("next_cursor"):
                return
            params["cursor"] = page["next_cursor"]

    async def overview(self) -> None:
        await self._get("zones", "/zones")
        await asyncio.gather(*(self.latest(gh, z) for gh, z in self.topology))

    async def home(self) -> None:
        await asyncio.gather(self._get("catalog", "/catalog"), self._get("zones", "/zones"),
                             self._get("pipeline", "/pipeline/metrics"))
        await asyncio.gather(*(self.latest(gh, z) for gh, z in self.topology),
                             *(self.active_alerts(gh) for gh in self.houses))

    async def alerts_page(self) -> None:
        await asyncio.gather(self._get("catalog", "/catalog"), self._get("zones", "/zones"))
        await asyncio.gather(*(self.active_alerts(gh) for gh in self.houses))

    async def _every(self, seconds: float, action) -> None:
        while True:
            await action()
            await asyncio.sleep(seconds)

    def loops(self, page: str):
        gh, zone = self.rng.choice(self.topology)
        sensor = self.rng.choice(SENSORS)
        _, hours, source = self.rng.choice(HISTORY_RANGES)
        daily = {"gh": gh, "zone": zone, "sensor_type": sensor, "days": 7}
        if page == "home":
            return [self._every(15, self.home)]
        if page == "alerts":
            return [self._every(15, self.alerts_page)]
        charts = [
            self._every(60, lambda: self.history(gh, zone, hours, source, sensor)),
            self._every(60, lambda: self.history(gh, None, 6, "agg", sensor)),
            self._every(300, lambda: self._get("daily_stats", "/daily-stats", daily)),
            self._get("catalog", "/catalog"),
        ]
        if page == "dashboard":
            return charts + [
                self._every(5, self.overview),
                self._every(15, lambda: asyncio.gather(*(self.active_alerts(h) for h in self.houses))),
                self._every(10, lambda: self._get("pipeline", "/pipeline/metrics")),
            ]
        return charts + [
            self._every(5, lambda: self.latest(gh, zone)),
            self._every(60, lambda: self._get("zones", "/zones")),
            self._every(15, lambda: self.active_alerts(gh)),
            self._every(15, lambda: self._get("pump", f"/zones/{gh}/{zone}/pump")),
        ]

    async def run(self, start_delay: float) -> None:
        await asyncio.sleep(start_delay)
        while True:
            tasks = [asyncio.ensure_future(c) for c in self.loops(pick_page(self.rng))]
            try:
                await asyncio.sleep(self.rng.uniform(30, 75))  # thời gian ở một trang
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


async def monitor(session: Session, token: str, samples: List[Dict[str, Any]], state: Dict[str, int],
                  batch_series: Optional[Mapping[str, Any]] = None) -> None:
    """Đo song song, không tính vào tải người dùng: metrics Spark mỗi 5 s và /health (nền mạng + Caddy + nginx). Có
    `batch_series` thì cứ 15 s đọc thêm thống kê ngày của một cảm biến, để biết B1 ghi kết quả mới lúc nào."""
    for turn in itertools.count():
        body, _ = await asyncio.gather(
            session.get("_pipeline", f"{BIGDATA}/pipeline/metrics", token, user_load=False),
            session.get("_health", "/health", user_load=False))
        status = (body or {}).get("status", "unreachable")
        state["not_ok"] = 0 if status == "ok" else state["not_ok"] + 1
        samples.append({"t": time.time(), "status": status, **{
            k: (body or {}).get(k) for k in ("updated_at", "ingest_rate_1m", "p50_latency_ms", "p95_latency_ms",
                                             "spark_lag_events", "total_ingested")}})
        if batch_series and turn % 3 == 0:
            daily = await session.get("_daily", f"{BIGDATA}/daily-stats", token, batch_series, user_load=False)
            newest = ((daily or {}).get("stats") or [{}])[0]
            samples[-1].update(t=time.time(), batch_computed_at=newest.get("computed_at"),
                               batch_last_event=newest.get("last_event"))
        await asyncio.sleep(5)


async def run_window(session: Session, seconds: float, state: Dict[str, int], max_error_rate: float) -> Tuple[float, Optional[str]]:
    begin = time.monotonic()
    while (elapsed := time.monotonic() - begin) < seconds:
        reason = should_abort(list(session.recent), state["not_ok"], max_error_rate)
        if reason:
            return elapsed, reason
        await asyncio.sleep(1)
    return time.monotonic() - begin, None


async def run(args: argparse.Namespace) -> Dict[str, Any]:
    accounts = json.loads(Path(args.accounts).read_text(encoding="utf-8"))
    session = Session(args.base_url, args.connections)
    samples: List[Dict[str, Any]] = []
    state = {"not_ok": 0}
    users: List[asyncio.Task] = []
    steps_out: List[Dict[str, Any]] = []
    all_rows: List[Dict[str, Any]] = []
    try:
        tokens = [await session.login(a) for a in accounts]
        zones = await session.get("zones", f"{BIGDATA}/zones", tokens[0], user_load=False)
        if not zones:
            raise RuntimeError("không đọc được /zones")
        topology = [(g["greenhouse_id"], z["zone_id"]) for g in zones["greenhouses"] for z in g["zones"]]
        series = ({"gh": topology[0][0], "zone": topology[0][1], "sensor_type": "temperature", "days": 1}
                  if args.watch_batch else None)
        watcher = asyncio.ensure_future(monitor(session, tokens[0], samples, state, series))
        aborted = None
        for target in [0, *args.step_list]:
            ramp = 0.0 if target == 0 else args.ramp_s
            for i in range(len(users), target):
                vu = VirtualUser(session, tokens[i % len(tokens)], topology, args.seed + i)
                users.append(asyncio.ensure_future(vu.run(random.Random(args.seed * 7 + i).uniform(0, max(ramp, 0.1)))))
            if ramp:
                _, aborted = await run_window(session, ramp, state, args.max_error_rate)
            session.rows, session.abandoned, session.recording = [], Counter(), True
            first_sample, cpu0 = len(samples), resource.getrusage(resource.RUSAGE_SELF)
            hold = args.baseline_s if target == 0 else args.hold_s
            duration = 0.0
            if not aborted:
                duration, aborted = await run_window(session, hold, state, args.max_error_rate)
            session.recording = False
            cpu1 = resource.getrusage(resource.RUSAGE_SELF)
            load = [r for r in session.rows if r["user_load"]]
            step = {
                "users": target, "hold_s": round(duration, 1), "aborted": aborted,
                "load": summarize_requests(load, duration), "abandoned": dict(session.abandoned),
                "network_floor_ms": summarize_series([r["ms"] for r in session.rows if r["endpoint"] == "_health" and r["ok"]]),
                "pipeline": summarize_pipeline(samples[first_sample:]),
                "generator_cpu_pct": round(100 * ((cpu1.ru_utime + cpu1.ru_stime) - (cpu0.ru_utime + cpu0.ru_stime))
                                           / duration, 1) if duration else None,
            }
            steps_out.append(step)
            all_rows += [{**r, "users": target} for r in session.rows]
            print(line(step), flush=True)
            if aborted:
                break
        watcher.cancel()
        return {"base_url": args.base_url, "started_at": args.started_at, "seed": args.seed, "accounts": len(accounts),
                "page_weights": PAGE_WEIGHTS, "zones": len(topology), "ramp_s": args.ramp_s, "hold_s": args.hold_s,
                "client_timeout_s": CLIENT_TIMEOUT_S, "steps": steps_out, "pipeline_samples": samples, "_rows": all_rows}
    finally:
        for task in users:
            task.cancel()
        await asyncio.gather(*users, return_exceptions=True)
        await session.http.close()


def line(step: Mapping[str, Any]) -> str:
    load, lat = step["load"]["all"], step["load"]["all"]["latency_ms"]
    pipe = step["pipeline"]
    ms = lambda v: "-" if v is None else f"{v:.0f}"  # noqa: E731
    return (f"users={step['users']:<4} rps={load['rps']} req={load['requests']} err={load['error_rate']:.2%} "
            f"p50/p95/p99={ms(lat['p50'])}/{ms(lat['p95'])}/{ms(lat['p99'])} ms "
            f"floor={ms(step['network_floor_ms']['p50'])} ms | spark e2e p95={ms(pipe['p95_latency_ms']['mean'])} ms "
            f"lag={ms(pipe['spark_lag_events']['max'])} | cpu={step['generator_cpu_pct']}% "
            f"{'DỪNG: ' + step['aborted'] if step['aborted'] else ''}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--accounts", required=True)
    parser.add_argument("--steps", default="10,50,100,200")
    parser.add_argument("--max-users", type=int, default=MAX_USERS)
    parser.add_argument("--baseline-s", type=float, default=30)
    parser.add_argument("--ramp-s", type=float, default=15)
    parser.add_argument("--hold-s", type=float, default=60)
    parser.add_argument("--connections", type=int, default=200)
    parser.add_argument("--max-error-rate", type=float, default=0.05)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--watch-batch", action="store_true",
                        help="E7: theo dõi thêm lượt batch, ghi E7.json có dòng thời gian từng phút (đặt --hold-s dài hơn một lượt)")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--out", default=str(ROOT / "artifacts" / "bench"))
    args = parser.parse_args()
    args.step_list = parse_steps(args.steps, args.max_users)
    args.started_at = iso(datetime.now(timezone.utc))
    name = "E7" if args.watch_batch else "E6"
    out = Path(args.out) / f"{args.run_id or new_run_id()}-{name.lower()}"
    result = asyncio.run(run(args))
    rows = result.pop("_rows")
    if args.watch_batch:
        result.update(batch_runs=batch_runs(result["pipeline_samples"]), timeline=timeline(rows, result["pipeline_samples"]))
        for run_ in result["batch_runs"]:
            print(f"batch mới: tính lúc {run_['computed_at']}, đọc tới {run_['last_event']}, thấy trên API sau {run_['freshness_s']} s")
    write_json(out / f"{name}.json", result)
    fields = ["users", "t", "endpoint", "status", "ok", "ms", "queue_ms", "bytes", "user_load"]
    with (out / f"{name}_requests.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print(f"→ {os.path.relpath(out, ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
