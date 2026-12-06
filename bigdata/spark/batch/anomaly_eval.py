"""Đối chiếu phát hiện bất thường với ground truth (B2, A06-04, ADR-0010). Python thuần, không import pyspark.

Mọi thời điểm là epoch giây (float). Ba loại phát hiện, ba đơn vị đếm:

- **Theo bản ghi** (z-score): một cờ là một bản tin silver. Khớp nhãn theo `message_id` (event ID) với lỗi tức thời,
  hoặc theo thiết bị + khoảng thời gian (± `POINT_TOLERANCE_S`) với lỗi kéo dài.
  Recall chỉ tính trên spike trong khoảng hợp lệ có bản tin trong silver (spike vượt khoảng là invalid, thuộc luật
  realtime `out_of_range`).
- **Theo zone-giờ** (KMeans): một đơn vị là (nhà kính, zone, giờ). Dương khi giờ đó giao một lỗi kéo dài của zone
  (lỗi của node bồn nước: mọi zone của nhà kính, vì mực nước được join vào từng zone). Đếm đủ TP/FP/FN/TN.
- **Cảnh báo realtime** (Q4, Cassandra `iot.alerts`): recall theo đơn vị (nhãn, thiết bị kỳ vọng, luật kỳ vọng);
  precision theo cảnh báo của các luật lỗi (`threshold` không có ground truth nên đếm riêng). Cảnh báo khớp nhãn khi
  cùng luật, thiết bị thuộc lỗi đó, và:
  - `out_of_range` (lỗi tức thời): `started_at` trong [start − 5 s, start + `LATE_S`];
  - luật của lỗi kéo dài: khoảng cảnh báo [started_at, resolved_at] giao [start, end + `LATE_S`]. `started_at` của
    `device_silent` là lần cuối thấy thiết bị, của luật bơm là đầu cửa sổ 60 s, nên có thể trước lúc lỗi bắt đầu;
    so khoảng giao thay vì so `started_at`.

Phạm vi đánh giá: chỉ các lượt chạy simulator (`boot_id`) có ít nhất một nhãn. Lượt không có nhãn có thể là lượt tắt
chèn lỗi hoặc lượt mất nhãn, nên không dùng để tính precision/recall. Nhãn được định danh bằng (`boot_id`, `fault_id`):
simulator trước bản sửa ADR-0010 lặp lại cùng dãy fault_id ở mọi lượt chạy cùng seed.
"""
import json
import math
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

# Luật realtime có ground truth (ADR-0008 bảng `expected`).
REALTIME_RULES = ("out_of_range", "stuck_sensor", "device_silent", "pump_no_flow", "leak")
EPISODE_FAULTS = ("stuck", "dropout", "pump_fault", "leak")
# Cảnh báo bắt đầu sau khi lỗi kết thúc tối đa ngần này giây vẫn tính là của lỗi (started_at là event time).
LATE_S = 120.0
# Lỗi kéo dài: cờ theo bản ghi trong [start − 120 s, end + 120 s] của thiết bị bị lỗi là khớp nhãn.
POINT_TOLERANCE_S = 120.0
# out_of_range gán started_at = event_time của chính bản tin bị chèn.
OUT_OF_RANGE_EARLY_S = 5.0
# device_silent do simulator khởi động lại: lần cuối thấy thiết bị nằm trong một chu kỳ gửi (+ 5 s) trước lúc lượt
# chạy dừng.
PERIOD_SLACK_S = 5.0
# Cờ zone-giờ chỉ đánh giá khi ít nhất nửa giờ nằm trong lượt chạy có nhãn.
HOUR_S = 3600.0
MIN_LABELED_SHARE = 0.5


def scores(matched: int, flags: int, detected: int, positives: int,
           negatives: Optional[int] = None) -> Dict[str, Optional[float]]:
    """precision = cờ khớp nhãn / cờ; recall = nhãn được phát hiện / nhãn; FPR = cờ sai / mẫu âm. None khi mẫu số
    bằng 0 (không biến "không có gì để đo" thành 0 hay 1)."""
    precision = matched / flags if flags else None
    recall = detected / positives if positives else None
    f1 = (2 * precision * recall / (precision + recall)
          if precision is not None and recall is not None and precision + recall else None)
    fpr = (flags - matched) / negatives if negatives else None
    return {"precision": precision, "recall": recall, "f1": f1, "fpr": fpr}


def tolerance_table() -> Dict[str, object]:
    """Tolerance công bố (lưu vào báo cáo và bảng đánh giá)."""
    overlap = "khoảng cảnh báo [started_at, resolved_at] giao [start, end + late_s]"
    return {"late_s": LATE_S, "point_tolerance_s": POINT_TOLERANCE_S,
            "rule_match": {"out_of_range": f"started_at trong [start − {OUT_OF_RANGE_EARLY_S:g} s, start + late_s]",
                           "stuck_sensor": overlap, "device_silent": overlap, "pump_no_flow": overlap, "leak": overlap},
            "restart_window_s": f"[lượt chạy dừng − max period_s − {PERIOD_SLACK_S:g}, lượt chạy dừng + 1]",
            "min_labeled_hour_share": MIN_LABELED_SHARE}


# --- Nhãn --------------------------------------------------------------------------------------------

def build_labels(rows: Iterable[Mapping], boots: Mapping[str, Tuple[float, float]]) -> List[Dict]:
    """Bản ghi ground truth hợp lệ (đã bỏ trùng theo boot_id + fault_id + phase) → một nhãn mỗi (boot_id, fault_id).

    `rows`: fault_id, fault, phase, boot_id, greenhouse_id, zone_id, sensor_type, device_ids, message_ids, start, end
    (epoch hoặc None), expected, details (chuỗi JSON). `boots`: boot_id → (first, last) event time trong silver.
    Lỗi kéo dài không có bản `end` (simulator khởi động lại giữa chừng, ADR-0008) kết thúc lúc lượt chạy của nó
    dừng (`last` của boot) nếu đã có lượt sau; còn đang chạy thì `end = None` (tới hết dữ liệu).
    """
    by_id: Dict[Tuple[str, str], Dict] = {}
    for r in rows:
        label = by_id.setdefault((r["boot_id"], r["fault_id"]), {
            "key": f"{r['boot_id']}/{r['fault_id']}", "fault_id": r["fault_id"], "fault": r["fault"],
            "boot_id": r["boot_id"],
            "kind": "instant" if r["phase"] == "instant" else "episode",
            "greenhouse_id": r["greenhouse_id"], "zone_id": r["zone_id"], "sensor_type": r["sensor_type"],
            "device_ids": list(r["device_ids"] or []), "message_ids": list(r["message_ids"] or []),
            "start": r["start"], "end": None, "expected": [], "details": {}, "end_inferred": False, "phases": set()})
        label["phases"].add(r["phase"])
        details = json.loads(r["details"]) if isinstance(r["details"], str) and r["details"] else (r["details"] or {})
        label["details"].update(details)
        label["expected"] = sorted(set(label["expected"]) | set(r["expected"] or []))
        if r["phase"] in ("instant", "end"):
            label["end"] = r["end"] if r["end"] is not None else r["start"]
            if r["message_ids"]:
                label["message_ids"] = list(r["message_ids"])
    latest_first = max((first for first, _ in boots.values()), default=None)
    for label in by_id.values():
        if label["kind"] == "episode" and "end" not in label["phases"]:
            span = boots.get(label["boot_id"])
            if span and latest_first is not None and span[0] < latest_first:
                label["end"], label["end_inferred"] = span[1], True
        del label["phases"]
    return sorted(by_id.values(), key=lambda l: (l["start"], l["key"]))


def affected_devices(label: Mapping) -> List[str]:
    """Thiết bị mà dữ liệu bị lỗi tác động (để khớp cờ theo bản ghi)."""
    if label["fault"] in ("pump_fault", "leak"):
        return [d for d in label["device_ids"] if d.endswith("-water_flow")]
    return list(label["device_ids"])


def labeled_boots(labels: Iterable[Mapping]) -> Set[str]:
    return {l["boot_id"] for l in labels if l["boot_id"]}


def intervals_of(boots: Mapping[str, Tuple[float, float]], keep: Set[str]) -> List[Tuple[float, float]]:
    return sorted(span for boot, span in boots.items() if boot in keep)


def in_scope(t: float, intervals: Sequence[Tuple[float, float]]) -> bool:
    return any(lo <= t <= hi + 1.0 for lo, hi in intervals)


def overlap_s(start: float, end: float, intervals: Sequence[Tuple[float, float]]) -> float:
    return sum(max(0.0, min(end, b) - max(start, a)) for a, b in intervals)


def restart_windows(boots: Mapping[str, Tuple[float, float]], max_period_s: float) -> List[Tuple[float, float]]:
    """Khoảng quanh lúc một lượt chạy dừng mà có lượt sau (simulator khởi động lại): device_silent ở đây là im lặng
    thật do deploy, không phải lỗi được chèn."""
    spans = sorted(boots.values())
    return [(last - max_period_s - PERIOD_SLACK_S, last + 1.0) for (_, last), _next in zip(spans, spans[1:])]


# --- Cảnh báo realtime --------------------------------------------------------------------------------

def expected_devices(label: Mapping, rule: str) -> List[str]:
    """Thiết bị mà luật phải báo (mẫu số recall)."""
    if rule == "device_silent":
        return list(label["details"].get("silent_expected") or label["device_ids"])
    if rule in ("pump_no_flow", "leak"):
        return affected_devices(label)
    return list(label["device_ids"][:1])


def explaining_devices(label: Mapping, rule: str) -> Set[str]:
    """Thiết bị mà cảnh báo của luật được tính là do lỗi này (precision). Dropout làm cả node im lặng, kể cả cảm biến
    chu kỳ dài mà simulator không ghi vào `silent_expected`."""
    if rule == "device_silent":
        return set(label["device_ids"]) | set(label["details"].get("silent_expected") or [])
    return set(expected_devices(label, rule))


def alert_matches(alert: Mapping, label: Mapping, data_end: float) -> bool:
    rule = alert["rule"]
    if rule not in label["expected"] or alert["device_id"] not in explaining_devices(label, rule):
        return False
    t = alert["started_at"]
    if label["kind"] == "instant":
        return label["start"] - OUT_OF_RANGE_EARLY_S <= t <= label["start"] + LATE_S
    end = label["end"] if label["end"] is not None else data_end
    alert_end = alert.get("resolved_at")
    alert_end = data_end if alert_end is None else alert_end
    return t <= end + LATE_S and alert_end >= label["start"]


def realtime_units(labels: Iterable[Mapping]) -> List[Dict]:
    """Mỗi (nhãn, thiết bị kỳ vọng, luật kỳ vọng) một đơn vị recall."""
    return [{"key": label["key"], "fault_id": label["fault_id"], "fault": label["fault"], "rule": rule,
             "device_id": device, "detected_by": []}
            for label in labels for rule in label["expected"] if rule in REALTIME_RULES
            for device in expected_devices(label, rule)]


def match_alerts(alerts: Iterable[Mapping], labels: Sequence[Mapping], scope: Sequence[Tuple[float, float]],
                 restarts: Sequence[Tuple[float, float]], data_end: float) -> Dict[str, object]:
    """Cảnh báo (`alert_id`, `device_id`, `rule`, `started_at`, `resolved_at`) ↔ nhãn. Trả số theo luật, đơn vị recall
    và cảnh báo không khớp. Cảnh báo ngoài phạm vi (lượt chạy không nhãn) không tính."""
    candidates: Dict[Tuple[str, str], List[Mapping]] = {}
    for label in labels:
        for rule in label["expected"]:
            if rule in REALTIME_RULES:
                for device in explaining_devices(label, rule):
                    candidates.setdefault((device, rule), []).append(label)
    units = realtime_units(labels)
    unit_index = {(u["key"], u["rule"], u["device_id"]): u for u in units}
    per_rule = {rule: {"flags": 0, "matched": 0, "explained_restart": 0} for rule in REALTIME_RULES}
    threshold, out_of_scope, unmatched = 0, 0, []
    for a in alerts:
        t = a["started_at"]
        if not in_scope(t, scope):
            out_of_scope += 1
            continue
        if a["rule"] not in REALTIME_RULES:
            threshold += a["rule"] == "threshold"
            continue
        stats = per_rule[a["rule"]]
        stats["flags"] += 1
        hits = [l for l in candidates.get((a["device_id"], a["rule"]), []) if alert_matches(a, l, data_end)]
        if hits:
            stats["matched"] += 1
            for label in hits:
                unit = unit_index.get((label["key"], a["rule"], a["device_id"]))
                if unit is not None:
                    unit["detected_by"].append(a["alert_id"])
            continue
        restart = a["rule"] == "device_silent" and any(lo <= t <= hi for lo, hi in restarts)
        stats["explained_restart"] += restart
        unmatched.append({"alert_id": a["alert_id"], "device_id": a["device_id"], "rule": a["rule"],
                          "started_at": t, "explained": "simulator_restart" if restart else None})
    for rule, stats in per_rule.items():
        rule_units = [u for u in units if u["rule"] == rule]
        stats["positives"] = len(rule_units)
        stats["detected"] = sum(1 for u in rule_units if u["detected_by"])
    return {"per_rule": per_rule, "threshold_alerts": threshold, "out_of_scope": out_of_scope, "unmatched": unmatched,
            "missed": [{k: u[k] for k in ("fault_id", "fault", "rule", "device_id")} for u in units
                       if not u["detected_by"]]}


# --- Cờ theo bản ghi ----------------------------------------------------------------------------------

def match_points(flags: Iterable[Mapping], labels: Sequence[Mapping]) -> List[Dict]:
    """Gắn nhãn cho từng cờ (`message_id`, `device_id`, `event_time`): event ID trước, rồi khoảng thời gian của lỗi kéo
    dài trên thiết bị bị tác động. Trả bản sao cờ có `gt_fault_id`, `gt_fault`, `gt_match` (None: không khớp)."""
    by_message = {m: l for l in labels if l["kind"] == "instant" for m in l["message_ids"]}
    episodes = [(l, set(affected_devices(l))) for l in labels if l["kind"] == "episode"]
    out = []
    for f in flags:
        label, how = by_message.get(f["message_id"]), "event_id"
        if label is None:
            how = "interval"
            t = f["event_time"]
            for candidate, devices in episodes:
                end = candidate["end"] if candidate["end"] is not None else math.inf
                if f["device_id"] in devices and candidate["start"] - POINT_TOLERANCE_S <= t <= end + POINT_TOLERANCE_S:
                    label = candidate
                    break
        out.append(dict(f, gt_fault_id=label["fault_id"] if label else None, gt_fault=label["fault"] if label else None,
                        gt_match=how if label else None, gt_key=label["key"] if label else None))
    return out


def point_summary(matched: Sequence[Mapping], spike_ids: Set[str]) -> Dict[str, Dict]:
    """`matched`: cờ đã gắn nhãn (trong phạm vi). `spike_ids`: message_id của spike trong khoảng hợp lệ có trong silver
    (mẫu số recall). `any_label`: precision khi mọi nhãn (cả lỗi kéo dài) đều tính là đúng; không có recall."""
    flagged_ids = {f["message_id"] for f in matched}
    spike_flags = sum(1 for f in matched if f["gt_fault"] == "spike" and f["gt_match"] == "event_id")
    any_flags = sum(1 for f in matched if f["gt_fault"] is not None)
    detected = len(spike_ids & flagged_ids)
    n = len(matched)
    by_fault: Dict[str, int] = {}
    for f in matched:
        by_fault[f["gt_fault"] or "-"] = by_fault.get(f["gt_fault"] or "-", 0) + 1
    return {"spike": {"positives": len(spike_ids), "detected": detected, "flags": n, "flags_matched": spike_flags,
                      **scores(spike_flags, n, detected, len(spike_ids))},
            "any_label": {"positives": None, "detected": None, "flags": n, "flags_matched": any_flags,
                          **scores(any_flags, n, 0, 0)},
            "flags_by_fault": dict(sorted(by_fault.items()))}


# --- Cờ theo zone-giờ ---------------------------------------------------------------------------------

def hour_positives(greenhouse_id: str, zone_id: str, hour_start: float, labels: Sequence[Mapping],
                   data_end: float) -> List[str]:
    """Loại lỗi kéo dài giao giờ [hour_start, +1 h) của zone (lỗi node bồn nước: mọi zone của nhà kính)."""
    faults = []
    for l in labels:
        if l["kind"] != "episode" or l["greenhouse_id"] != greenhouse_id:
            continue
        if l["zone_id"] is not None and l["zone_id"] != zone_id:
            continue
        end = l["end"] if l["end"] is not None else data_end
        if min(end, hour_start + HOUR_S) - max(l["start"], hour_start) > 0:
            faults.append(l["fault"])
    return sorted(set(faults))


def hour_summary(hours: Sequence[Mapping], labels: Sequence[Mapping], scope: Sequence[Tuple[float, float]],
                 data_end: float) -> Dict[str, object]:
    """`hours`: zone-giờ đã chấm (greenhouse_id, zone_id, hour_start, flagged). Trả số đếm và danh sách zone-giờ trong
    phạm vi kèm loại lỗi giao giờ đó."""
    tp = fp = fn = tn = 0
    per_fault = {f: {"positives": 0, "detected": 0} for f in EPISODE_FAULTS}
    evaluated, skipped = [], 0
    for h in hours:
        if overlap_s(h["hour_start"], h["hour_start"] + HOUR_S, scope) < MIN_LABELED_SHARE * HOUR_S:
            skipped += 1
            continue
        faults = hour_positives(h["greenhouse_id"], h["zone_id"], h["hour_start"], labels, data_end)
        positive = bool(faults)
        if positive and h["flagged"]:
            tp += 1
        elif positive:
            fn += 1
        elif h["flagged"]:
            fp += 1
        else:
            tn += 1
        for f in faults:
            per_fault[f]["positives"] += 1
            per_fault[f]["detected"] += bool(h["flagged"])
        evaluated.append(dict(h, faults=faults))
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "out_of_scope": skipped,
            **scores(tp, tp + fp, tp, tp + fn, fp + tn),
            "per_fault": per_fault, "hours": evaluated}


def hour_label(h: Mapping, labels: Sequence[Mapping], data_end: float) -> Optional[Dict]:
    """Nhãn đầu tiên (theo start) giao zone-giờ, để gắn vào cờ KMeans."""
    for l in labels:
        if l["kind"] != "episode" or l["greenhouse_id"] != h["greenhouse_id"]:
            continue
        if l["zone_id"] is not None and l["zone_id"] != h["zone_id"]:
            continue
        end = l["end"] if l["end"] is not None else data_end
        if min(end, h["hour_start"] + HOUR_S) - max(l["start"], h["hour_start"]) > 0:
            return l
    return None
