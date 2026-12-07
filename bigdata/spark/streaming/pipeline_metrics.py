"""Metrics luồng thời gian thực (A03-07) → Redis `pipeline:metrics:latest` (packages/contracts/redis_keys.json).

Driver gọi `publish` mỗi 10 s từ vòng lặp chính. Số liệu theo cửa sổ trượt `window_s` giây:

- Theo query: lấy từ `query.recentProgress` (progress JSON của Spark): số bản ghi vào, tốc độ, thời gian batch,
  số offset Kafka chưa đọc (`maxOffsetsBehindLatest`), watermark, số dòng state, số bản ghi bị bỏ vì trễ.
- Toàn pipeline: tốc độ vào và độ trễ lấy từ **Q5** (một query đại diện). Các query cùng đọc `iot.sensor.raw`, cộng
  throughput của chúng sẽ nhân số bản tin thật lên nhiều lần (kế hoạch mục 5.5).
- Độ trễ: Q5 gọi `record_q5_batch` sau khi ghi Redis xong với event_time và ingest_time (bridge) của các bản valid
  trong batch. Đầu-cuối = lúc ghi xong − event_time; ingest = ingest_time − event_time.

Không import pyspark: test chạy bằng Python thường. Redis lỗi chỉ ghi log (tối đa mỗi 5 phút), không làm dừng stream.
"""
import json
import logging
import math
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Callable, Deque, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

log = logging.getLogger("pipeline_metrics")

KEY = "pipeline:metrics:latest"
SERVING_QUERY = "q5_serving"
NO_WATERMARK = "1970-01-01T00:00:00.000Z"
ERROR_LOG_INTERVAL_S = 300


def iso(epoch_s: float) -> str:
    return datetime.fromtimestamp(epoch_s, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    """Phân vị kiểu nearest-rank trên dãy đã sắp xếp; None nếu rỗng."""
    if not values:
        return None
    rank = max(1, math.ceil(q * len(values)))
    return float(values[rank - 1])


def _num(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) or math.isinf(number) else number


def _offsets_behind(progress: Mapping) -> Optional[int]:
    behind = [_num((source.get("metrics") or {}).get("maxOffsetsBehindLatest")) for source in progress.get("sources") or []]
    behind = [b for b in behind if b is not None]
    return int(max(behind)) if behind else None


def query_metrics(name: str, progresses: Sequence[Mapping], now_s: float, span_s: float, window_s: int) -> Dict:
    """Một query: progress gần nhất + tổng trong cửa sổ. `progresses` theo thứ tự thời gian (recentProgress)."""
    latest = progresses[-1]
    window = [p for p in progresses if parse_iso(p["timestamp"]) >= now_s - window_s]
    with_data = [p for p in window if p.get("numInputRows")]
    rows = sum(int(p.get("numInputRows") or 0) for p in window)
    last_data = with_data[-1] if with_data else None
    has_state = bool(latest.get("stateOperators"))
    watermark = (latest.get("eventTime") or {}).get("watermark")
    return {
        "name": name,
        "batch_id": latest.get("batchId"),
        "last_progress_at": latest.get("timestamp"),
        "input_rows_1m": rows,
        "input_rate_1m": round(rows / span_s, 3) if span_s > 0 else None,
        "processing_rate": round(_num(last_data.get("processedRowsPerSecond")) or 0.0, 3) if last_data else None,
        "batch_duration_ms": (last_data or latest).get("durationMs", {}).get("triggerExecution"),
        "offsets_behind": _offsets_behind(latest),
        "watermark": watermark if watermark and watermark != NO_WATERMARK else None,
        "state_rows": sum(int(op.get("numRowsTotal") or 0) for op in latest["stateOperators"]) if has_state else None,
        "dropped_late_1m": (sum(int(op.get("numRowsDroppedByWatermark") or 0)
                                for p in window for op in p.get("stateOperators") or []) if has_state else None),
        # Phục vụ processing_rate_1m của pipeline; không ghi ra Redis.
        "_busy_ms": sum(int((p.get("durationMs") or {}).get("triggerExecution") or 0) for p in with_data),
        "_busy_rows": sum(int(p.get("numInputRows") or 0) for p in with_data),
    }


class PipelineMetrics:
    def __init__(self, window_s: int = 60, clock: Callable[[], float] = time.time, max_samples_per_batch: int = 5000):
        self.window_s = window_s
        self.clock = clock
        self.max_samples_per_batch = max_samples_per_batch
        self.started_at = clock()
        self._lock = threading.Lock()
        self._batches: Deque[Tuple[float, List[float], List[float]]] = deque()
        self._totals = {"ingested": 0, "valid": 0, "invalid": 0}
        self._last_error_log: Optional[float] = None

    def record_q5_batch(self, written_at_s: float, samples: Iterable[Tuple[Optional[int], Optional[int]]],
                        total: int, invalid: int) -> None:
        """`samples`: (event_time ms, ingest_time ms) của bản valid; gọi sau khi Q5 ghi Redis xong."""
        written_ms = written_at_s * 1000
        e2e, ingest = [], []
        for event_ms, ingest_ms in samples:
            if event_ms is None:
                continue
            e2e.append(written_ms - event_ms)
            if ingest_ms is not None:
                ingest.append(float(ingest_ms - event_ms))
        with self._lock:
            self._totals["ingested"] += total
            self._totals["invalid"] += invalid
            self._totals["valid"] += total - invalid
            self._batches.append((written_at_s, e2e, ingest))
            self._prune(self.clock())

    def _prune(self, now_s: float) -> None:
        while self._batches and self._batches[0][0] < now_s - self.window_s:
            self._batches.popleft()

    def snapshot(self, progresses: Mapping[str, Sequence[Mapping]], now_s: Optional[float] = None) -> Dict[str, object]:
        now_s = self.clock() if now_s is None else now_s
        span_s = min(float(self.window_s), max(now_s - self.started_at, 1.0))
        queries = [query_metrics(name, items, now_s, span_s, self.window_s)
                   for name, items in progresses.items() if items]
        with self._lock:
            self._prune(now_s)
            e2e = sorted(v for _, values, _ in self._batches for v in values)
            ingest = sorted(v for _, _, values in self._batches for v in values)
            totals = dict(self._totals)
        serving = next((q for q in queries if q["name"] == SERVING_QUERY), None)
        lags = [q["offsets_behind"] for q in queries if q["offsets_behind"] is not None]
        p50, p95, p95_ingest = percentile(e2e, 0.5), percentile(e2e, 0.95), percentile(ingest, 0.95)
        return {
            "updated_at": iso(now_s),
            "started_at": iso(self.started_at),
            "window_s": self.window_s,
            "ingest_rate_1m": serving["input_rate_1m"] if serving else None,
            "processing_rate_1m": (round(serving["_busy_rows"] / (serving["_busy_ms"] / 1000), 3)
                                   if serving and serving["_busy_ms"] else None),
            "p50_latency_ms": round(p50, 1) if p50 is not None else None,
            "p95_latency_ms": round(p95, 1) if p95 is not None else None,
            "p95_ingest_latency_ms": round(p95_ingest, 1) if p95_ingest is not None else None,
            "latency_samples": len(e2e),
            "spark_lag_events": max(lags) if lags else None,
            "total_ingested": totals["ingested"],
            "total_valid": totals["valid"],
            "total_invalid": totals["invalid"],
            "queries": [{k: v for k, v in q.items() if not k.startswith("_")} for q in queries],
        }

    @staticmethod
    def to_hash(snapshot: Mapping[str, object]) -> Dict[str, str]:
        """Giá trị hash Redis là chuỗi; None → "" (client đọc thành null). Ghi đủ mọi field nên không sót field cũ."""
        out = {}
        for name, value in snapshot.items():
            if name == "queries":
                out[name] = json.dumps(value, separators=(",", ":"))
            else:
                out[name] = "" if value is None else str(value)
        return out

    def publish(self, client, queries, queries_only: bool = False) -> bool:
        """Ghi snapshot và giữ metrics của ứng dụng Spark kia khi hai driver dùng chung hash."""
        try:
            progresses = {query.name: query.recentProgress for query in queries}
            snapshot = self.snapshot(progresses)
            existing = json.loads(client.hget(KEY, "queries") or "[]")
            merged = {item["name"]: item for item in existing if item.get("name")}
            merged.update({item["name"]: item for item in snapshot["queries"]})
            snapshot["queries"] = sorted(merged.values(), key=lambda item: item["name"])
            if queries_only:
                client.hset(KEY, "queries", json.dumps(snapshot["queries"], separators=(",", ":")))
            else:
                client.hset(KEY, mapping=self.to_hash(snapshot))
            return True
        except Exception as exc:  # noqa: BLE001 - Redis/py4j tạm lỗi không được làm chết stream
            now = time.monotonic()
            if self._last_error_log is None or now - self._last_error_log >= ERROR_LOG_INTERVAL_S:
                self._last_error_log = now
                log.warning("Không ghi được %s: %s", KEY, exc)
            return False
