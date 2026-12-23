"""Chèn lỗi có kiểm soát và ground truth (A02-03, ADR-0008).

Hai cách kích hoạt, dùng chung một bộ áp lỗi:

- **Ngẫu nhiên theo seed** (`SIM_FAULTS=on`): lỗi theo bản ghi rút một số ngẫu nhiên cho mỗi bản tin (tỷ lệ theo
  thiết kế mục 4); lỗi kéo dài là quá trình Poisson theo số lần mỗi ngày cho mỗi zone. RNG riêng
  (`{seed}:faults`), nên bật/tắt lỗi không làm lệch mô hình vật lý; cùng seed và cùng chuỗi thời gian cho cùng lỗi.
- **Lệnh MQTT** `sim/fault/inject` (JSON, xem README): lỗi theo bản ghi gắn vào bản tin kế tiếp của thiết bị, lỗi
  kéo dài bắt đầu ngay.

Mọi lỗi sinh một bản ghi ground truth (`packages/contracts/schemas/ground_truth.v1.schema.json`) trên MQTT
`sim/ground_truth`; bridge chuyển vào Kafka `iot.sim.ground_truth`. Lỗi theo bản ghi có `phase = instant`; lỗi kéo dài
có `start` và `end` cùng `fault_id`. `expected` ghi tầng hoặc luật nào của pipeline nên nhận ra lỗi, để đo
precision/recall.

Không có I/O: các hàm trả `Outgoing` để simulation gửi đi.
"""
import heapq
import itertools
import json
import logging
import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Dict, List, Mapping, Optional, Tuple

if TYPE_CHECKING:  # tránh import vòng
    from .simulation import Device, Outgoing, Simulation

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
POINT_FAULTS = ("spike", "duplicate", "late", "malformed")
EPISODE_FAULTS = ("stuck", "dropout", "pump_fault", "leak")
FAULTS = POINT_FAULTS + EPISODE_FAULTS
CONTROL_NODE = "sim/control"
CONTROL_STATUS_TOPIC = "sim/status"
COMMAND_TOPIC = "sim/fault/inject"
TOPOLOGY_TOPIC = "sim/topology/config"
GROUND_TRUTH_TOPIC = "sim/ground_truth"

# Biến thiên tự nhiên ngắn hạn của từng loại cảm biến (đơn vị của cảm biến); spike = ±SPIKE_SIGMAS lần.
SPIKE_SIGMA = {"temperature": 1.0, "humidity": 3.0, "light": 600.0, "soil_moisture": 2.0, "co2": 40.0,
               "soil_temperature": 0.4, "soil_ph": 0.1, "soil_ec": 0.15, "water_level": 2.0, "water_flow": 0.5}
SPIKE_SIGMAS = 5
# Tỷ lệ spike vượt hẳn khoảng hợp lệ (cảm biến hỏng): thành invalid out_of_range và mở cảnh báo ngay.
EXTREME_SPIKE_SHARE = 0.1
DUPLICATE_DELAY_S = (0.0, 10.0)
LATE_DELAY_S = (30.0, 300.0)
WATERMARK_S = 120  # watermark của Q3 (ADR-0004): trễ hơn thì cửa sổ 1 phút đã chốt, chỉ bronze/batch còn thấy
WRONG_UNIT = {"temperature": "°F", "soil_temperature": "°F", "humidity": "ratio", "soil_moisture": "ratio",
              "water_level": "ratio", "light": "klux", "co2": "ppb", "soil_ph": "mV", "soil_ec": "uS/cm",
              "water_flow": "L/h"}
MALFORMED_EXPECTED = {"truncated": "invalid_json", "missing_field": "invalid_schema", "wrong_unit": "unit_mismatch"}
# Stuck chỉ chọn cảm biến biến thiên liên tục; ánh sáng ban đêm và lưu lượng khi bơm tắt vốn đứng yên ở 0.
STUCK_SENSORS = ("temperature", "humidity", "soil_moisture", "co2", "soil_temperature")
# Luật stuck_sensor của Q4 cần cả cửa sổ 10 phút toàn giá trị giống nhau (và ≥ 10 bản), nên stuck mặc định 15 phút.
STUCK_RULE_WINDOW_S = 600
STUCK_RULE_MIN_SAMPLES = 10
DEFAULT_DURATION_S = {"stuck": 900, "pump_fault": 300, "leak": 300}
DROPOUT_DURATION_S = (120, 300)
MAX_DURATION_S = 3600
LEAK_LPM = 1.2  # > ngưỡng pump_off_leak_above 0,5 L/min của catalog
MAX_MESSAGE_IDS = 500


def silence_gap_s(next_due: datetime, period_s: float, start: datetime, end: datetime) -> float:
    """Khoảng im lặng thật của một thiết bị khi node mất kết nối trong [start, end): từ bản gửi cuối trước lỗi tới bản
    đầu tiên sau lỗi, theo lịch gửi (`next_due` là lần đo kế tiếp lúc lỗi bắt đầu). Luật device_silent so khoảng
    này, không phải thời lượng lỗi, với stale_after_s."""
    last = next_due - timedelta(seconds=period_s)
    first_after = next_due
    if first_after < end:
        steps = -(-(end - first_after).total_seconds() // period_s)  # làm tròn lên
        first_after += timedelta(seconds=steps * period_s)
    return (first_after - last).total_seconds()


def _iso(moment: datetime) -> str:
    from .simulation import iso_utc

    return iso_utc(moment)


@dataclass(frozen=True)
class FaultConfig:
    random_enabled: bool = False
    commands_enabled: bool = True
    run_id: str = ""
    spike_rate: float = 0.001
    duplicate_rate: float = 0.005
    late_rate: float = 0.01
    malformed_rate: float = 0.0005
    stuck_per_day: float = 1.0       # mỗi zone
    dropout_per_day: float = 1.0     # mỗi node (zone hoặc bồn nước nhà kính)
    pump_fault_per_day: float = 0.0  # mỗi zone; mặc định chỉ chèn bằng lệnh (kịch bản demo)
    leak_per_day: float = 0.0

    @property
    def active(self) -> bool:
        return self.random_enabled or self.commands_enabled

    @classmethod
    def from_env(cls, env: Mapping[str, str], run_id: str) -> "FaultConfig":
        def flag(name: str, default: bool) -> bool:
            value = (env.get(name) or "").strip().lower()
            return default if not value else value in ("1", "true", "yes", "on")

        def num(name: str, default: float) -> float:
            value = (env.get(name) or "").strip()
            number = float(value) if value else default
            if number < 0:
                raise ValueError(f"{name} phải ≥ 0")
            return number

        config = cls(
            random_enabled=flag("SIM_FAULTS", False),
            commands_enabled=flag("SIM_FAULT_COMMANDS", True),
            run_id=(env.get("SIM_RUN_ID") or "").strip() or run_id,
            spike_rate=num("SIM_FAULT_SPIKE_RATE", cls.spike_rate),
            duplicate_rate=num("SIM_FAULT_DUPLICATE_RATE", cls.duplicate_rate),
            late_rate=num("SIM_FAULT_LATE_RATE", cls.late_rate),
            malformed_rate=num("SIM_FAULT_MALFORMED_RATE", cls.malformed_rate),
            stuck_per_day=num("SIM_FAULT_STUCK_PER_DAY", cls.stuck_per_day),
            dropout_per_day=num("SIM_FAULT_DROPOUT_PER_DAY", cls.dropout_per_day),
            pump_fault_per_day=num("SIM_FAULT_PUMP_FAULT_PER_DAY", cls.pump_fault_per_day),
            leak_per_day=num("SIM_FAULT_LEAK_PER_DAY", cls.leak_per_day),
        )
        if config.spike_rate + config.duplicate_rate + config.late_rate + config.malformed_rate > 1:
            raise ValueError("tổng tỷ lệ lỗi theo bản ghi phải ≤ 1")
        return config


@dataclass
class Episode:
    fault_id: str
    fault: str
    trigger: str
    target: str                  # node ("gh01/z1") hoặc device_id
    greenhouse_id: str
    zone_id: Optional[str]
    sensor_type: Optional[str]
    device_ids: List[str]
    start: datetime
    end_at: datetime
    details: dict = field(default_factory=dict)
    message_ids: List[str] = field(default_factory=list)
    affected: int = 0            # stuck: bản bị đóng băng; dropout: bản không gửi
    value: Optional[float] = None
    pump_forced: bool = False


class FaultInjector:
    def __init__(self, config: FaultConfig, seed: int):
        self.config = config
        self.seed = seed
        self.rng = random.Random(f"{seed}:faults")
        self._id_rng: Optional[random.Random] = None
        self._id_boot: Optional[str] = None
        self.episodes: Dict[Tuple[str, str], Episode] = {}
        self.armed: Dict[str, List[dict]] = {}          # device_id → lỗi theo bản ghi chờ bản tin kế tiếp
        # (giờ gửi, thứ tự, bản tin, tham số ground truth phát cùng lúc gửi hoặc None)
        self._pending: List[Tuple[datetime, int, "Outgoing", Optional[dict]]] = []
        self._order = itertools.count()
        self.counts: Dict[str, int] = {}

    # --- Tiện ích ---------------------------------------------------------------------------

    def _fault_id(self, sim: "Simulation") -> str:
        """fault_id duy nhất giữa các lượt chạy: RNG riêng theo boot_id (như message_id). Không lấy số từ RNG chèn lỗi,
        nên cùng seed vẫn cho cùng chuỗi lỗi; trước đây mọi lượt cùng seed lặp lại cùng dãy fault_id."""
        if self._id_rng is None or self._id_boot != sim.boot_id:
            self._id_rng, self._id_boot = random.Random(f"{self.seed}:{sim.boot_id}:fault_id"), sim.boot_id
        return str(uuid.UUID(int=self._id_rng.getrandbits(128), version=4))

    def _record(self, sim: "Simulation", fault: str, phase: str, trigger: str, *, fault_id: str,
                greenhouse_id: str, zone_id: Optional[str], sensor_type: Optional[str], device_ids: List[str],
                message_ids: List[str], start: datetime, end: Optional[datetime], expected: List[str],
                details: dict) -> "Outgoing":
        from .simulation import Outgoing

        if phase != "start":
            self.counts[fault] = self.counts.get(fault, 0) + 1
        doc = {
            "schema_version": SCHEMA_VERSION, "run_id": self.config.run_id, "boot_id": sim.boot_id,
            "fault_id": fault_id, "fault": fault, "phase": phase, "trigger": trigger,
            "greenhouse_id": greenhouse_id, "zone_id": zone_id, "sensor_type": sensor_type,
            "device_ids": device_ids, "message_ids": message_ids[:MAX_MESSAGE_IDS],
            "start": _iso(start), "end": _iso(end) if end else None, "expected": expected,
            "details": details, "emitted_at": _iso(sim.now),
        }
        payload = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return Outgoing(CONTROL_NODE, GROUND_TRUTH_TOPIC, payload)

    def schedule(self, due: datetime, out: "Outgoing", truth: Optional[dict] = None) -> None:
        heapq.heappush(self._pending, (due, next(self._order), out, truth))

    def release(self, sim: "Simulation", t: datetime) -> List["Outgoing"]:
        """Bản tin bị giữ lại (trễ, bản trùng gửi sau) đã tới giờ gửi, kèm ground truth của nó. Ground truth chỉ phát
        lúc bản tin thật sự được gửi: simulator dừng trước giờ gửi thì cả hai cùng mất, nhãn không nói sai."""
        out = []
        while self._pending and self._pending[0][0] <= t:
            _due, _order, message, truth = heapq.heappop(self._pending)
            out.append(message)
            if truth is not None:
                out.append(self._record(sim, **truth))
        return out

    def close(self, sim: "Simulation", t: datetime) -> List["Outgoing"]:
        """Kết thúc một lượt chạy có điểm dừng (backfill): gửi mọi bản tin còn giữ (kèm nhãn) và đóng mọi lỗi kéo dài
        tại `t`, để mỗi nhãn đều có bản tin và mỗi lỗi đều có `end`."""
        out = self.release(sim, datetime.max.replace(tzinfo=t.tzinfo))
        for key in list(self.episodes):
            out.extend(self._finish(sim, self.episodes.pop(key), t))
        return out

    def pump_forced(self, node: str) -> bool:
        ep = self.episodes.get(("pump_fault", node))
        return bool(ep and ep.pump_forced)

    # --- Lỗi kéo dài ------------------------------------------------------------------------

    def tick(self, sim: "Simulation", t: datetime, dt: float) -> List["Outgoing"]:
        """Gọi mỗi bước mô hình: kết thúc lỗi hết hạn, rồi (nếu bật ngẫu nhiên) bắt đầu lỗi mới."""
        out: List["Outgoing"] = []
        for key in [k for k, ep in self.episodes.items() if ep.end_at <= t]:
            out.extend(self._finish(sim, self.episodes.pop(key), t))
        if not self.config.random_enabled or dt <= 0:
            return out
        rates = (("stuck", self.config.stuck_per_day), ("dropout", self.config.dropout_per_day),
                 ("pump_fault", self.config.pump_fault_per_day), ("leak", self.config.leak_per_day))
        for node_key, node in sim.nodes.items():
            if node_key == CONTROL_NODE or node_key in sim.paused_zones:
                continue
            zone_node = node_key in sim.pumps
            for fault, per_day in rates:
                if per_day <= 0 or (fault != "dropout" and not zone_node):
                    continue
                if self.rng.random() >= per_day * dt / 86400:
                    continue
                gh, zone = node_key.split("/")
                sensor_type = self.rng.choice(STUCK_SENSORS) if fault == "stuck" else None
                if fault == "dropout":
                    duration = self.rng.uniform(*DROPOUT_DURATION_S)
                else:
                    duration = DEFAULT_DURATION_S[fault]
                started = self._start(sim, fault, "random", gh, zone, sensor_type, duration, t)
                out.extend(started[1])
        return out

    def _start(self, sim: "Simulation", fault: str, trigger: str, gh: str, zone: str, sensor_type: Optional[str],
               duration_s: float, t: datetime) -> Tuple[Optional[Episode], List["Outgoing"]]:
        scope_key = sim.catalog.greenhouse_scope_key
        node_key = f"{gh}/{zone}"
        zone_id = None if zone == scope_key else zone
        if fault == "stuck":
            device = sim.device_for(gh, zone_id, sensor_type)
            target, devices = device.device_id, [device.device_id]
        else:
            target = node_key
            devices = [d.device_id for d in sim.devices if d.node == node_key]
        if (fault, target) in self.episodes:
            return None, []  # đã có cùng lỗi đang chạy trên đối tượng này
        ep = Episode(self._fault_id(sim), fault, trigger, target, gh, zone_id, sensor_type, devices, t,
                     t + timedelta(seconds=duration_s), details={"duration_s": round(duration_s, 1)})
        out: List["Outgoing"] = []
        expected: List[str] = []
        if fault == "stuck":
            period = sim.catalog.sensors[sensor_type].period_s
            enough = duration_s > STUCK_RULE_WINDOW_S + period and duration_s / period >= STUCK_RULE_MIN_SAMPLES
            expected = ["stuck_sensor"] if enough else []
        elif fault == "dropout":
            end_at = t + timedelta(seconds=duration_s)
            silent = sorted(d.device_id for d in sim.devices if d.node == node_key
                            and silence_gap_s(d.next_due, d.publish_period_s, t, end_at) > d.sensor.stale_after_s)
            ep.details["silent_expected"] = silent
            expected = ["device_silent"] if silent else []
        elif fault in ("pump_fault", "leak"):
            zone_state = sim.model.zone(gh, zone)
            pump = sim.pumps[node_key]
            ep.details["pump_on_at_start"] = zone_state.pump_on
            ep.details["remote_pump"] = pump.remote
            if fault == "pump_fault":
                zone_state.flow_blocked = True
                # Zone tự điều khiển: chính vi điều khiển này bật bơm để tưới (chạy khô). Zone do core điều khiển
                # thì không tự bật (ADR-0003): lỗi chỉ lộ ra khi core bật bơm. Bộ tự tưới đang nghỉ vì lệnh tay
                # (`hold_until`) cũng không tự bật.
                held = pump.hold_until is not None and t < pump.hold_until
                if not pump.remote and not held and not zone_state.pump_on:
                    zone_state.pump_on = True
                    ep.pump_forced = True
                    out.append(sim._pump_state(pump, "on", retain=True, command_id=None))
                ep.details["pump_forced"] = ep.pump_forced
                expected = ["pump_no_flow"]
            else:
                zone_state.leak_lpm = LEAK_LPM
                ep.details["leak_lpm"] = LEAK_LPM
                expected = ["leak"]
        ep.details["expected_at_start"] = expected
        self.episodes[(fault, target)] = ep
        out.insert(0, self._record(sim, fault, "start", trigger, fault_id=ep.fault_id, greenhouse_id=gh,
                                   zone_id=zone_id, sensor_type=sensor_type, device_ids=devices, message_ids=[],
                                   start=t, end=None, expected=expected, details=dict(ep.details)))
        logger.info("fault %s %s bắt đầu trên %s (%s, %.0f s)", fault, ep.fault_id, target, trigger, duration_s)
        return ep, out

    def _finish(self, sim: "Simulation", ep: Episode, t: datetime) -> List["Outgoing"]:
        out: List["Outgoing"] = []
        node_key = f"{ep.greenhouse_id}/{ep.zone_id or sim.catalog.greenhouse_scope_key}"
        if ep.fault in ("pump_fault", "leak"):
            zone_state = sim.model.zone(ep.greenhouse_id, ep.zone_id)
            if ep.fault == "pump_fault":
                zone_state.flow_blocked = False
                if ep.pump_forced and zone_state.pump_on:
                    zone_state.pump_on = False
                    out.append(sim._pump_state(sim.pumps[node_key], "off", retain=True, command_id=None))
            else:
                zone_state.leak_lpm = 0.0
        details = dict(ep.details)
        if ep.fault == "stuck":
            details.update(value=ep.value, samples=ep.affected)
        elif ep.fault == "dropout":
            details["suppressed"] = ep.affected
        expected = details.pop("expected_at_start", [])
        if ep.fault == "stuck" and (ep.affected < STUCK_RULE_MIN_SAMPLES
                                    or (t - ep.start).total_seconds() <= STUCK_RULE_WINDOW_S):
            expected = []  # kết thúc sớm (lệnh ngắn, simulator dừng): luật chưa thể thấy đủ cửa sổ
        out.insert(0, self._record(sim, ep.fault, "end", ep.trigger, fault_id=ep.fault_id,
                                   greenhouse_id=ep.greenhouse_id, zone_id=ep.zone_id, sensor_type=ep.sensor_type,
                                   device_ids=ep.device_ids, message_ids=ep.message_ids, start=ep.start, end=t,
                                   expected=expected, details=details))
        logger.info("fault %s %s kết thúc trên %s", ep.fault, ep.fault_id, ep.target)
        return out

    # --- Lỗi theo bản ghi -------------------------------------------------------------------

    def on_sensor_event(self, sim: "Simulation", device: "Device", payload: dict, t: datetime) -> List["Outgoing"]:
        """Áp lỗi lên một bản tin cảm biến vừa đo. Trả các bản tin gửi ngay (có thể rỗng)."""
        from .simulation import DECIMALS, Outgoing, _dumps

        dropout = self.episodes.get(("dropout", device.node))
        if dropout is not None:
            dropout.affected += 1
            return []
        stuck = self.episodes.get(("stuck", device.device_id))
        if stuck is not None:
            if stuck.value is None:
                stuck.value = payload["value"]
            payload["value"] = stuck.value
            stuck.affected += 1
            if len(stuck.message_ids) < MAX_MESSAGE_IDS:
                stuck.message_ids.append(payload["message_id"])
            return [Outgoing(device.node, device.topic, _dumps(payload))]

        spec = self._point_fault(device)
        if spec is None:
            return [Outgoing(device.node, device.topic, _dumps(payload))]
        fault, trigger = spec["fault"], spec["trigger"]
        sensor = device.sensor
        common = dict(fault_id=self._fault_id(sim), greenhouse_id=device.greenhouse_id, zone_id=device.zone_id,
                      sensor_type=sensor.sensor_type, device_ids=[device.device_id],
                      message_ids=[payload["message_id"]], start=t, end=t)

        if fault == "spike":
            true_value = payload["value"]
            delta = SPIKE_SIGMAS * SPIKE_SIGMA.get(sensor.sensor_type, 1.0)
            extreme = spec.get("extreme")
            if extreme is None:
                extreme = self.rng.random() < EXTREME_SPIKE_SHARE
            sign = spec.get("sign") or self.rng.choice((-1, 1))
            if extreme:
                value = sensor.valid_max + delta if sign > 0 else sensor.valid_min - delta
            else:
                if true_value + delta > sensor.valid_max:
                    sign = -1
                elif true_value - delta < sensor.valid_min:
                    sign = 1
                value = true_value + sign * delta
            payload["value"] = round(value, DECIMALS.get(sensor.sensor_type, 2))
            expected = ["out_of_range", "invalid:out_of_range"] if extreme else ["zscore"]
            return [Outgoing(device.node, device.topic, _dumps(payload)),
                    self._record(sim, fault, "instant", trigger, **common, expected=expected,
                                 details={"true_value": true_value, "sent_value": payload["value"],
                                          "delta": delta, "extreme": extreme})]

        out_now = Outgoing(device.node, device.topic, _dumps(payload))
        if fault == "duplicate":
            delay = spec.get("delay_s")
            delay = self.rng.uniform(*DUPLICATE_DELAY_S) if delay is None else delay
            self.schedule(t + timedelta(seconds=delay), out_now,
                          dict(fault=fault, phase="instant", trigger=trigger, **common, expected=["dedup"],
                               details={"delay_s": round(delay, 3)}))
            return [out_now]
        if fault == "late":
            delay = spec.get("delay_s")
            delay = self.rng.uniform(*LATE_DELAY_S) if delay is None else delay
            expected = ["late_beyond_watermark" if delay > WATERMARK_S else "late_within_watermark"]
            self.schedule(t + timedelta(seconds=delay), out_now,
                          dict(fault=fault, phase="instant", trigger=trigger, **common, expected=expected,
                               details={"delay_s": round(delay, 3), "event_time": payload["event_time"],
                                        "release_at": _iso(t + timedelta(seconds=delay))}))
            return []
        # malformed
        variant = spec.get("variant") or self.rng.choice(sorted(MALFORMED_EXPECTED))
        if variant == "truncated":
            raw = _dumps(payload)
            raw = raw[: len(raw) // 2]
        elif variant == "missing_field":
            payload.pop("value", None)
            raw = _dumps(payload)
        else:
            payload["unit"] = WRONG_UNIT.get(sensor.sensor_type, sensor.unit + "_x")
            raw = _dumps(payload)
        return [Outgoing(device.node, device.topic, raw),
                self._record(sim, fault, "instant", trigger, **common,
                             expected=[f"invalid:{MALFORMED_EXPECTED[variant]}"], details={"variant": variant})]

    def _point_fault(self, device: "Device") -> Optional[dict]:
        queue = self.armed.get(device.device_id)
        if queue:
            spec = queue.pop(0)
            if not queue:
                del self.armed[device.device_id]
            return dict(spec, trigger="command")
        if not self.config.random_enabled:
            return None
        u = self.rng.random()
        for fault, rate in (("spike", self.config.spike_rate), ("duplicate", self.config.duplicate_rate),
                            ("late", self.config.late_rate), ("malformed", self.config.malformed_rate)):
            if u < rate:
                return {"fault": fault, "trigger": "random"}
            u -= rate
        return None

    # --- Lệnh -------------------------------------------------------------------------------

    def handle_command(self, sim: "Simulation", raw: bytes, now: datetime) -> List["Outgoing"]:
        """`sim/fault/inject`. Lệnh sai chỉ ghi log (không có kênh phản hồi); lệnh đúng sinh ground truth."""
        if not self.config.commands_enabled:
            logger.warning("Bỏ lệnh chèn lỗi: SIM_FAULT_COMMANDS tắt")
            return []
        try:
            command = json.loads(raw)
            spec, target = _validate_command(command, sim)
        except (ValueError, UnicodeDecodeError) as exc:
            logger.warning("Bỏ lệnh chèn lỗi không hợp lệ: %s (%r)", exc, raw[:200])
            return []
        fault = spec["fault"]
        if fault in POINT_FAULTS:
            self.armed.setdefault(target, []).append(spec)
            logger.info("fault %s gắn vào bản tin kế tiếp của %s (lệnh)", fault, target)
            return []
        duration = spec.get("duration_s")
        if duration is None:
            duration = self.rng.uniform(*DROPOUT_DURATION_S) if fault == "dropout" else DEFAULT_DURATION_S[fault]
        try:
            ep, out = self._start(sim, fault, "command", spec["greenhouse_id"], spec["zone"], spec.get("sensor_type"),
                                  duration, now)
        except Exception:  # noqa: BLE001 - lệnh điều khiển hỏng không được làm dừng thiết bị ảo
            logger.exception("Lỗi khi áp lệnh chèn lỗi %r", raw[:200])
            return []
        if ep is None:
            logger.warning("Bỏ lệnh %s: lỗi cùng loại đang chạy trên %s", fault, target)
        return out


def _validate_command(command, sim: "Simulation") -> Tuple[dict, str]:
    """→ (spec, target): target là device_id (lỗi theo bản ghi, stuck) hoặc node "gh/zone". spec có `greenhouse_id` và
    `zone` (zone thật hoặc greenhouse_scope_key) để bắt đầu lỗi kéo dài."""
    if not isinstance(command, dict):
        raise ValueError("lệnh phải là object JSON")
    fault = command.get("fault")
    if fault not in FAULTS:
        raise ValueError(f"fault phải là một trong {', '.join(FAULTS)}")
    gh = command.get("greenhouse_id")
    if gh not in sim.model.greenhouses:
        raise ValueError(f"greenhouse_id không có: {gh!r}")
    scope_key = sim.catalog.greenhouse_scope_key
    zone = command.get("zone_id")
    sensor_type = command.get("sensor_type")
    spec = {"fault": fault, "greenhouse_id": gh}
    duration = command.get("duration_s")
    if duration is not None:
        if not isinstance(duration, (int, float)) or isinstance(duration, bool) or not 1 <= duration <= MAX_DURATION_S:
            raise ValueError(f"duration_s phải trong [1, {MAX_DURATION_S}]")
        spec["duration_s"] = float(duration)
    for name in ("delay_s",):
        if command.get(name) is not None:
            value = command[name]
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= MAX_DURATION_S:
                raise ValueError(f"{name} phải trong [0, {MAX_DURATION_S}]")
            spec[name] = float(value)
    if command.get("variant") is not None:
        if command["variant"] not in MALFORMED_EXPECTED:
            raise ValueError(f"variant phải là một trong {', '.join(sorted(MALFORMED_EXPECTED))}")
        spec["variant"] = command["variant"]
    if command.get("extreme") is not None:
        spec["extreme"] = bool(command["extreme"])

    if fault in POINT_FAULTS or fault == "stuck":
        definition = sim.catalog.sensors.get(sensor_type)
        if definition is None:
            raise ValueError(f"sensor_type không có trong catalog: {sensor_type!r}")
        zone_id = None if definition.scope == "greenhouse" else zone
        if zone_id is not None and zone_id not in sim.model.greenhouses[gh].zones:
            raise ValueError(f"zone_id không có: {zone!r}")
        spec["sensor_type"] = sensor_type
        spec["zone"] = zone_id if zone_id is not None else scope_key
        return spec, sim.device_for(gh, zone_id, sensor_type).device_id
    node_zone = zone if zone is not None else (scope_key if fault == "dropout" else None)
    if node_zone == scope_key and fault != "dropout":
        raise ValueError(f"{fault} cần zone_id có bơm")
    if node_zone != scope_key and node_zone not in sim.model.greenhouses[gh].zones:
        raise ValueError(f"zone_id không có: {zone!r}")
    spec["zone"] = node_zone
    return spec, f"{gh}/{node_zone}"
