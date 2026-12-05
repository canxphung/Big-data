"""Luật cảnh báo Q4 theo từng thiết bị (docs/design/bigdata-design.md, "Rule cảnh báo"). Python thuần.

Spark gọi `DeviceAlerts` trong `applyInPandasWithState`, mỗi thiết bị `(greenhouse, zone, sensor)` một trạng thái
(JSON). Chỉ phát sự kiện khi một episode mở, đổi mức, hoặc phục hồi; `alert_id` là hash của
`(device_id, rule, started_at)`, nên xử lý lại cùng dữ liệu cho cùng alert (ghi Cassandra/Kafka idempotent).

| Rule | Điều kiện | Mức |
| --- | --- | --- |
| threshold | status warning/critical (catalog), giữ ≥ 3 bản ghi liên tiếp mới đổi mức (chống nháy) | theo status |
| out_of_range | bản ghi ngoài valid_range; phục hồi khi có bản ghi hợp lệ | warning |
| stuck_sensor | ≥ 10 bản ghi trong 10 phút, giá trị không đổi và nằm trong (valid_min, valid_max) | warning |
| device_silent | không có bản ghi trong stale_after_s (processing time, Spark timeout) | warning |
| pump_no_flow | bơm ON đã ≥ 30 s và trung bình water_flow < 0,5 L/min | critical |
| leak | bơm OFF đã ≥ 30 s và trung bình water_flow > 0,5 L/min | warning |

Giá trị kẹt ở đúng cận (ánh sáng 0 lux ban đêm, lưu lượng 0 khi bơm tắt, bồn đầy 100 %) là hợp lệ về vật lý nên không
tính là stuck. Luật bơm đánh giá cửa sổ kết thúc trước bản ghi lưu lượng mới nhất `PUMP_EVAL_DELAY_S` giây, vì trạng
thái bơm đi trên topic khác và có thể tới ở micro-batch sau; trạng thái bơm tại mỗi thời điểm lấy theo event_time.
"""
import hashlib
import json
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional

SCHEMA_VERSION = 1
FLAP_COUNT = 3
STUCK_WINDOW_MS = 10 * 60_000
STUCK_MIN_READINGS = 10
PUMP_WINDOW_MS = 60_000
# Trạng thái bơm và lưu lượng đi qua cùng bridge (trễ cỡ ms) nhưng có thể rơi vào hai micro-batch liên tiếp: 10 s
# = 2 chu kỳ trigger. Phát hiện pump_no_flow ≈ 30 s ổn định + 8 s gom 5 mẫu + 10 s + một batch < 1 phút.
PUMP_EVAL_DELAY_S = 10
PUMP_MIN_READINGS = 5
PUMP_HISTORY = 20

RULE_LABEL = {
    "threshold": "vượt ngưỡng", "out_of_range": "giá trị ngoài khoảng hợp lệ (nghi cảm biến lỗi)",
    "stuck_sensor": "cảm biến đứng giá trị", "device_silent": "thiết bị không gửi dữ liệu",
    "pump_no_flow": "bơm chạy nhưng không có lưu lượng", "leak": "có lưu lượng khi bơm tắt (nghi rò rỉ)",
}


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def alert_id(device_id: str, rule: str, started_ms: int) -> str:
    return hashlib.sha256(f"{device_id}|{rule}|{started_ms}".encode()).hexdigest()[:24]


class DeviceAlerts:
    """Trạng thái cảnh báo của một thiết bị. `definition` là mục cảm biến trong sensor_catalog.json."""

    def __init__(self, greenhouse_id: str, zone_id: Optional[str], sensor_type: str, definition: dict,
                 state_json: Optional[str] = None):
        self.greenhouse_id, self.zone_id, self.sensor_type = greenhouse_id, zone_id, sensor_type
        self.device_id = f"{greenhouse_id}-{zone_id}-{sensor_type}" if zone_id else f"{greenhouse_id}-{sensor_type}"
        self.d = definition
        self.s = json.loads(state_json) if state_json else {
            "last_ms": None, "level": "normal", "pending": None, "pending_n": 0, "pending_ms": None,
            "episodes": {}, "stuck": [], "pump": [], "flow": [],
        }

    def state_json(self) -> str:
        return json.dumps(self.s, separators=(",", ":"))

    # --- sự kiện ra ---------------------------------------------------------------------------

    def _event(self, transition: str, rule: str, episode: dict, at_ms: int) -> Dict:
        resolved = transition == "resolved"
        return {
            "schema_version": SCHEMA_VERSION, "alert_id": episode["id"], "transition": transition,
            "greenhouse_id": self.greenhouse_id, "zone_id": self.zone_id, "device_id": self.device_id,
            "sensor_type": self.sensor_type, "rule": rule, "severity": episode["severity"],
            "value": episode.get("value"), "threshold": episode.get("threshold"),
            "message": episode["message"], "started_at": iso(episode["start"]), "event_time": iso(at_ms),
            "resolved": resolved, "resolved_at": iso(at_ms) if resolved else None,
        }

    def _message(self, rule: str, severity: str, value, threshold) -> str:
        label = self.d.get("label", self.sensor_type)
        unit = self.d.get("unit", "")
        parts = [f"{label}: {RULE_LABEL[rule]}"]
        if value is not None:
            parts.append(f"giá trị {value:g} {unit}".rstrip())
        if threshold is not None:
            parts.append(f"ngưỡng {threshold:g} {unit}".rstrip())
        return ", ".join(parts) + (" (nguy hiểm)" if severity == "critical" else "")

    def _set(self, out: List[Dict], rule: str, severity: Optional[str], at_ms: int, value=None, threshold=None,
             start_ms: Optional[int] = None) -> None:
        """Đưa rule về `severity` (None = không có cảnh báo); phát opened/changed/resolved khi đổi."""
        current = self.s["episodes"].get(rule)
        if severity is None:
            if current:
                out.append(self._event("resolved", rule, current, at_ms))
                del self.s["episodes"][rule]
            return
        if current and current["severity"] == severity:
            return
        if current:  # đổi mức trong cùng episode: giữ alert_id
            current.update(severity=severity, value=value, threshold=threshold,
                           message=self._message(rule, severity, value, threshold))
            out.append(self._event("changed", rule, current, at_ms))
            return
        start = start_ms if start_ms is not None else at_ms
        episode = {"id": alert_id(self.device_id, rule, start), "start": start, "severity": severity, "value": value,
                   "threshold": threshold, "message": self._message(rule, severity, value, threshold)}
        self.s["episodes"][rule] = episode
        out.append(self._event("opened", rule, episode, at_ms))

    # --- luật theo bản ghi --------------------------------------------------------------------

    def _crossed(self, value: float, level: str) -> Optional[float]:
        rule = self.d.get("status_rule", {})
        if level == "critical":
            below, above = rule.get("critical_below"), rule.get("critical_above")
        else:
            below, above = rule.get("normal_min"), rule.get("normal_max")
        if below is not None and value < below:
            return below
        if above is not None and value > above:
            return above
        return None

    def _threshold(self, out, ts: int, value: float, status: str) -> None:
        if status not in ("normal", "warning", "critical"):
            return  # unknown (water_flow, ngoài catalog): luật bơm lo
        if status == self.s["level"]:
            self.s["pending"], self.s["pending_n"], self.s["pending_ms"] = None, 0, None
            return
        if status != self.s["pending"]:
            self.s["pending"], self.s["pending_n"], self.s["pending_ms"] = status, 0, ts
        self.s["pending_n"] += 1
        if self.s["pending_n"] < FLAP_COUNT:
            return
        self.s["level"] = status
        start = self.s["pending_ms"]
        self.s["pending"], self.s["pending_n"], self.s["pending_ms"] = None, 0, None
        if status == "normal":
            self._set(out, "threshold", None, ts)
        else:
            self._set(out, "threshold", status, ts, value, self._crossed(value, status), start_ms=start)

    def _stuck(self, out, ts: int, value: float) -> None:
        window = [p for p in self.s["stuck"] if p[0] > ts - STUCK_WINDOW_MS] + [[ts, value]]
        self.s["stuck"] = window
        values = [p[1] for p in window]
        lo, hi = self.d["valid_range"]["min"], self.d["valid_range"]["max"]
        if len(window) >= STUCK_MIN_READINGS and max(values) == min(values) and lo < value < hi:
            self._set(out, "stuck_sensor", "warning", ts, value, start_ms=window[0][0])
        elif max(values) != min(values):
            self._set(out, "stuck_sensor", None, ts)

    def _pump_state_at(self, ts: int):
        """(state, since_ms) của bơm tại thời điểm ts theo event_time, hoặc (None, None)."""
        state = since = None
        for t, s in self.s["pump"]:
            if t > ts:
                break
            if s != state:
                state, since = s, t
        return state, since

    def _pump_rules(self, out, latest_flow_ms: int) -> None:
        cross = self.d.get("status_rule", {})
        if cross.get("type") != "pump_state_cross_rule":
            return
        t_eval = latest_flow_ms - PUMP_EVAL_DELAY_S * 1000
        state, since = self._pump_state_at(t_eval)
        if state is None:
            return
        start = max(since + cross["pump_on_no_flow_after_s"] * 1000, t_eval - PUMP_WINDOW_MS)
        flows = [v for t, v in self.s["flow"] if start <= t <= t_eval]
        if start >= t_eval or len(flows) < PUMP_MIN_READINGS:
            return  # bơm vừa đổi trạng thái hoặc thiếu dữ liệu: chưa kết luận
        mean = sum(flows) / len(flows)
        no_flow = state == "on" and mean < cross["pump_on_no_flow_below"]
        leak = state == "off" and mean > cross["pump_off_leak_above"]
        mean = round(mean, 3)
        if no_flow:
            self._set(out, "leak", None, t_eval)
            self._set(out, "pump_no_flow", "critical", t_eval, mean, cross["pump_on_no_flow_below"], start_ms=start)
        elif leak:
            self._set(out, "pump_no_flow", None, t_eval)
            self._set(out, "leak", "warning", t_eval, mean, cross["pump_off_leak_above"], start_ms=start)
        else:
            self._set(out, "pump_no_flow", None, t_eval)
            self._set(out, "leak", None, t_eval)

    # --- đầu vào ------------------------------------------------------------------------------

    def process(self, events: Iterable[Dict]) -> List[Dict]:
        """`events`: dict có `kind` ('reading' | 'pump'), `ts` (epoch ms event_time) và
        reading: `value`, `status`, `quality`, `error_reason`; pump: `pump_state` ('on' | 'off')."""
        out: List[Dict] = []
        silent = self.s["episodes"].get("device_silent")
        latest_flow = None
        for e in sorted(events, key=lambda e: e["ts"]):
            ts = e["ts"]
            if e["kind"] == "pump":
                self.s["pump"] = sorted(self.s["pump"] + [[ts, e["pump_state"]]])[-PUMP_HISTORY:]
                continue
            if self.s["last_ms"] is not None and ts <= self.s["last_ms"]:
                continue  # trễ hoặc trùng so với bản đã xử lý: không làm đảo thứ tự episode
            self.s["last_ms"] = ts
            if silent:
                self._set(out, "device_silent", None, ts)
                silent = None
            if e.get("quality") != "valid":
                if e.get("error_reason") == "out_of_range":
                    lo, hi = self.d["valid_range"]["min"], self.d["valid_range"]["max"]
                    value = e.get("value")
                    bound = lo if value is not None and value < lo else hi
                    self._set(out, "out_of_range", "warning", ts, value, bound)
                continue
            value = float(e["value"])
            self._set(out, "out_of_range", None, ts)
            self._threshold(out, ts, value, e.get("status"))
            self._stuck(out, ts, value)
            if self.d.get("status_rule", {}).get("type") == "pump_state_cross_rule":
                self.s["flow"] = [p for p in self.s["flow"] if p[0] > ts - 3 * PUMP_WINDOW_MS] + [[ts, value]]
                latest_flow = ts
        if latest_flow is not None:
            self._pump_rules(out, latest_flow)
        return out

    def on_timeout(self) -> List[Dict]:
        """Không có bản ghi trong stale_after_s (processing time): mở device_silent từ lần cuối thấy."""
        out: List[Dict] = []
        if self.s["last_ms"] is not None:
            self._set(out, "device_silent", "warning", self.s["last_ms"], start_ms=self.s["last_ms"])
        return out
