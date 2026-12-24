"""Chạy simulator realtime.

    python -m greenhouse_sim                 # publish MQTT theo biến môi trường
    python -m greenhouse_sim --dry-run -d 20 # in ra stdout 20 giây, không cần broker
"""
import argparse
import logging
import os
import signal
import threading

from pathlib import Path

from .catalog import load_catalog
from .faults import FaultConfig
from .runner import StdoutPublisher, run_realtime, utc_now
from .simulation import DEFAULT_MANUAL_OFF_HOLD_S, Simulation, parse_primary_zones
from .state_store import CommandStateStore


PROFILES = {
    "dev": {"greenhouses": 1, "zones": 1, "publish_scale": 1.0},
    "demo": {"greenhouses": None, "zones": None, "publish_scale": 1.0},
    "medium": {"greenhouses": 10, "zones": 8, "publish_scale": 5.0},
    "load": {"greenhouses": 50, "zones": 10, "publish_scale": 10.0},
}


def profile_settings(name, catalog):
    if name not in PROFILES:
        raise ValueError(f"SIM_PROFILE phải là {', '.join(PROFILES)}")
    settings = dict(PROFILES[name])
    settings["greenhouses"] = settings["greenhouses"] or catalog.greenhouses
    settings["zones"] = settings["zones"] or catalog.zones_per_greenhouse
    return settings


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    return int(value) if value not in (None, "") else default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    return float(value) if value not in (None, "") else default


def main() -> None:
    parser = argparse.ArgumentParser(prog="greenhouse_sim", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="in bản tin ra stdout thay vì gửi MQTT")
    parser.add_argument("-d", "--duration", type=float, default=None, help="dừng sau N giây (mặc định chạy mãi)")
    parser.add_argument("--greenhouses", type=int, default=None, help="ghi đè SIM_GREENHOUSES")
    parser.add_argument("--zones", type=int, default=None, help="ghi đè SIM_ZONES_PER_GREENHOUSE")
    args = parser.parse_args()

    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("greenhouse_sim")

    catalog = load_catalog()
    profile = profile_settings(os.getenv("SIM_PROFILE") or "demo", catalog)
    greenhouses = args.greenhouses or _env_int("SIM_GREENHOUSES", profile["greenhouses"])
    zones = args.zones or _env_int("SIM_ZONES_PER_GREENHOUSE", profile["zones"])
    publish_scale = _env_float("SIM_TIME_SCALE", profile["publish_scale"])
    start = utc_now()
    # Mặc định theo topology.timezone của catalog; SIM_TZ_OFFSET_HOURS chỉ để ghi đè khi thử nghiệm.
    tz_override = os.getenv("SIM_TZ_OFFSET_HOURS", "").strip()
    tz_offset_hours = float(tz_override) if tz_override else catalog.utc_offset_hours(start)
    sim = Simulation(
        catalog,
        greenhouses=greenhouses,
        zones_per_greenhouse=zones,
        seed=_env_int("SIM_SEED", 42),
        start=start,
        tz_offset_hours=tz_offset_hours,
        primary_zones=parse_primary_zones(os.getenv("SIM_PRIMARY_ZONES", "gh01/z1")),
        auto_refill=_env_bool("SIM_TANK_AUTO_REFILL", True),
        faults=FaultConfig.from_env(os.environ, run_id=""),
        publish_scale=publish_scale,
        manual_off_hold_s=_env_float("SIM_MANUAL_OFF_HOLD_S", DEFAULT_MANUAL_OFF_HOLD_S),
        topology_sync_enabled=False if args.dry_run else _env_bool("SIM_TOPOLOGY_SYNC", True),
    )
    rate = sum(1 / d.publish_period_s for d in sim.devices)
    log.info("catalog %s, %d greenhouse × %d zone ×%.3g tần suất → %d luồng, ≈%.1f msg/s, boot_id=%s, primary=%s, UTC%+g (%s)",
             catalog.version, greenhouses, zones, publish_scale, len(sim.devices), rate, sim.boot_id,
             ",".join(sorted(sim.primary_zones)) or "-", tz_offset_hours,
             "SIM_TZ_OFFSET_HOURS" if tz_override else catalog.timezone)
    fc = sim.fault_config
    if fc.random_enabled:
        log.info("chèn lỗi ngẫu nhiên BẬT (run_id=%s): spike %.4f, duplicate %.4f, late %.4f, malformed %.4f mỗi bản; "
                 "stuck %.2f, dropout %.2f, pump_fault %.2f, leak %.2f lần/ngày/node", fc.run_id, fc.spike_rate,
                 fc.duplicate_rate, fc.late_rate, fc.malformed_rate, fc.stuck_per_day, fc.dropout_per_day,
                 fc.pump_fault_per_day, fc.leak_per_day)
    else:
        log.info("chèn lỗi ngẫu nhiên tắt (SIM_FAULTS)")
    log.info("lệnh chèn lỗi qua MQTT sim/fault/inject: %s", "bật" if fc.commands_enabled else "tắt")
    log.info("đồng bộ topology động qua MQTT sim/topology/config: %s", "bật" if sim.topology_sync_enabled else "tắt")

    store = None
    state_file = os.getenv("SIM_STATE_FILE", "").strip()
    if state_file:
        store = CommandStateStore(Path(state_file))
        restored = sim.restore_commands(store.load())
        store.save(sim.command_snapshot())  # kiểm tra ghi được ngay lúc khởi động, không đợi lệnh đầu tiên
        log.info("trạng thái lệnh bền ở %s (%d bơm được nạp)", state_file, restored)
    elif any(node.command_topic for node in sim.nodes.values()):
        log.warning("SIM_STATE_FILE trống: chống trùng lệnh chỉ trong bộ nhớ, mất khi restart")

    if args.dry_run:
        publisher = StdoutPublisher()
    else:
        from .mqtt_io import MqttPublisher  # import muộn: --dry-run không cần paho
        publisher = MqttPublisher(
            host=os.getenv("MQTT_HOST", "localhost"),
            port=_env_int("MQTT_PORT", 1883),
            username=os.getenv("MQTT_USERNAME") or None,
            password=os.getenv("MQTT_PASSWORD") or None,
            tls=_env_bool("MQTT_TLS", False),
            client_prefix=os.getenv("SIM_CLIENT_PREFIX", "sim"),
        )

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    run_realtime(sim, publisher, stop, duration_s=args.duration, store=store)


if __name__ == "__main__":
    main()
