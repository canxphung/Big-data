"""Thiết bị ảo: đọc mô hình, cộng nhiễu đo, đóng gói sensor_event.v1 và điều khiển bơm.

Không có I/O ở đây; ``advance``/``handle_command`` trả danh sách ``Outgoing`` để
lớp MQTT (hoặc stdout, hoặc test) gửi đi. Toàn bộ chạy trên một luồng.
"""
import json
import logging
import math
import random
import re
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .catalog import Catalog, SensorDef
from .faults import COMMAND_TOPIC, CONTROL_NODE, CONTROL_STATUS_TOPIC, FaultConfig, FaultInjector
from .model import GreenhouseModel

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
SOURCE = "simulator"
FIRMWARE = "1.2.0"

# Nhiễu đo (độ lệch chuẩn) và số chữ số thập phân của từng loại cảm biến.
NOISE_SIGMA = {
    "temperature": 0.1, "humidity": 0.5, "light": 0.02, "soil_moisture": 0.3, "co2": 8.0,
    "soil_temperature": 0.1, "soil_ph": 0.02, "soil_ec": 0.02, "water_level": 0.3, "water_flow": 0.15,
}
RELATIVE_NOISE = {"light"}  # nhiễu tỷ lệ với giá trị
DECIMALS = {
    "temperature": 2, "humidity": 1, "light": 0, "soil_moisture": 1, "co2": 0,
    "soil_temperature": 2, "soil_ph": 2, "soil_ec": 3, "water_level": 1, "water_flow": 2,
}

# Bộ điều khiển cục bộ của zone không do core quản lý (có trễ để không bật/tắt liên tục).
LOCAL_PUMP_ON_BELOW = 30.0
LOCAL_PUMP_OFF_ABOVE = 60.0
# Zone tự tưới vẫn nhận lệnh tay. Lệnh tắt của người dùng tạm dừng bộ tự tưới chừng này giây, để bơm không bật lại
# ngay khi đất còn khô; bằng thời gian core giữ quyền sau lệnh tắt tay (PUMP_MANUAL_HOLD_S, ADR-0003).
DEFAULT_MANUAL_OFF_HOLD_S = 900.0
MAX_DURATION_S = 3600
SEEN_COMMANDS_LIMIT = 1000
DEFAULT_MAX_CATCH_UP_S = 60.0
MAX_TOPOLOGY_GREENHOUSES = 50
MAX_TOPOLOGY_ZONES_PER_GH = 50

GREENHOUSE_ID_RE = re.compile(r"^gh[0-9]{2}$")
ZONE_ID_RE = re.compile(r"^z[0-9]+$")

COMMAND_REQUIRED = ("command_id", "greenhouse_id", "zone_id", "action",
                    "issued_at", "expires_at", "actor", "correlation_id")


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def parse_primary_zones(value: str) -> Tuple[str, ...]:
    """"gh01/z1,gh02/z3" → ("gh01/z1", "gh02/z3")."""
    return tuple(part.strip() for part in (value or "").split(",") if part.strip())


@dataclass(frozen=True)
class Outgoing:
    node: str
    topic: str
    payload: bytes
    qos: int = 1
    retain: bool = False

    def json(self) -> dict:
        return json.loads(self.payload)


@dataclass(frozen=True)
class Node:
    """Một kết nối MQTT: vi điều khiển của một zone, hoặc của bồn nước nhà kính."""
    key: str                      # "gh01/z1" | "gh01/_greenhouse"
    status_topic: str
    command_topic: Optional[str]  # zone nhận lệnh bơm; None với bồn nước, node điều khiển, và zone khi tắt lệnh


@dataclass
class Device:
    device_id: str
    greenhouse_id: str
    zone_id: Optional[str]
    node: str
    topic: str
    sensor: SensorDef
    next_due: datetime
    publish_period_s: float
    battery: float
    battery_drain_per_hour: float
    rssi_base: int
    seq: int = 0


@dataclass
class Pump:
    node: str
    greenhouse_id: str
    zone_id: str
    remote: bool  # zone trong SIM_PRIMARY_ZONES: chỉ chạy theo lệnh, không có bộ tự tưới cục bộ
    state_topic: str
    result_topic: str
    accepts_commands: bool = True  # False: lệnh bị từ chối `local_controller` (backfill không có lệnh)
    off_at: Optional[datetime] = None
    # Zone tự tưới: bộ tự tưới nghỉ tới mốc này vì đang có lệnh (hết thời gian tưới, hoặc hết giữ sau lệnh tắt tay).
    hold_until: Optional[datetime] = None
    command_id: Optional[str] = None
    seq: int = 0  # dùng chung cho pump_state và pump_command_result trong một boot
    # command_id → payload kết quả đã gửi, để gửi lại đúng bản cũ khi nhận trùng lệnh. Lưu bền qua
    # restart bằng command_snapshot()/restore_commands() + state_store.CommandStateStore.
    seen_commands: "OrderedDict[str, bytes]" = field(default_factory=OrderedDict)


class Simulation:
    def __init__(self, catalog: Catalog, greenhouses: int, zones_per_greenhouse: int, seed: int,
                 start: datetime, tz_offset_hours: float = 7.0, primary_zones: Iterable[str] = ("gh01/z1",),
                 auto_refill: bool = True, boot_id: Optional[str] = None,
                 max_catch_up_s: Optional[float] = DEFAULT_MAX_CATCH_UP_S,
                 faults: Optional[FaultConfig] = None, dataset_id: Optional[str] = None,
                 publish_scale: float = 1.0, local_zone_commands: bool = True,
                 manual_off_hold_s: float = DEFAULT_MANUAL_OFF_HOLD_S,
                 topology_sync_enabled: bool = False):
        if start.tzinfo is None:
            raise ValueError("start phải có timezone")
        if not math.isfinite(publish_scale) or publish_scale <= 0:
            raise ValueError("publish_scale phải là số hữu hạn > 0")
        self.catalog = catalog
        self.now = start
        self.max_catch_up_s = max_catch_up_s  # None: phát mọi mẫu (dùng cho test/backfill)
        self.dataset_id = dataset_id  # backfill: mỗi lượt một dataset_id; realtime: không gửi trường này
        self.publish_scale = float(publish_scale)
        self.rng = random.Random(seed)
        # boot_id đổi mỗi lần khởi động → (device_id, boot_id, seq) và message_id không trùng giữa các lần chạy.
        self.boot_id = boot_id or str(uuid.uuid4())
        self._id_rng = random.Random(f"{seed}:{self.boot_id}")
        self.model = GreenhouseModel.create(greenhouses, zones_per_greenhouse, self.rng, start,
                                            tz_offset_hours, auto_refill)
        self.max_step_s = float(min(s.period_s for s in catalog.sensors.values())) / self.publish_scale
        self.primary_zones = set(primary_zones)
        self.local_zone_commands = bool(local_zone_commands)
        self.topology_sync_enabled = bool(topology_sync_enabled)
        self.paused_zones: Set[str] = set()
        if not math.isfinite(manual_off_hold_s) or manual_off_hold_s < 0:
            raise ValueError("manual_off_hold_s phải là số hữu hạn ≥ 0")
        self.manual_off_hold = timedelta(seconds=manual_off_hold_s)
        self.stats = {"sensor_events": 0, "pump_states": 0, "command_results": 0, "commands": 0,
                      "commands_rejected": 0}
        # True khi trạng thái lệnh (đã xử lý, timer) đổi so với lần lưu gần nhất; xem take_command_state_dirty.
        self.command_state_dirty = False

        self.nodes: Dict[str, Node] = {}
        self.devices: List[Device] = []
        self.pumps: Dict[str, Pump] = {}
        self._devices_by_key: Dict[Tuple[str, Optional[str], str], Device] = {}
        for gh_id, gh in list(self.model.greenhouses.items()):
            self._register_greenhouse_node(gh_id)
            for zone_id in list(gh.zones):
                self._register_zone_node(gh_id, zone_id)

        missing = self.primary_zones - set(self.pumps)
        if missing:
            logger.warning("SIM_PRIMARY_ZONES không có trong topology: %s", ", ".join(sorted(missing)))

        # Chèn lỗi (faults.py, ADR-0008). Node điều khiển có mặt khi bật lỗi hoặc bật đồng bộ topology: một kết nối
        # MQTT gửi ground truth, nhận lệnh chèn lỗi và/hoặc nhận cấu hình retained `sim/topology/config`.
        self.fault_config = faults or FaultConfig(commands_enabled=False)
        if not self.fault_config.run_id:
            self.fault_config = replace(self.fault_config, run_id=self.boot_id)
        self.faults = FaultInjector(self.fault_config, seed)
        if self.fault_config.active or self.topology_sync_enabled:
            self.nodes[CONTROL_NODE] = Node(CONTROL_NODE, CONTROL_STATUS_TOPIC,
                                            COMMAND_TOPIC if self.fault_config.commands_enabled else None)
        self.stats["faults"] = self.faults.counts

    def _register_greenhouse_node(self, gh_id: str) -> List[Node]:
        gh_key = self.catalog.greenhouse_scope_key
        node_key = f"{gh_id}/{gh_key}"
        if node_key in self.nodes:
            return []
        node = Node(node_key, f"greenhouse/{gh_id}/{gh_key}/status", None)
        self.nodes[node_key] = node
        for sensor in self.catalog.greenhouse_sensors():
            self._add_device(f"{gh_id}-{sensor.sensor_type}", gh_id, None, node_key,
                             f"greenhouse/{gh_id}/{gh_key}/sensor/{sensor.sensor_type}", sensor)
        return [node]

    def _register_zone_node(self, gh_id: str, zone_id: str) -> List[Node]:
        node_key = f"{gh_id}/{zone_id}"
        if node_key in self.nodes:
            return []
        # Zone chính chỉ chạy theo lệnh của core. Zone khác tự tưới theo độ ẩm và vẫn nhận lệnh tay: có lệnh thì
        # làm theo, hết lệnh thì tự tưới tiếp (local_zone_commands=False: không nhận lệnh, như backfill).
        remote = node_key in self.primary_zones
        accepts = remote or self.local_zone_commands
        base = f"greenhouse/{gh_id}/{zone_id}"
        node = Node(node_key, f"{base}/status", f"{base}/cmd/pump" if accepts else None)
        self.nodes[node_key] = node
        self.pumps[node_key] = Pump(node_key, gh_id, zone_id, remote, f"{base}/actuator/pump/state",
                                    f"{base}/actuator/pump/result", accepts_commands=accepts)
        for sensor in self.catalog.zone_sensors():
            self._add_device(f"{gh_id}-{zone_id}-{sensor.sensor_type}", gh_id, zone_id, node_key,
                             f"{base}/sensor/{sensor.sensor_type}", sensor)
        return [node]

    def device_for(self, greenhouse_id: str, zone_id: Optional[str], sensor_type: str) -> "Device":
        return self._devices_by_key[(greenhouse_id, zone_id, sensor_type)]

    def _add_device(self, device_id, gh_id, zone_id, node, topic, sensor: SensorDef) -> None:
        # Lệch pha ngẫu nhiên trong một chu kỳ để 111 luồng không gửi dồn cùng một giây.
        publish_period_s = sensor.period_s / self.publish_scale
        phase = self.rng.uniform(0, publish_period_s)
        device = Device(
            device_id=device_id, greenhouse_id=gh_id, zone_id=zone_id, node=node, topic=topic, sensor=sensor,
            next_due=self.now + timedelta(seconds=phase), publish_period_s=publish_period_s,
            battery=self.rng.uniform(70, 100),
            battery_drain_per_hour=self.rng.uniform(0.02, 0.08),
            rssi_base=self.rng.randint(-80, -55),
        )
        self.devices.append(device)
        self._devices_by_key[(gh_id, zone_id, sensor.sensor_type)] = device

    # --- Vòng đời -------------------------------------------------------------------------

    def initial_messages(self) -> List[Outgoing]:
        """Trạng thái bơm (retained) lúc khởi động: tắt, trừ bơm được restore_commands bật lại."""
        return [self._pump_state(pump, "on" if self._pump_on(pump) else "off", retain=True)
                for pump in self.pumps.values()]

    # --- Lưu bền trạng thái lệnh (chống trùng qua restart) ---------------------------------

    def command_snapshot(self) -> dict:
        """Trạng thái lệnh của các bơm nhận lệnh, dạng JSON được (xem state_store)."""
        pumps = {}
        for key, pump in self.pumps.items():
            if not pump.accepts_commands:
                continue
            pumps[key] = {
                "seen": [[command_id, payload.decode("utf-8")] for command_id, payload in pump.seen_commands.items()],
                "command_id": pump.command_id,
                "off_at": iso_utc(pump.off_at) if pump.off_at else None,
                "hold_until": iso_utc(pump.hold_until) if pump.hold_until else None,
            }
        return {"version": 1, "saved_at": iso_utc(self.now), "boot_id": self.boot_id, "pumps": pumps}

    def restore_commands(self, snapshot: Optional[dict]) -> int:
        """Nạp trạng thái đã lưu; gọi trước initial_messages. Trả số bơm được nạp.

        Chính sách timer: bơm đang chạy theo lệnh lúc tắt máy được bật lại tới đúng `off_at` cũ (không
        kéo dài thời gian tưới); đã quá `off_at` thì để tắt. Zone tự tưới giữ nốt `hold_until` còn lại. Lệnh
        gửi lại sau restart nhận lại nguyên văn kết quả cũ và không khởi động lại timer.
        """
        restored = 0
        for key, data in ((snapshot or {}).get("pumps") or {}).items():
            pump = self.pumps.get(key)
            if pump is None or not pump.accepts_commands or not isinstance(data, dict):
                continue  # đổi topology hoặc zone không còn nhận lệnh
            seen = [(item[0], item[1].encode("utf-8")) for item in data.get("seen") or []
                    if isinstance(item, list) and len(item) == 2]
            pump.seen_commands = OrderedDict(seen[-SEEN_COMMANDS_LIMIT:])
            pump.command_id = data.get("command_id")
            off_at = parse_iso(data.get("off_at"))
            if off_at is not None and off_at > self.now:
                self._set_pump(pump, True)
                pump.off_at = off_at
                logger.info("%s: bơm bật lại theo lệnh %s tới %s", key, pump.command_id, iso_utc(off_at))
            hold_until = parse_iso(data.get("hold_until"))
            if not pump.remote and hold_until is not None and hold_until > self.now:
                pump.hold_until = hold_until
            restored += 1
        return restored

    def take_command_state_dirty(self) -> bool:
        dirty, self.command_state_dirty = self.command_state_dirty, False
        return dirty

    def apply_topology_config(self, raw: bytes) -> Tuple[List[Node], List[Outgoing]]:
        """Áp snapshot retained `sim/topology/config`: thêm nhà kính/zone mới và cập nhật tập zone tạm ngừng.

        Trả `(new_nodes, outgoing_messages)`. Snapshot sai định dạng hoặc vượt trần an toàn bị bỏ qua (chỉ log),
        không làm dừng simulator.
        """
        if not raw:
            return [], []
        try:
            doc = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            logger.warning("Bỏ cấu hình topology không đọc được: %s", exc)
            return [], []
        if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("greenhouses"), list):
            logger.warning("Bỏ cấu hình topology sai schema: %r", str(doc)[:200])
            return [], []

        parsed: List[Tuple[str, List[Tuple[str, bool]]]] = []
        for entry in doc["greenhouses"]:
            if not isinstance(entry, dict):
                logger.warning("Bỏ cấu hình topology: greenhouse entry không hợp lệ")
                return [], []
            gh_id = entry.get("greenhouse_id")
            if not isinstance(gh_id, str) or not GREENHOUSE_ID_RE.match(gh_id) or int(gh_id[2:]) < 1:
                logger.warning("Bỏ cấu hình topology: greenhouse_id không hợp lệ: %r", gh_id)
                return [], []
            raw_zones = entry.get("zones", [])
            if not isinstance(raw_zones, list):
                logger.warning("Bỏ cấu hình topology: zones không phải list cho %s", gh_id)
                return [], []
            zones: List[Tuple[str, bool]] = []
            for z_entry in raw_zones:
                if not isinstance(z_entry, dict):
                    logger.warning("Bỏ cấu hình topology: zone entry không hợp lệ cho %s", gh_id)
                    return [], []
                zid = z_entry.get("zone_id")
                if not isinstance(zid, str) or not ZONE_ID_RE.match(zid) or int(zid[1:]) < 1:
                    logger.warning("Bỏ cấu hình topology: zone_id không hợp lệ: %r", zid)
                    return [], []
                paused = z_entry.get("paused", False)
                if not isinstance(paused, bool):
                    logger.warning("Bỏ cấu hình topology: paused không phải bool cho %s/%s", gh_id, zid)
                    return [], []
                zones.append((zid, paused))
            parsed.append((gh_id, zones))

        new_nodes: List[Node] = []
        out: List[Outgoing] = []
        desired_paused: Set[str] = set()
        for gh_id, zones in parsed:
            if gh_id not in self.model.greenhouses:
                if len(self.model.greenhouses) >= MAX_TOPOLOGY_GREENHOUSES:
                    logger.warning("Bỏ qua nhà kính %s: đạt giới hạn %d", gh_id, MAX_TOPOLOGY_GREENHOUSES)
                    continue
                self.model.add_greenhouse(gh_id, self.rng)
                new_nodes.extend(self._register_greenhouse_node(gh_id))
                logger.info("Simulator thêm nhà kính động: %s", gh_id)
            gh_state = self.model.greenhouses[gh_id]
            for zid, paused in zones:
                node_key = f"{gh_id}/{zid}"
                if zid not in gh_state.zones:
                    if len(gh_state.zones) >= MAX_TOPOLOGY_ZONES_PER_GH:
                        logger.warning("Bỏ qua zone %s: đạt giới hạn %d", node_key, MAX_TOPOLOGY_ZONES_PER_GH)
                        continue
                    self.model.add_zone(gh_id, zid, self.rng, self.now)
                    created = self._register_zone_node(gh_id, zid)
                    new_nodes.extend(created)
                    pump = self.pumps[node_key]
                    out.append(self._pump_state(pump, "off", retain=True))
                    logger.info("Simulator thêm khu vực động: %s", node_key)
                if paused:
                    desired_paused.add(node_key)

        newly_paused = desired_paused - self.paused_zones
        newly_resumed = self.paused_zones - desired_paused
        self.paused_zones = desired_paused

        for node_key in sorted(newly_paused):
            pump = self.pumps.get(node_key)
            if pump is not None and (self._pump_on(pump) or pump.off_at is not None):
                self._set_pump(pump, False)
                pump.off_at = None
                self.command_state_dirty = True
                out.append(self._pump_state(pump, "off", retain=True))
            logger.info("Simulator tạm ngừng khu vực: %s", node_key)

        for node_key in sorted(newly_resumed):
            for device in self.devices:
                if device.node == node_key:
                    phase = self.rng.uniform(0, device.publish_period_s)
                    device.next_due = self.now + timedelta(seconds=phase)
            logger.info("Simulator kích hoạt lại khu vực: %s", node_key)

        return new_nodes, out

    def advance(self, now: datetime) -> List[Outgoing]:
        """Chạy mô hình tới ``now`` theo bước ≤ chu kỳ nhỏ nhất, trả các bản tin tới hạn.

        Khi bị trễ lâu (máy ngủ, tiến trình bị dừng), chỉ phát bù ``max_catch_up_s`` giây cuối:
        thiết bị thật không đo được lúc đang tắt, nên không xả dồn hàng giờ dữ liệu quá khứ.
        """
        out: List[Outgoing] = []
        emit_from = None
        if self.max_catch_up_s is not None:
            emit_from = now - timedelta(seconds=self.max_catch_up_s)
        while self.now < now:
            t = min(now, self.now + timedelta(seconds=self.max_step_s))
            dt = (t - self.now).total_seconds()
            self.model.step(t, dt)
            self.now = t
            out.extend(self.faults.tick(self, t, dt))
            out.extend(self._control_pumps(t))
            for device in self.devices:
                if device.node in self.paused_zones:
                    continue
                if device.next_due > t:
                    continue
                if emit_from is not None and t < emit_from:
                    while device.next_due <= t:
                        device.next_due += timedelta(seconds=device.publish_period_s)
                    continue
                out.extend(self._sensor_event(device, t))
            out.extend(self.faults.release(self, t))
        return out

    # --- Cảm biến -------------------------------------------------------------------------

    def _measure(self, sensor: SensorDef, true_value: float) -> float:
        sigma = NOISE_SIGMA.get(sensor.sensor_type, 0.0)
        if sensor.sensor_type in RELATIVE_NOISE:
            sigma *= true_value
        if sensor.sensor_type == "water_flow" and true_value == 0:
            sigma = 0.0  # cảm biến lưu lượng đọc đúng 0 khi không có dòng chảy
        value = true_value + self.rng.gauss(0, sigma) if sigma else true_value
        value = min(sensor.valid_max, max(sensor.valid_min, value))
        return round(value, DECIMALS.get(sensor.sensor_type, 2))

    def _sensor_event(self, device: Device, t: datetime) -> List[Outgoing]:
        """Đo một mẫu rồi để bộ chèn lỗi quyết định gửi gì: thường là đúng một bản tin; mất kết nối thì không gửi; bản
        trễ được giữ lại; bản trùng gửi thêm lần nữa sau; kèm ground truth nếu có lỗi."""
        payload = self._sensor_payload(device, t)
        return self.faults.on_sensor_event(self, device, payload, t)

    def _sensor_payload(self, device: Device, t: datetime) -> dict:
        if device.zone_id is None:
            true_value = self.model.greenhouses[device.greenhouse_id].value(device.sensor.sensor_type)
        else:
            true_value = self.model.zone(device.greenhouse_id, device.zone_id).value(device.sensor.sensor_type)
        drain = device.battery_drain_per_hour * device.publish_period_s / 3600
        device.battery = max(5.0, device.battery - drain)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "message_id": str(uuid.UUID(int=self._id_rng.getrandbits(128), version=4)),
            "device_id": device.device_id,
            "greenhouse_id": device.greenhouse_id,
            "zone_id": device.zone_id,
            "scope": device.sensor.scope,
            "sensor_type": device.sensor.sensor_type,
            "value": self._measure(device.sensor, true_value),
            "unit": device.sensor.unit,
            "event_time": iso_utc(t),
            "seq": device.seq,
            "boot_id": self.boot_id,
            "battery": int(device.battery),
            "rssi": device.rssi_base + int(round(self.rng.gauss(0, 2))),
            "fw": FIRMWARE,
            "source": SOURCE,
        }
        if self.dataset_id is not None:
            payload["dataset_id"] = self.dataset_id
        device.seq += 1
        device.next_due += timedelta(seconds=device.publish_period_s)
        if device.next_due <= t:  # bị trễ (máy ngủ, lag): bỏ mẫu đã lỡ, không xả dồn
            device.next_due = t + timedelta(seconds=device.publish_period_s)
        self.stats["sensor_events"] += 1
        return payload

    # --- Bơm --------------------------------------------------------------------------------

    def _set_pump(self, pump: Pump, on: bool) -> None:
        self.model.zone(pump.greenhouse_id, pump.zone_id).pump_on = on

    def _pump_on(self, pump: Pump) -> bool:
        return self.model.zone(pump.greenhouse_id, pump.zone_id).pump_on

    def _pump_state(self, pump: Pump, state: str, retain: bool, command_id: Optional[str] = None) -> Outgoing:
        payload = {
            "command_id": command_id if command_id is not None else pump.command_id,
            "state": state,
            "event_time": iso_utc(self.now),
            "boot_id": self.boot_id,
            "seq": pump.seq,
        }
        pump.seq += 1
        self.stats["pump_states"] += 1
        return Outgoing(pump.node, pump.state_topic, _dumps(payload), retain=retain)

    def _command_result(self, pump: Pump, command_id: str, result: str, reason: Optional[str] = None) -> Outgoing:
        """pump_command_result.v1: không retained, ghi nhớ để gửi lại nguyên văn khi nhận trùng lệnh."""
        payload = {
            "command_id": command_id,
            "result": result,
            "reason": reason,
            "event_time": iso_utc(self.now),
            "boot_id": self.boot_id,
            "seq": pump.seq,
        }
        pump.seq += 1
        self.stats["command_results"] += 1
        out = Outgoing(pump.node, pump.result_topic, _dumps(payload), retain=False)
        self.command_state_dirty = True
        seen = pump.seen_commands
        seen[command_id] = out.payload
        while len(seen) > SEEN_COMMANDS_LIMIT:
            seen.popitem(last=False)
        return out

    def _control_pumps(self, t: datetime) -> List[Outgoing]:
        out = []
        for pump in self.pumps.values():
            if pump.node in self.paused_zones:
                continue
            if self.faults.pump_forced(pump.node):
                continue  # pump_fault đang giữ bơm chạy (chạy khô), bộ điều khiển cục bộ tạm dừng
            on = self._pump_on(pump)
            if on and pump.off_at is not None and t >= pump.off_at:  # hết thời gian tưới của lệnh bật
                self._set_pump(pump, False)
                pump.off_at = None
                on = False
                self.command_state_dirty = True
                out.append(self._pump_state(pump, "off", retain=True))
            if pump.remote:
                continue
            if pump.hold_until is not None:
                if t < pump.hold_until:
                    continue  # lệnh đang giữ quyền: bộ tự tưới nghỉ
                pump.hold_until = None
            moisture = self.model.zone(pump.greenhouse_id, pump.zone_id).soil_moisture
            if not on and moisture < LOCAL_PUMP_ON_BELOW:
                self._set_pump(pump, True)
                pump.command_id = None
                out.append(self._pump_state(pump, "on", retain=True))
            elif on and moisture > LOCAL_PUMP_OFF_ABOVE:
                self._set_pump(pump, False)
                pump.command_id = None
                out.append(self._pump_state(pump, "off", retain=True))
        return out

    def handle_command(self, node: str, raw: bytes, now: datetime) -> List[Outgoing]:
        """Xử lý pump_command.v1. Mỗi command_id nhận đúng một pump_command_result (không retained);
        lệnh được áp dụng thì gửi thêm pump_state mới (retained, chỉ on/off).
        Mô hình được chạy tới ``now`` trước, nên kết quả gồm cả các bản tin tới hạn trong khoảng đó."""
        out = self.advance(now) if now > self.now else []
        if node == CONTROL_NODE:
            out.extend(self.faults.handle_command(self, raw, now))
            return out
        out.extend(self._apply_command(node, raw, now))
        return out

    def _apply_command(self, node: str, raw: bytes, now: datetime) -> List[Outgoing]:
        pump = self.pumps.get(node)
        if pump is None:
            logger.warning("Lệnh tới node không có bơm: %s", node)
            return []
        self.stats["commands"] += 1
        try:
            command = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            command = None
        command_id = command.get("command_id") if isinstance(command, dict) else None
        if not isinstance(command_id, str) or not command_id:
            self.stats["commands_rejected"] += 1
            logger.warning("Bỏ lệnh không đọc được trên %s (không có command_id để phản hồi)", node)
            return []

        previous = pump.seen_commands.get(command_id)
        if previous is not None:
            # Gửi lại cùng command_id: không chạy lại lệnh hay timer, chỉ gửi lại đúng kết quả cũ.
            return [Outgoing(pump.node, pump.result_topic, previous, retain=False)]

        problem = _command_problem(command, pump)
        if problem:
            code, detail = problem
            self.stats["commands_rejected"] += 1
            logger.warning("Từ chối lệnh %s trên %s: %s (%s)", command_id, node, code, detail)
            return [self._command_result(pump, command_id, "rejected", code)]
        if now > parse_iso(command["expires_at"]):
            self.stats["commands_rejected"] += 1
            return [self._command_result(pump, command_id, "expired")]

        applied = self._command_result(pump, command_id, "applied")
        pump.command_id = command_id
        if command["action"] == "on":
            self._set_pump(pump, True)
            pump.off_at = now + timedelta(seconds=command["duration_s"])
            if not pump.remote:
                pump.hold_until = pump.off_at
            return [applied, self._pump_state(pump, "on", retain=True)]
        self._set_pump(pump, False)
        pump.off_at = None
        if not pump.remote:
            # Như core (ADR-0003): tắt tay giữ quyền một lúc; tắt của lịch/tưới tự động trả quyền ngay.
            pump.hold_until = now + self.manual_off_hold if command["actor"] == "user" else None
        return [applied, self._pump_state(pump, "off", retain=True)]


def _command_problem(command: dict, pump: Pump) -> Optional[Tuple[str, str]]:
    """(mã lý do theo pump_command_result.v1, chi tiết cho log) hoặc None nếu lệnh hợp lệ."""
    missing = [name for name in COMMAND_REQUIRED if name not in command]
    if missing:
        return "missing_field", "thiếu " + ", ".join(missing)
    if not pump.accepts_commands:
        return "local_controller", "zone do bộ điều khiển cục bộ quản lý"
    if command["greenhouse_id"] != pump.greenhouse_id or command["zone_id"] != pump.zone_id:
        return "scope_mismatch", "greenhouse_id/zone_id không khớp topic"
    if command["action"] not in ("on", "off"):
        return "invalid_action", "action không hợp lệ"
    if parse_iso(command["issued_at"]) is None or parse_iso(command["expires_at"]) is None:
        return "invalid_timestamp", "issued_at/expires_at không phải ISO-8601 có timezone"
    if command["action"] == "on":
        duration = command.get("duration_s")
        if not isinstance(duration, int) or isinstance(duration, bool) or not 1 <= duration <= MAX_DURATION_S:
            return "invalid_duration", f"duration_s phải là số nguyên trong [1, {MAX_DURATION_S}]"
    return None


def _dumps(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
