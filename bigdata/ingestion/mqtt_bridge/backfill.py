"""Ghi một lượt backfill vào Kafka (A06-01, A02-06, ADR-0011).

    python -m mqtt_bridge.backfill --run-id bf-1d --start 2026-11-16 --days 1 [--greenhouses 1 --zones 2]

Sinh dữ liệu bằng `greenhouse_sim.backfill` (cùng mô hình và chèn lỗi với simulator realtime, theo giờ mô phỏng) rồi
ghi thẳng vào Kafka, bỏ qua MQTT, với cùng envelope `raw_envelope.v1` (`build_envelope`, `ingest_channel = backfill`):

- Bản tin cảm biến → `backfill.{run_id}.sensor.raw`, ground truth → `backfill.{run_id}.sim.ground_truth`. Trạng thái
  bơm không ghi (đếm trong manifest): lịch sử tưới suy được từ `water_flow`.
- Topic riêng của lượt, không đụng `iot.*`: Q1–Q6 không đọc, nên không ghi Redis latest, không mở cảnh báo, không
  điều khiển bơm từ lịch sử cũ. Topic đã có dữ liệu thì dừng (chọn run_id khác hoặc xóa topic cũ).
- Producer idempotent, `acks=all`. Lỗi giao bất kỳ thì thoát 1 và không ghi manifest.
- Cuối cùng ghi một bản manifest vào `backfill.{run_id}.manifest`: spec, seed, khoảng thời gian, số bản theo loại,
  số dòng silver kỳ vọng mỗi ngày, offset từng partition. Job Spark `backfill_ingest.py` chỉ nạp lượt có manifest.
"""
import argparse
import hashlib
import json
import logging
import os
import pathlib
import platform
import sys
import time
from dataclasses import asdict
from datetime import date, datetime, timezone
from typing import Callable, Dict, Optional

from greenhouse_sim import backfill as gen
from greenhouse_sim.catalog import Catalog, load_catalog
from greenhouse_sim.faults import FaultConfig

from .envelope import build_envelope, iso_utc

log = logging.getLogger("mqtt_bridge.backfill")

MANIFEST_VERSION = 1
INGEST_CHANNEL = "backfill"
MAX_PAYLOAD_BYTES = 256 * 1024
LOG_EVERY_S = 30.0
DAY_MS = 86_400_000


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def producer_config(bootstrap: str, client_id: str) -> Dict[str, object]:
    return {"bootstrap.servers": bootstrap, "client.id": client_id, "acks": "all", "enable.idempotence": True,
            "linger.ms": 50, "batch.size": 1_000_000, "compression.type": "zstd",
            "queue.buffering.max.messages": 500_000, "message.timeout.ms": 300_000}


def code_sha256() -> Dict[str, str]:
    """Định danh code sinh dữ liệu (image không có git)."""
    import greenhouse_sim

    sim_dir = pathlib.Path(greenhouse_sim.__file__).resolve().parent
    files = {f"greenhouse_sim/{p.name}": p for p in sorted(sim_dir.glob("*.py"))}
    files["mqtt_bridge/backfill.py"] = pathlib.Path(__file__).resolve()
    files["mqtt_bridge/envelope.py"] = pathlib.Path(__file__).resolve().parent / "envelope.py"
    digest = hashlib.sha256()
    for name, path in files.items():
        digest.update(name.encode() + b"\0" + path.read_bytes())
    return {"files": sorted(files), "sha256": digest.hexdigest()[:16]}


class Deliveries:
    """Callback giao Kafka: số bản và offset lớn nhất theo (topic, partition), lỗi đầu tiên."""

    def __init__(self):
        self.partitions: Dict[str, Dict[int, Dict[str, int]]] = {}
        self.error: Optional[str] = None
        self.delivered = 0

    def __call__(self, err, msg) -> None:
        if err is not None:
            self.error = self.error or f"{msg.topic()}: {err}"
            return
        self.delivered += 1
        part = self.partitions.setdefault(msg.topic(), {}).setdefault(msg.partition(), {"records": 0,
                                                                                     "last_offset": -1})
        part["records"] += 1
        part["last_offset"] = max(part["last_offset"], msg.offset())


def _produce(producer, topic: str, key: bytes, value: bytes, on_delivery) -> None:
    while True:
        try:
            producer.produce(topic, key=key, value=value, on_delivery=on_delivery)
            return
        except BufferError:  # hàng đợi producer đầy: đợi giao bớt rồi gửi lại
            producer.poll(0.5)


def write_run(spec: gen.BackfillSpec, catalog: Catalog, producer, *, clock: Callable[[], datetime] = utc_now,
              monotonic: Callable[[], float] = time.monotonic) -> dict:
    """Sinh và ghi cả lượt; trả manifest (đã ghi vào topic manifest). Lỗi giao thì raise RuntimeError."""
    names = gen.topics(spec.run_id)
    bridge_id = f"{INGEST_CHANNEL}-{spec.run_id}"
    sim = gen.build_simulation(spec, catalog)
    start, end = spec.window(catalog)
    tally = gen.BackfillTally()
    deliveries = Deliveries()
    started_at, t0 = clock(), monotonic()
    next_log = t0 + LOG_EVERY_S
    for sim_time, outs in gen.generate(sim, end, spec.chunk_s):
        tally.add(outs)
        for out in outs:
            kind = gen.kind_of(out)
            if kind not in ("sensor", "ground_truth"):
                continue
            env = build_envelope(out.topic, out.payload, qos=out.qos, retain=out.retain, dup=False,
                                 ingest_time=clock(), ingest_channel=INGEST_CHANNEL, bridge_id=bridge_id,
                                 greenhouse_scope_key=catalog.greenhouse_scope_key,
                                 max_payload_bytes=MAX_PAYLOAD_BYTES)
            _produce(producer, names[kind], env.key, env.value, deliveries)
        producer.poll(0)
        if deliveries.error:
            raise RuntimeError(f"Kafka từ chối bản tin: {deliveries.error}")
        if monotonic() >= next_log:
            elapsed = monotonic() - t0
            done = (sim_time - start) / (end - start)
            log.info("%s: giờ mô phỏng %s (%.1f%%), %d bản cảm biến, %d nhãn, %.0f bản/s", spec.run_id,
                     iso_utc(sim_time), 100 * done, tally.sensor_records, tally.ground_truth_records,
                     (tally.sensor_records + tally.ground_truth_records) / elapsed)
            next_log += LOG_EVERY_S
    remaining = producer.flush(600)
    if remaining or deliveries.error:
        raise RuntimeError(f"Kafka chưa xác nhận {remaining} bản tin; lỗi: {deliveries.error}")
    duration = monotonic() - t0
    counts = tally.summary()
    kafka = {kind: {"topic": names[kind], "partitions": {
        str(p): v for p, v in sorted(deliveries.partitions.get(names[kind], {}).items())}}
        for kind in ("sensor", "ground_truth")}
    produced = {kind: sum(v["records"] for v in kafka[kind]["partitions"].values()) for kind in kafka}
    if produced != {"sensor": counts["sensor_records"], "ground_truth": counts["ground_truth_records"]}:
        raise RuntimeError(f"số bản Kafka xác nhận {produced} khác số bản đã sinh")
    manifest = {
        "manifest_version": MANIFEST_VERSION, "run_id": spec.run_id, "dataset_id": spec.label, "boot_id": spec.label,
        "seed": spec.seed, "start_day_local": spec.start_day.isoformat(), "days": spec.days,
        "timezone": catalog.timezone, "start": iso_utc(start), "end": iso_utc(end),
        "topology": {"greenhouses": spec.greenhouses, "zones_per_greenhouse": spec.zones_per_greenhouse,
                     "devices": len(sim.devices)},
        "faults": asdict(sim.fault_config), "chunk_s": spec.chunk_s,
        "generator": {"catalog_version": catalog.version, "bridge_id": bridge_id, "python": platform.python_version(),
                      "code": code_sha256(), "ingest_channel": INGEST_CHANNEL},
        "topics": names, "counts": counts, "kafka": kafka,
        "started_at": iso_utc(started_at), "finished_at": iso_utc(clock()), "duration_s": round(duration, 1),
        "records_per_s": round((counts["sensor_records"] + counts["ground_truth_records"]) / max(duration, 1e-9)),
    }
    _produce(producer, names["manifest"], spec.run_id.encode(),
             json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8"), deliveries)
    if producer.flush(60) or deliveries.error:
        raise RuntimeError(f"không ghi được manifest: {deliveries.error}")
    return manifest


def ensure_topics(admin, names: Dict[str, str], partitions: int, retention_days: int, consumer_factory) -> None:
    """Tạo topic của lượt. Topic đã có mà có dữ liệu thì dừng: không trộn hai lần sinh vào một lượt."""
    from confluent_kafka import TopicPartition
    from confluent_kafka.admin import NewTopic

    existing = admin.list_topics(timeout=30).topics
    config = {"retention.ms": str(retention_days * DAY_MS)}
    wanted = {"sensor": partitions, "ground_truth": 1, "manifest": 1}
    new = [NewTopic(names[k], num_partitions=n, replication_factor=1, config=config)
           for k, n in wanted.items() if names[k] not in existing]
    for kind in wanted:
        topic = names[kind]
        if topic not in existing:
            continue
        consumer = consumer_factory()
        try:
            parts = existing[topic].partitions
            for p in parts:
                low, high = consumer.get_watermark_offsets(TopicPartition(topic, p), timeout=30)
                if high > low:
                    raise SystemExit(f"topic {topic} đã có dữ liệu: chọn run_id khác hoặc xóa topic cũ")
        finally:
            consumer.close()
    for topic, future in admin.create_topics(new).items() if new else []:
        future.result()
        log.info("đã tạo topic %s", topic)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="mqtt_bridge.backfill", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-id", required=True,
                        help="chữ thường, số, gạch ngang; dùng trong tên topic và thư mục lake")
    parser.add_argument("--start", required=True, help="ngày địa phương bắt đầu (YYYY-MM-DD), từ 00:00")
    parser.add_argument("--days", type=int, required=True, help="số ngày (≥ 1)")
    parser.add_argument("--greenhouses", type=int, default=None, help="mặc định theo catalog")
    parser.add_argument("--zones", type=int, default=None, help="zone mỗi nhà kính, mặc định theo catalog")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--faults", choices=("on", "off"), default="on", help="chèn lỗi ngẫu nhiên theo seed")
    parser.add_argument("--bootstrap", default=os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092"))
    parser.add_argument("--partitions", type=int, default=3, help="partition của topic cảm biến")
    parser.add_argument("--retention-days", type=int, default=7, help="Kafka giữ bao lâu (lake là bản bền)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("greenhouse_sim").setLevel(logging.WARNING)  # mỗi lỗi kéo dài một dòng log: quá nhiều

    from confluent_kafka import Consumer, Producer
    from confluent_kafka.admin import AdminClient

    catalog = load_catalog()
    faults = FaultConfig.from_env({**os.environ, "SIM_FAULTS": args.faults, "SIM_FAULT_COMMANDS": "off"},
                                  run_id=args.run_id)
    spec = gen.BackfillSpec(run_id=args.run_id, start_day=date.fromisoformat(args.start), days=args.days,
                            greenhouses=args.greenhouses or catalog.greenhouses,
                            zones_per_greenhouse=args.zones or catalog.zones_per_greenhouse, seed=args.seed,
                            faults=faults)
    names = gen.topics(spec.run_id)
    start, end = spec.window(catalog)
    log.info("backfill %s: %s → %s (%d ngày từ %s giờ %s), %d × %d, seed %d, chèn lỗi %s → %s", spec.run_id,
             iso_utc(start), iso_utc(end), spec.days, spec.start_day, catalog.timezone, spec.greenhouses,
             spec.zones_per_greenhouse, spec.seed, args.faults, ", ".join(names.values()))
    admin = AdminClient({"bootstrap.servers": args.bootstrap})
    ensure_topics(admin, names, args.partitions, args.retention_days,
                  lambda: Consumer({"bootstrap.servers": args.bootstrap, "group.id": f"backfill-check-{spec.run_id}",
                                    "enable.auto.commit": False}))
    producer = Producer(producer_config(args.bootstrap, f"{INGEST_CHANNEL}-{spec.run_id}"))
    try:
        manifest = write_run(spec, catalog, producer)
    except RuntimeError as exc:
        log.error("backfill %s thất bại, không ghi manifest: %s", spec.run_id, exc)
        return 1
    c = manifest["counts"]
    log.info("backfill %s xong sau %.0f s (%d bản/s): %d bản cảm biến, %d nhãn, silver kỳ vọng %d dòng / %d ngày UTC",
             spec.run_id, manifest["duration_s"], manifest["records_per_s"], c["sensor_records"],
             c["ground_truth_records"], c["expected_silver_rows"], len(c["expected_silver_by_date"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
