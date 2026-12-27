"""Kho đăng ký nhà kính và khu vực (metadata bền trong RedisDocumentStore, không TTL).

Kết hợp hai nguồn cho dashboard và API:
- `core:document_store:v1` → `greenhouse_registry`: metadata do admin tạo/sửa (tên, loại cây, ghi chú,
  trạng thái tạm ngừng `paused`). Tự động đi kèm backup/restore của `RedisDocumentStore`.
- `gh:{gh}:active_zones` (Redis set do Spark Q5 ghi): khu vực đã thật sự gửi dữ liệu cảm biến.

Không ghi vào `gh:{gh}:active_zones` để giữ nguyên hợp đồng key của Spark; khu vực admin mới tạo nhưng
chưa gửi dữ liệu sẽ có `connection_status = "waiting"` và `last_seen = None`.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from config.sensor_catalog import SENSOR_CATALOG
from src.adapters.bigdata.pump_commands import GREENHOUSE_ID_RE, ZONE_ID_RE
from src.adapters.bigdata.redis_latest_repository import ACTIVE_ZONES_SCAN_COUNT, latest_key
from src.infrastructure.database.redis_document_store import RedisDocumentStore

REGISTRY_PATH = "greenhouse_registry"
GREENHOUSES_PATH = "greenhouses"
REGISTRY_SCHEMA_VERSION = 1

MAX_GREENHOUSES = 50
MAX_ZONES_PER_GREENHOUSE = 50
MAX_NAME_LEN = 120
MAX_CROP_LEN = 80
MAX_NOTES_LEN = 300

STATUS_ACTIVE = "active"
STATUS_PAUSED = "paused"
VALID_STATUSES = (STATUS_ACTIVE, STATUS_PAUSED)


class RegistryError(ValueError):
    """Dữ liệu đầu vào không hợp lệ (API trả 400)."""


class RegistryNotFound(LookupError):
    """Không tìm thấy nhà kính/khu vực (API trả 404)."""


class RegistryConflict(Exception):
    """Trùng mã nhà kính hoặc khu vực đã tồn tại (API trả 409)."""


class RegistryStale(Exception):
    """Người khác đã lưu bản ghi sau khi form được mở: `expected_revision` cũ (API trả 409)."""


def _as_tree(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _revision(record: Optional[Dict[str, Any]]) -> int:
    """Bản ghi chưa có (nhà kính/zone chỉ có trong catalog) hoặc ghi trước khi có `revision` là phiên bản 0."""
    try:
        return int((record or {}).get("revision") or 0)
    except (TypeError, ValueError):
        return 0


def _check_revision(label: str, record: Optional[Dict[str, Any]], expected: Optional[int]) -> int:
    current = _revision(record)
    if expected is not None and expected != current:
        raise RegistryStale(
            f"{label} vừa được người khác lưu (phiên bản {current}, form đang mở là phiên bản {expected}). "
            "Tải lại để xem thay đổi rồi sửa lại."
        )
    return current


def _implicit_greenhouse(gh_id: str, now_iso: str) -> Dict[str, Any]:
    """Bản ghi tạo ngầm khi lần đầu ghi vào nhà kính chỉ có trong catalog/telemetry: phiên bản 0 như chưa sửa."""
    return {
        "greenhouse_id": gh_id,
        "name": f"Nhà kính {gh_id}",
        "description": "",
        "created_at": now_iso,
        "updated_at": now_iso,
        "zones": {},
    }


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _text(value: Any) -> Optional[str]:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return value


def _clean_text(value: Any, max_len: int, field_name: str, *, required: bool = False) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise RegistryError(f"{field_name} phải là chuỗi")
    if required and not text:
        raise RegistryError(f"{field_name} không được để trống")
    if len(text) > max_len:
        raise RegistryError(f"{field_name} tối đa {max_len} ký tự")
    return text


def zone_order(zone_id: str) -> Tuple[int, Any]:
    if zone_id.startswith("z") and zone_id[1:].isdigit():
        return (0, int(zone_id[1:]))
    return (1, zone_id)


def normalize_greenhouse_id(value: str) -> str:
    gh = (value or "").strip().lower()
    if not GREENHOUSE_ID_RE.match(gh) or int(gh[2:]) < 1:
        raise RegistryError("Mã nhà kính phải có dạng ghNN (ví dụ gh01, gh04)")
    return gh


def normalize_zone_id(value: str) -> str:
    zone = (value or "").strip().lower()
    if not ZONE_ID_RE.match(zone) or int(zone[1:]) < 1:
        raise RegistryError("Mã khu vực phải có dạng zN (ví dụ z1, z5)")
    return zone


def catalog_baseline_topology() -> Dict[str, List[str]]:
    topology = SENSOR_CATALOG["topology"]
    houses = int(topology["greenhouses"])
    zones = int(topology["zones_per_greenhouse"])
    return {
        f"gh{g:02d}": [f"z{z}" for z in range(1, zones + 1)]
        for g in range(1, houses + 1)
    }


def suggest_next_greenhouse_id(existing_ids: Iterable[str]) -> str:
    numbers = [int(gh[2:]) for gh in existing_ids if GREENHOUSE_ID_RE.match(gh) and int(gh[2:]) >= 1]
    candidate = (max(numbers) if numbers else 0) + 1
    if candidate > 99:
        for num in range(1, 100):
            if num not in numbers:
                return f"gh{num:02d}"
        raise RegistryConflict("Đã đạt giới hạn 99 mã nhà kính (gh01–gh99)")
    return f"gh{candidate:02d}"


def suggest_next_zone_id(existing_ids: Iterable[str]) -> str:
    numbers = [int(z[1:]) for z in existing_ids if ZONE_ID_RE.match(z) and int(z[1:]) >= 1]
    return f"z{(max(numbers) if numbers else 0) + 1}"


def _active_zones_from_redis(redis: Any) -> Dict[str, Set[str]]:
    found: Dict[str, Set[str]] = {}
    if redis is None:
        return found
    for raw_key in sorted(redis.scan_iter(match="gh:*:active_zones", count=ACTIVE_ZONES_SCAN_COUNT)):
        key = _text(raw_key)
        parts = (key or "").split(":")
        if len(parts) != 3:
            continue
        gh = parts[1]
        if not GREENHOUSE_ID_RE.match(gh):
            continue
        members = {_text(m) for m in (redis.smembers(raw_key) or ())}
        found[gh] = {m for m in members if m}
    return found


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def classify_connection_status(
    *, paused: bool, last_seen: Optional[str], age_s: Optional[float], stale_after_s: int
) -> str:
    if paused:
        return "paused"
    if not last_seen or age_s is None:
        return "waiting"
    if age_s > stale_after_s:
        return "stale"
    return "online"


class GreenhouseRegistry:
    """Quản lý metadata nhà kính/khu vực và ghép với dữ liệu live từ Redis."""

    def __init__(
        self,
        document_store: Optional[RedisDocumentStore] = None,
        redis_client: Any = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self._redis_client = redis_client
        self.store = document_store or RedisDocumentStore(REGISTRY_PATH, redis_client=redis_client)
        self._clock = clock

    def _raw_redis(self) -> Any:
        if self._redis_client is not None:
            return getattr(self._redis_client, "redis", self._redis_client)
        return getattr(getattr(self.store, "redis_client", None), "redis", None)

    def raw_tree(self) -> Dict[str, Any]:
        data = self.store.get("", None)
        if not isinstance(data, dict):
            return {"greenhouses": {}}
        greenhouses = data.get("greenhouses")
        if not isinstance(greenhouses, dict):
            return {"greenhouses": {}}
        return {"greenhouses": greenhouses}

    def _known_greenhouse_ids(self, redis: Any = None) -> Set[str]:
        ids = set(self.raw_tree()["greenhouses"].keys())
        ids.update(catalog_baseline_topology().keys())
        if redis is not None:
            ids.update(_active_zones_from_redis(redis).keys())
        return ids

    def _known_zone_ids(self, gh: str, redis: Any = None) -> Set[str]:
        tree = self.raw_tree()["greenhouses"]
        zones = set((tree.get(gh) or {}).get("zones", {}).keys())
        zones.update(catalog_baseline_topology().get(gh, ()))
        if redis is not None:
            zones.update(_active_zones_from_redis(redis).get(gh, ()))
        return zones

    def is_known_zone(self, gh: str, zone: str, redis: Any = None) -> bool:
        """True nếu zone thuộc catalog baseline, registry admin hoặc đã từng gửi dữ liệu."""
        baseline = catalog_baseline_topology()
        if zone in baseline.get(gh, ()):
            return True
        tree = self.raw_tree()["greenhouses"]
        if zone in ((tree.get(gh) or {}).get("zones") or {}):
            return True
        if redis is not None:
            return zone in _active_zones_from_redis(redis).get(gh, ())
        return False

    def is_paused_zone(self, gh: str, zone: str) -> bool:
        tree = self.raw_tree()["greenhouses"]
        meta = ((tree.get(gh) or {}).get("zones") or {}).get(zone)
        return isinstance(meta, dict) and meta.get("status") == STATUS_PAUSED

    # --- Ghi: mỗi thao tác đọc–kiểm tra–ghi trong một giao dịch của RedisDocumentStore ---------------------------
    #
    # Hai admin (hai request, hai worker hay hai replica) ghi cùng lúc không làm mất dữ liệu của nhau:
    # - kiểm tra trùng mã, giới hạn số lượng và chọn mã tự động dựa trên dữ liệu đúng lúc ghi;
    # - sửa nhà kính chỉ ghi trường của nhà kính, sửa zone chỉ ghi zone đó, nên không xóa zone người khác vừa tạo;
    # - `revision` của nhà kính/zone tăng mỗi lần sửa. Form gửi kèm `expected_revision` (số đã thấy khi mở form):
    #   nếu người khác đã lưu trước thì báo RegistryStale (409) thay vì ghi đè.

    def _outside_topology(self, redis: Any) -> Tuple[Dict[str, Tuple[str, ...]], Dict[str, Set[str]]]:
        """Nhà kính/zone đã biết ngoài registry: catalog và zone Spark đã thấy gửi dữ liệu (đọc trước giao dịch)."""
        raw_redis = redis if redis is not None else self._raw_redis()
        active = _active_zones_from_redis(raw_redis) if raw_redis is not None else {}
        return catalog_baseline_topology(), active

    def create_greenhouse(
        self,
        *,
        greenhouse_id: Optional[str] = None,
        name: str = "",
        description: str = "",
        redis: Any = None,
    ) -> Dict[str, Any]:
        wanted = normalize_greenhouse_id(greenhouse_id) if greenhouse_id else None
        clean_name = _clean_text(name, MAX_NAME_LEN, "Tên nhà kính")
        clean_desc = _clean_text(description, MAX_NOTES_LEN, "Mô tả")
        baseline, active = self._outside_topology(redis)
        now_iso = _iso(self._clock())

        def apply(tree):
            tree = _as_tree(tree)
            existing_ids = set(tree) | set(baseline) | set(active)
            if len(existing_ids) >= MAX_GREENHOUSES:
                raise RegistryConflict(f"Hệ thống giới hạn tối đa {MAX_GREENHOUSES} nhà kính")
            gh_id = wanted or suggest_next_greenhouse_id(existing_ids)
            if gh_id in existing_ids:
                raise RegistryConflict(f"Nhà kính {gh_id} đã tồn tại")
            record = {
                "greenhouse_id": gh_id,
                "name": clean_name or f"Nhà kính {gh_id}",
                "description": clean_desc,
                "created_at": now_iso,
                "updated_at": now_iso,
                "revision": 1,
                "zones": {},
            }
            tree[gh_id] = record
            return record, tree

        return self.store.transact(GREENHOUSES_PATH, apply)

    def update_greenhouse(
        self,
        greenhouse_id: str,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
        expected_revision: Optional[int] = None,
        redis: Any = None,
    ) -> Dict[str, Any]:
        gh_id = normalize_greenhouse_id(greenhouse_id)
        clean_name = _clean_text(name, MAX_NAME_LEN, "Tên nhà kính", required=True) if name is not None else None
        clean_desc = _clean_text(description, MAX_NOTES_LEN, "Mô tả") if description is not None else None
        baseline, active = self._outside_topology(redis)
        now_iso = _iso(self._clock())

        def apply(tree):
            tree = _as_tree(tree)
            if gh_id not in set(tree) | set(baseline) | set(active):
                raise RegistryNotFound(f"Không tìm thấy nhà kính {gh_id}")
            current = tree.get(gh_id) if isinstance(tree.get(gh_id), dict) else None
            revision = _check_revision(f"Nhà kính {gh_id}", current, expected_revision)
            record = dict(current) if current else _implicit_greenhouse(gh_id, now_iso)
            if clean_name is not None:
                record["name"] = clean_name
            if clean_desc is not None:
                record["description"] = clean_desc
            record["greenhouse_id"] = gh_id
            record["updated_at"] = now_iso
            record["revision"] = revision + 1
            record.setdefault("zones", {})
            tree[gh_id] = record   # `zones` vừa đọc trong giao dịch: không xóa zone người khác vừa tạo
            return record, tree

        return self.store.transact(GREENHOUSES_PATH, apply)

    def create_zone(
        self,
        greenhouse_id: str,
        *,
        zone_id: Optional[str] = None,
        name: str = "",
        crop_type: str = "",
        notes: str = "",
        redis: Any = None,
    ) -> Dict[str, Any]:
        gh_id = normalize_greenhouse_id(greenhouse_id)
        wanted = normalize_zone_id(zone_id) if zone_id else None
        clean_name = _clean_text(name, MAX_NAME_LEN, "Tên khu vực", required=True)
        clean_crop = _clean_text(crop_type, MAX_CROP_LEN, "Loại cây trồng")
        clean_notes = _clean_text(notes, MAX_NOTES_LEN, "Ghi chú")
        baseline, active = self._outside_topology(redis)
        now_iso = _iso(self._clock())

        def apply(tree):
            tree = _as_tree(tree)
            if gh_id not in set(tree) | set(baseline) | set(active):
                raise RegistryNotFound(f"Chưa có nhà kính {gh_id}. Hãy tạo nhà kính trước.")
            gh_record = dict(tree[gh_id]) if isinstance(tree.get(gh_id), dict) else _implicit_greenhouse(gh_id,
                                                                                                         now_iso)
            zones = dict(gh_record.get("zones") or {})
            existing_zones = set(zones) | set(baseline.get(gh_id, ())) | set(active.get(gh_id, ()))
            if len(existing_zones) >= MAX_ZONES_PER_GREENHOUSE:
                raise RegistryConflict(f"Nhà kính {gh_id} giới hạn tối đa {MAX_ZONES_PER_GREENHOUSE} khu vực")
            zid = wanted or suggest_next_zone_id(existing_zones)
            if zid in existing_zones:
                raise RegistryConflict(f"Khu vực {gh_id}/{zid} đã tồn tại")
            zone_record = {
                "zone_id": zid,
                "name": clean_name,
                "crop_type": clean_crop,
                "notes": clean_notes,
                "status": STATUS_ACTIVE,
                "created_at": now_iso,
                "updated_at": now_iso,
                "revision": 1,
            }
            zones[zid] = zone_record
            gh_record.update(zones=zones, updated_at=now_iso)
            tree[gh_id] = gh_record
            return {"greenhouse_id": gh_id, **zone_record, "paused": False}, tree

        return self.store.transact(GREENHOUSES_PATH, apply)

    def update_zone(
        self,
        greenhouse_id: str,
        zone_id: str,
        *,
        name: Optional[str] = None,
        crop_type: Optional[str] = None,
        notes: Optional[str] = None,
        paused: Optional[bool] = None,
        expected_revision: Optional[int] = None,
        redis: Any = None,
    ) -> Tuple[Dict[str, Any], bool]:
        """Cập nhật metadata/trạng thái zone. Trả `(zone_record, paused_changed)`."""
        gh_id = normalize_greenhouse_id(greenhouse_id)
        zid = normalize_zone_id(zone_id)
        changes: Dict[str, Any] = {}
        if name is not None:
            changes["name"] = _clean_text(name, MAX_NAME_LEN, "Tên khu vực")
        if crop_type is not None:
            changes["crop_type"] = _clean_text(crop_type, MAX_CROP_LEN, "Loại cây trồng")
        if notes is not None:
            changes["notes"] = _clean_text(notes, MAX_NOTES_LEN, "Ghi chú")
        if paused is not None:
            changes["status"] = STATUS_PAUSED if paused else STATUS_ACTIVE
        baseline, active = self._outside_topology(redis)
        now_iso = _iso(self._clock())

        def apply(tree):
            tree = _as_tree(tree)
            if gh_id not in set(tree) | set(baseline) | set(active):
                raise RegistryNotFound(f"Không tìm thấy nhà kính {gh_id}")
            gh_record = dict(tree[gh_id]) if isinstance(tree.get(gh_id), dict) else _implicit_greenhouse(gh_id,
                                                                                                         now_iso)
            zones = dict(gh_record.get("zones") or {})
            if zid not in set(zones) | set(baseline.get(gh_id, ())) | set(active.get(gh_id, ())):
                raise RegistryNotFound(f"Không tìm thấy khu vực {gh_id}/{zid}")
            existing = zones.get(zid) if isinstance(zones.get(zid), dict) else None
            revision = _check_revision(f"Khu vực {gh_id}/{zid}", existing, expected_revision)
            record = dict(existing) if existing else {
                "zone_id": zid,
                "name": "",
                "crop_type": "",
                "notes": "",
                "status": STATUS_ACTIVE,
                "created_at": now_iso,
            }
            old_paused = record.get("status") == STATUS_PAUSED
            record.update(changes)
            record.update(zone_id=zid, updated_at=now_iso, revision=revision + 1)
            new_paused = record.get("status") == STATUS_PAUSED
            zones[zid] = record
            gh_record.update(zones=zones, updated_at=now_iso)
            tree[gh_id] = gh_record
            return ({"greenhouse_id": gh_id, **record, "paused": new_paused}, old_paused != new_paused), tree

        return self.store.transact(GREENHOUSES_PATH, apply)

    def build_topology_sync_payload(self) -> Dict[str, Any]:
        """Snapshot retained cho simulator (`sim/topology/config`).

        Chỉ cần đưa các nhà kính/zone nằm ngoài baseline catalog hoặc zone đang tạm ngừng.
        Zone baseline không có mặt ở đây tiếp tục chạy bình thường; khi admin kích hoạt lại một
        zone baseline, snapshot mới không còn `paused: true` nên simulator tự mở lại.
        """
        baseline = catalog_baseline_topology()
        tree = self.raw_tree()["greenhouses"]
        out_houses: List[Dict[str, Any]] = []
        for gh_id in sorted(tree.keys()):
            gh_meta = tree.get(gh_id) or {}
            base_zones = set(baseline.get(gh_id, ()))
            zones_meta = gh_meta.get("zones") or {}
            sync_zones: List[Dict[str, Any]] = []
            for zid in sorted(zones_meta.keys(), key=zone_order):
                z_meta = zones_meta.get(zid) or {}
                paused = z_meta.get("status") == STATUS_PAUSED
                if zid not in base_zones or paused:
                    sync_zones.append({"zone_id": zid, "paused": paused})
            if gh_id not in baseline or sync_zones:
                out_houses.append({"greenhouse_id": gh_id, "zones": sync_zones})
        return {
            "version": REGISTRY_SCHEMA_VERSION,
            "updated_at": _iso(self._clock()),
            "greenhouses": out_houses,
        }

    def build_merged_overview(
        self,
        redis: Any,
        *,
        now: datetime,
        zone_stale_after_s: int,
        zone_sensors: List[str],
        water_level_stale_after_s: Optional[int] = None,
        include_registry_only: bool = True,
    ) -> Dict[str, Any]:
        """Ghép danh sách nhà kính/zone từ Redis `gh:*:active_zones` và registry admin.

        Giữ nguyên các trường cũ (`greenhouse_id`, `zone_id`, `last_seen`, `is_stale`, `stale_after_s`,
        `server_time`) và bổ sung metadata + `connection_status` (`online | waiting | stale | paused`).
        """
        active_map = _active_zones_from_redis(redis)
        tree = self.raw_tree()["greenhouses"] if include_registry_only else {}

        all_gh_ids = sorted(set(active_map.keys()) | set(tree.keys()))
        gh_zones_map: Dict[str, List[str]] = {}
        for gh in all_gh_ids:
            active_zones = active_map.get(gh, set())
            reg_zones = set((tree.get(gh) or {}).get("zones", {}).keys())
            gh_zones_map[gh] = sorted(active_zones | reg_zones, key=zone_order)

        # Một pipeline lấy event_time + source của mọi zone + water_level của mọi nhà kính.
        pipe = redis.pipeline(transaction=False)
        sensor_count = len(zone_sensors)
        for gh in all_gh_ids:
            for zid in gh_zones_map[gh]:
                for sensor in zone_sensors:
                    key = latest_key(gh, zid, sensor)
                    pipe.hget(key, "event_time")
                    pipe.hget(key, "source")
            tank_key = latest_key(gh, None, "water_level")
            pipe.hget(tank_key, "value")
            pipe.hget(tank_key, "event_time")
        raw_results = pipe.execute() if all_gh_ids else []

        cursor = 0
        greenhouses: List[Dict[str, Any]] = []
        counts = {"online": 0, "waiting": 0, "stale": 0, "paused": 0}
        baseline = catalog_baseline_topology()

        for gh in all_gh_ids:
            gh_meta = tree.get(gh) if isinstance(tree.get(gh), dict) else None
            zones_meta = (gh_meta or {}).get("zones") or {}
            zone_list: List[Dict[str, Any]] = []
            for zid in gh_zones_map[gh]:
                seen_stamps: List[str] = []
                sources: Set[str] = set()
                for _ in range(sensor_count):
                    stamp = _text(raw_results[cursor])
                    source = _text(raw_results[cursor + 1])
                    cursor += 2
                    if stamp:
                        seen_stamps.append(stamp)
                    if source:
                        sources.add(source)
                last_seen = max(seen_stamps) if seen_stamps else None
                parsed_seen = _parse_iso(last_seen)
                age = (now - parsed_seen).total_seconds() if parsed_seen is not None else None
                is_stale = age is None or age > zone_stale_after_s

                z_meta = zones_meta.get(zid) if isinstance(zones_meta.get(zid), dict) else None
                paused = bool(z_meta and z_meta.get("status") == STATUS_PAUSED)
                conn_status = classify_connection_status(
                    paused=paused,
                    last_seen=last_seen,
                    age_s=age,
                    stale_after_s=zone_stale_after_s,
                )
                counts[conn_status] += 1
                zone_list.append({
                    "zone_id": zid,
                    "last_seen": last_seen,
                    "is_stale": is_stale,
                    "connection_status": conn_status,
                    "paused": paused,
                    "name": (z_meta or {}).get("name") or None,
                    "crop_type": (z_meta or {}).get("crop_type") or None,
                    "notes": (z_meta or {}).get("notes") or None,
                    "registered": z_meta is not None,
                    "has_telemetry": zid in active_map.get(gh, set()),
                    "source": sorted(sources)[0] if sources else None,
                    "in_baseline": zid in baseline.get(gh, ()),
                    "updated_at": (z_meta or {}).get("updated_at"),
                    "revision": _revision(z_meta),
                })

            tank_val_raw = _text(raw_results[cursor])
            tank_seen = _text(raw_results[cursor + 1])
            cursor += 2
            tank_value: Optional[float] = None
            if tank_val_raw not in (None, ""):
                try:
                    tank_value = float(tank_val_raw)
                except ValueError:
                    tank_value = None
            tank_dt = _parse_iso(tank_seen)
            tank_age = (now - tank_dt).total_seconds() if tank_dt is not None else None
            tank_stale = tank_age is None or (
                water_level_stale_after_s is not None and tank_age > water_level_stale_after_s
            )

            greenhouses.append({
                "greenhouse_id": gh,
                "name": (gh_meta or {}).get("name") or None,
                "description": (gh_meta or {}).get("description") or None,
                "registered": gh_meta is not None,
                "in_baseline": gh in baseline,
                "revision": _revision(gh_meta),
                "next_zone_id": suggest_next_zone_id(gh_zones_map[gh]),
                "water_level": (
                    {"value": tank_value, "event_time": tank_seen, "is_stale": tank_stale}
                    if tank_seen else None
                ),
                "zones": zone_list,
            })

        total_zones = sum(counts.values())
        return {
            "greenhouses": greenhouses,
            "stale_after_s": zone_stale_after_s,
            "server_time": _iso(now),
            "next_greenhouse_id": suggest_next_greenhouse_id(all_gh_ids or baseline.keys()),
            "summary": {
                "total_greenhouses": len(greenhouses),
                "total_zones": total_zones,
                "online_zones": counts["online"],
                "waiting_zones": counts["waiting"],
                "stale_zones": counts["stale"],
                "paused_zones": counts["paused"],
            },
        }
