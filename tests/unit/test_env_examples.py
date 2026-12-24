"""Giữ các file env example khớp với compose, để không lệch lại.

- Mỗi biến `${VAR}` mà compose.yaml và các overlay Makefile dùng (server, dev-small, cloud-*) đều có trong .env.example gốc,
  dạng `KEY=` hoặc `# KEY=`, trừ biến do Makefile tự đặt.
- .env.example không có khóa mà compose không dùng, và giá trị ghi trong đó bằng mặc định `${VAR:-x}` của compose.
- Secret và biến bắt buộc (compose chỉ đọc bằng `${VAR:?...}`, không có mặc định, ví dụ địa chỉ/khóa cloud) ghi dạng
  `KEY=` để trống, không comment: điền thiếu thì compose dừng với lời nhắc thay vì chạy với giá trị đoán.
- Chỉ có 6 file example, đúng danh sách của bootstrap.sh / infisical_env.py: không có bản sao thứ hai.
"""
import importlib.util
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("infisical_env", ROOT / "scripts" / "infisical_env.py")
infisical_env = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(infisical_env)

COMPOSE_FILES = ("compose.yaml", "infra/compose/server.yaml", "infra/compose/dev-small.yaml",
                 *(f"infra/compose/cloud-{part}.yaml" for part in ("lake", "kafka", "cassandra", "redis", "mongo")))
MAKE_MANAGED = {"VITE_AI_ENABLED"}          # Makefile đặt theo AI=1
MAKE_MANAGED_PREFIXES = ("REPLAY_", "AGC_")  # make replay-intel-lab / replay-agc đặt từ SPEED/MOTES/COMPARTMENTS/FROM/TO_TIME
SECRETS = {"MONGO_PASSWORD", "MONGODB_URI", "JWT_SECRET", "POSTGRES_PASSWORD", "DOMAIN",
           "GRAFANA_ADMIN_PASSWORD"}
_REF = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)(?:(:?[-?])([^}]*))?\}")
_EXAMPLE_LINE = re.compile(r"^(#\s)?([A-Z_][A-Z0-9_]*)=(.*)$")


def compose_refs():
    refs = {}
    for name in COMPOSE_FILES:
        for match in _REF.finditer((ROOT / name).read_text(encoding="utf-8")):
            key, op, default = match.groups()
            entry = refs.setdefault(key, set())
            if op and op.endswith("-"):
                entry.add(default)
    return refs


def example_entries():
    entries = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        match = _EXAMPLE_LINE.match(line)
        if match:
            commented, key, value = match.groups()
            entries[key] = (bool(commented), infisical_env.parse_env(f"K={value}")["K"])
    return entries


def no_compose_default(refs):
    """Secret và biến compose chỉ đọc mà không có mặc định (bắt buộc khi file chứa nó được dùng)."""
    return SECRETS | {key for key, defaults in refs.items() if not defaults and not make_managed(key)}


def make_managed(key):
    return key in MAKE_MANAGED or key.startswith(MAKE_MANAGED_PREFIXES)


class EnvExamplesTest(unittest.TestCase):
    def test_every_compose_variable_is_documented(self):
        missing = sorted(k for k in compose_refs() if k not in example_entries() and not make_managed(k))
        self.assertEqual(missing, [], "thêm vào .env.example (dạng `# KEY=mặc định` nếu ít dùng)")

    def test_example_has_no_dead_or_make_managed_keys(self):
        refs = compose_refs()
        dead = sorted(k for k in example_entries() if k not in refs)
        self.assertEqual(dead, [], "compose không dùng các khóa này")
        self.assertEqual(sorted(k for k in example_entries() if make_managed(k)), [])

    def test_example_values_match_compose_defaults(self):
        refs = compose_refs()
        for key, defaults in refs.items():
            self.assertLessEqual(len(defaults), 1, f"{key} có nhiều mặc định khác nhau trong compose: {defaults}")
        wrong = {}
        required = no_compose_default(refs)
        for key, (_, value) in example_entries().items():
            if key in required:
                continue
            if refs.get(key) != {value}:
                wrong[key] = (value, sorted(refs.get(key, ())))
        self.assertEqual(wrong, {}, "giá trị trong .env.example (trái) khác mặc định compose (phải)")

    def test_required_values_stay_empty_in_example(self):
        entries = example_entries()
        for key in sorted(no_compose_default(compose_refs())):
            self.assertEqual(entries[key], (False, ""), key)

    def test_only_the_six_examples_exist(self):
        skip = {"node_modules", ".git", ".cache", "dist"}
        found = sorted(str(p.relative_to(ROOT)) for p in ROOT.rglob("*.env.example")  # khớp cả `.env.example`
                       if not skip & set(p.relative_to(ROOT).parts))
        self.assertEqual(found, sorted(f.example for f in infisical_env.FILES))

    def test_service_examples_say_when_they_apply(self):
        for item in infisical_env.FILES:
            if item.name == "root":
                continue
            first = (ROOT / item.example).read_text(encoding="utf-8").splitlines()[0]
            self.assertTrue(first.startswith("# ") and ("Docker" in first or "npm run" in first), item.example)


if __name__ == "__main__":
    unittest.main()
