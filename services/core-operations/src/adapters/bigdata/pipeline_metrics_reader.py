"""Đọc Redis `pipeline:metrics:latest` (driver Spark ghi mỗi 10 s, redis_keys.json 1.3.0) cho /pipeline/metrics.

Hash chỉ có chuỗi: "" là null. Trạng thái: `ok` khi updated_at trong `stale_after_s`, `stale` khi cũ hơn (số liệu là
của lần ghi cuối, không phải hiện tại), `unavailable` khi chưa có key.
"""
import json
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

KEY = "pipeline:metrics:latest"
STALE_AFTER_S = 30
FLOAT_FIELDS = ("ingest_rate_1m", "processing_rate_1m", "p50_latency_ms", "p95_latency_ms", "p95_ingest_latency_ms")
INT_FIELDS = ("window_s", "latency_samples", "spark_lag_events", "total_ingested", "total_valid", "total_invalid")
TEXT_FIELDS = ("updated_at", "started_at")


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else (value or "")


def _number(value: str, kind):
    if value == "":
        return None
    try:
        return kind(float(value)) if kind is int else float(value)
    except ValueError:
        return None


def parse_metrics(raw: Mapping[Any, Any], now: datetime, stale_after_s: int = STALE_AFTER_S) -> Dict[str, Any]:
    fields = {_text(k): _text(v) for k, v in (raw or {}).items()}
    out: Dict[str, Any] = {name: None for name in TEXT_FIELDS + FLOAT_FIELDS + INT_FIELDS}
    out.update(status="unavailable", age_s=None, stale_after_s=stale_after_s, queries=[])
    if not fields:
        return out
    for name in TEXT_FIELDS:
        out[name] = fields.get(name) or None
    for name in FLOAT_FIELDS:
        out[name] = _number(fields.get(name, ""), float)
    for name in INT_FIELDS:
        out[name] = _number(fields.get(name, ""), int)
    try:
        out["queries"] = json.loads(fields.get("queries") or "[]")
    except ValueError:
        out["queries"] = []
    age: Optional[float] = None
    if out["updated_at"]:
        try:
            age = (now - datetime.fromisoformat(out["updated_at"].replace("Z", "+00:00"))).total_seconds()
        except ValueError:
            age = None
    out["age_s"] = round(age, 1) if age is not None else None
    out["status"] = "ok" if age is not None and age <= stale_after_s else "stale"
    return out


def read_pipeline_metrics(redis, now: Optional[datetime] = None) -> Dict[str, Any]:
    return parse_metrics(redis.hgetall(KEY), now or datetime.now(timezone.utc))
