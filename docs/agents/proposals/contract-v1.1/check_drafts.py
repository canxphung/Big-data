"""Kiểm tra bản nháp contract v1.1: fixtures, envelope do bridge sinh ra, và (tùy chọn) dữ liệu Kafka thật.

    python3 docs/agents/proposals/contract-v1.1/check_drafts.py [kafka_dump.jsonl]

Lấy dump: docker compose --profile pipeline exec -T kafka /opt/kafka/bin/kafka-console-consumer.sh \
  --bootstrap-server localhost:9092 --topic iot.sensor.raw --from-beginning --max-messages 3000 > dump.jsonl

Record ghi trước khi bridge đổi tên (2026-12-05) còn `source`; script đổi thành `ingest_channel` trước khi validate.
Cần jsonschema (đã có sẵn trong môi trường chạy tests/contracts).
"""
import json
import pathlib
import sys
from datetime import datetime, timezone

import jsonschema

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[3]


def validator(name):
    return jsonschema.Draft202012Validator(json.loads((HERE / name).read_text(encoding="utf-8")))


def shim(doc):
    """Đổi `source` (tên hiện tại trong bridge) thành `ingest_channel` (tên đề xuất)."""
    if "source" in doc and "ingest_channel" not in doc:
        doc = {("ingest_channel" if k == "source" else k): v for k, v in doc.items()}
    return doc


def check_fixtures(v, fixtures, field):
    bad = [f["id"] for f in fixtures if (not list(v.iter_errors(f[field]))) != (f["expect"] == "valid")]
    print(f"  {len(fixtures) - len(bad)}/{len(fixtures)} đúng kỳ vọng" + (f"; SAI: {bad}" if bad else ""))
    return not bad


def main():
    ok = True
    env_v = validator("raw_envelope.v1.schema.json")

    print("raw_envelopes.json:")
    ok &= check_fixtures(env_v, json.loads((HERE / "raw_envelopes.json").read_text(encoding="utf-8")), "envelope")

    feedback = json.loads((HERE / "pump_feedback.json").read_text(encoding="utf-8"))
    for schema_id, fixtures in feedback.items():
        print(f"pump_feedback.json / {schema_id}:")
        ok &= check_fixtures(validator(f"{schema_id}.schema.json"), fixtures, "event")

    print("bridge build_envelope hiện tại:")
    sys.path.insert(0, str(REPO / "bigdata" / "ingestion"))
    from mqtt_bridge.envelope import build_envelope
    cases = [
        ("greenhouse/gh01/z1/sensor/temperature", b'{"device_id":"gh01-z1-temperature","value":25.1}', 65536),
        ("greenhouse/gh01/_greenhouse/sensor/water_level", b'{"device_id":"gh01-water_level","value":72}', 65536),
        ("greenhouse/gh01/z1/sensor/temperature", b'{broken', 65536),
        ("greenhouse/gh01/z1/sensor/temperature", b'\xff\xfe', 65536),
        ("greenhouse/gh01/z1/sensor/temperature", b'x' * 5000, 2048),
        ("weird/topic", b'[]', 65536),
    ]
    errors = 0
    for topic, payload, max_bytes in cases:
        e = build_envelope(topic, payload, qos=1, retain=False, dup=False, ingest_time=datetime.now(timezone.utc),
                           ingest_channel="mqtt", bridge_id="check", greenhouse_scope_key="_greenhouse",
                           max_payload_bytes=max_bytes)
        doc = shim(json.loads(e.value))
        errs = [x.message for x in env_v.iter_errors(doc)]
        if doc["key"] != e.key.decode():
            errs.append("Kafka key khác envelope.key")
        if errs:
            errors += 1
            print(f"  SAI {topic}: {errs[:2]}")
    print(f"  {len(cases) - errors}/{len(cases)} hợp lệ")
    ok &= not errors

    if len(sys.argv) > 1:
        print(f"Kafka dump {sys.argv[1]}:")
        sensor_v = jsonschema.Draft202012Validator(json.loads(
            (REPO / "packages/contracts/schemas/sensor_event.v1.schema.json").read_text(encoding="utf-8")))
        total = env_bad = payload_bad = 0
        for line in open(sys.argv[1], encoding="utf-8"):
            if not line.strip():
                continue
            total += 1
            doc = shim(json.loads(line))
            env_bad += any(True for _ in env_v.iter_errors(doc))
            if doc.get("payload_encoding") == "text" and doc.get("parse_error") is None:
                payload_bad += any(True for _ in sensor_v.iter_errors(json.loads(doc["payload"])))
        print(f"  {total} record; envelope sai: {env_bad}; payload sai sensor_event.v1: {payload_bad}")
        ok &= env_bad == 0 and payload_bad == 0

    print("OK" if ok else "CÓ LỖI")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
