"""Backup/restore một cây RedisDocumentStore, không FLUSHDB và không đụng key khác."""
import argparse
import hashlib
import json
import os
import pathlib
import tempfile
from datetime import datetime, timezone

import redis

from src.infrastructure.database.redis_document_store import RedisDocumentStore

FORMAT_VERSION = 1


def export_document(client) -> dict:
    raw = client.get(RedisDocumentStore.KEY)
    document = json.loads(raw) if raw else {}
    if not isinstance(document, dict):
        raise ValueError("RedisDocumentStore root phải là JSON object")
    canonical = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {
        "format_version": FORMAT_VERSION,
        "key": RedisDocumentStore.KEY,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "document": document,
    }


def validate_backup(payload: dict) -> dict:
    if payload.get("format_version") != FORMAT_VERSION or payload.get("key") != RedisDocumentStore.KEY:
        raise ValueError("Sai format hoặc key của RedisDocumentStore backup")
    document = payload.get("document")
    if not isinstance(document, dict):
        raise ValueError("Backup phải chứa document là JSON object")
    canonical = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != payload.get("sha256"):
        raise ValueError("Checksum backup không khớp")
    return document


def write_backup(client, output: pathlib.Path) -> dict:
    if output.exists():
        raise FileExistsError(f"File backup đã tồn tại: {output}")
    payload = export_document(client)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=output.parent,
                                     prefix=output.name + ".", delete=False) as stream:
        temporary = pathlib.Path(stream.name)
        try:
            os.chmod(temporary, 0o600)
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.rename(output)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return payload


def restore_document(client, payload: dict, overwrite: bool = False) -> dict:
    document = validate_backup(payload)
    encoded = json.dumps(document, ensure_ascii=False)
    restored = client.eval(
        "if ARGV[2] == '0' and redis.call('exists', KEYS[1]) == 1 then return 0 end "
        "redis.call('set', KEYS[1], ARGV[1]) return 1",
        1, RedisDocumentStore.KEY, encoded, "1" if overwrite else "0",
    )
    if not restored:
        raise RuntimeError("RedisDocumentStore đang có dữ liệu; chỉ ghi đè khi dùng --force")
    if client.get(RedisDocumentStore.KEY) != encoded:
        raise RuntimeError("Không xác minh được dữ liệu sau restore")
    return document


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "restore"))
    parser.add_argument("file", type=pathlib.Path)
    parser.add_argument("--force", action="store_true", help="restore: ghi đè cây document hiện có")
    args = parser.parse_args(argv)
    client = redis.Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)
    client.ping()
    if args.action == "backup":
        payload = write_backup(client, args.file)
        print(json.dumps({"ok": True, "file": str(args.file), "sha256": payload["sha256"]}))
    else:
        payload = json.loads(args.file.read_text(encoding="utf-8"))
        document = restore_document(client, payload, overwrite=args.force)
        print(json.dumps({"ok": True, "key": RedisDocumentStore.KEY, "top_level_keys": len(document)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
