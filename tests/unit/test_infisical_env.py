"""scripts/infisical_env.py với một Infisical CLI giả (không ra mạng).

CLI giả giữ secret trong một file JSON, ghi lại argv và việc có INFISICAL_TOKEN hay không, và in cả giá trị ra stdout
khi `secrets set` như CLI thật, để kiểm script không làm lộ giá trị.
"""
import contextlib
import importlib.util
import io
import json
import pathlib
import re
import stat
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("infisical_env", ROOT / "scripts" / "infisical_env.py")
ie = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ie)

FAKE_CLI = r'''
import json, os, sys
store_path, log_path = os.environ["FAKE_STORE"], os.environ["FAKE_LOG"]
store = json.load(open(store_path)) if os.path.exists(store_path) else {"folders": [], "secrets": {}}
args = sys.argv[1:]
with open(log_path, "a") as log:
    log.write(json.dumps({"argv": args, "token": os.environ.get("INFISICAL_TOKEN")}) + "\n")
opts = dict(a[2:].split("=", 1) for a in args if a.startswith("--") and "=" in a)
pos = [a for a in args if not a.startswith("--")]
def save():
    json.dump(store, open(store_path, "w"))
def folder_ok(env, path):
    return path == "/" or f"{env}:{path}" in store["folders"]
if pos[:1] == ["login"]:
    if os.environ.get("INFISICAL_UNIVERSAL_AUTH_CLIENT_ID") and os.environ.get("INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET"):
        print("tok-from-login"); sys.exit(0)
    print("missing client id", file=sys.stderr); sys.exit(1)
if pos[:1] == ["export"]:
    env, path = opts["env"], opts["path"]
    if not folder_ok(env, path):
        print(f"Folder with path '{path}' not found", file=sys.stderr); sys.exit(1)
    data = store["secrets"].get(f"{env}:{path}", {})
    print(json.dumps([{"key": k, "value": v} for k, v in data.items()])); sys.exit(0)
if pos[:3] == ["secrets", "folders", "create"]:
    key = f"{opts['env']}:{opts['path'].rstrip('/')}/{opts['name']}"
    if key in store["folders"]:
        print("folder already exists", file=sys.stderr); sys.exit(1)
    store["folders"].append(key); save(); sys.exit(0)
if pos[:2] == ["secrets", "set"]:
    env, path = opts["env"], opts["path"]
    if not folder_ok(env, path):
        print("folder not found", file=sys.stderr); sys.exit(1)
    pairs = {}
    if "file" in opts:  # YAML `KEY: "chuỗi JSON"`, như script ghi
        for line in open(opts["file"]).read().splitlines():
            k, v = line.split(": ", 1)
            pairs[k] = json.loads(v).strip()
    for item in pos[2:]:
        k, v = item.split("=", 1)
        pairs[k] = v  # CLI 0.43 lưu nguyên `@đường/dẫn`, không đọc file
    if any(not k or not v for k, v in pairs.items()):  # như CLI thật
        print("ensure that each secret has a none empty key and value", file=sys.stderr); sys.exit(1)
    if os.environ.get("FAKE_FAIL_SET"):
        print("rejected values: " + ", ".join(pairs.values()), file=sys.stderr); sys.exit(1)
    store["secrets"].setdefault(f"{env}:{path}", {}).update(pairs); save()
    for k, v in pairs.items():
        print(f"| {k} | {v} | SECRET CREATED |")
    sys.exit(0)
print("unknown command", args, file=sys.stderr); sys.exit(3)
'''

ROOT_EXAMPLE = "# Gốc\nMONGO_PASSWORD=\nJWT_SECRET=\n\n# Cổng\nWEB_PUBLISH_PORT=5173\n"
AUTH_EXAMPLE = "PORT=3001\nJWT_SECRET=\n"
MONGO = "4f1c2b9e8d7a6f5e4d3c2b1a0f9e8d7c6b5a4f3e"
JWT = "c0ffee" * 8


class InfisicalEnvTest(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = pathlib.Path(holder.name)
        self.repo = self.tmp / "repo"
        (self.repo / "services/auth").mkdir(parents=True)
        (self.repo / ".env.example").write_text(ROOT_EXAMPLE)
        (self.repo / "services/auth/.env.example").write_text(AUTH_EXAMPLE)
        self.cli_path = self.tmp / "infisical"
        self.cli_path.write_text(f"#!{sys.executable}\n" + FAKE_CLI)
        self.cli_path.chmod(0o755)
        self.store, self.log = self.tmp / "store.json", self.tmp / "log.jsonl"
        self.env = {"PATH": "/usr/bin:/bin", "FAKE_STORE": str(self.store), "FAKE_LOG": str(self.log),
                    "INFISICAL_PROJECT_ID": "proj-1", "INFISICAL_TOKEN": "tok-env"}
        self.files = [f for f in ie.FILES if f.name in ("root", "auth")]

    def cli(self, **extra):
        env = dict(self.env, **extra)
        return ie.make_cli(env={k: v for k, v in env.items() if v is not None}, root=self.repo,
                           binary=str(self.cli_path))[0]

    def run_cmd(self, fn, *args, **extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fn(self.cli(**extra), "prod", self.files, self.repo, *args)
        return code, out.getvalue() + err.getvalue()

    def write_local(self, root_env, auth_env):
        (self.repo / ".env").write_text(root_env)
        (self.repo / "services/auth/.env").write_text(auth_env)

    def remote(self):
        return json.loads(self.store.read_text())["secrets"]

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    # --- định dạng ---

    def test_files_match_bootstrap(self):
        bootstrap = (ROOT / "scripts/bootstrap.sh").read_text(encoding="utf-8")
        pairs = re.findall(r'^copy_if_missing "([^"]+)" "([^"]+)"', bootstrap, re.M)
        self.assertEqual(pairs, [(f.example, f.local) for f in ie.FILES])

    def test_parse_and_format(self):
        text = "# c\nexport A=1\nB='x y'\nC=\"q\\\"t\"\nD=v # chú thích\nA=2\n"
        self.assertEqual(ie.parse_env(text), {"A": "2", "B": "x y", "C": 'q"t', "D": "v"})
        self.assertEqual(ie.format_value("K", "mongodb://u:p@h:27017/db?authSource=admin&x=*"),
                         "mongodb://u:p@h:27017/db?authSource=admin&x=*")  # compose/dotenv đọc nguyên văn
        self.assertEqual(ie.format_value("K", "http://h/a b"), "'http://h/a b'")
        self.assertEqual(ie.format_value("K", "p$ss word"), "'p$ss word'")  # $ không bị compose nội suy
        self.assertEqual(ie.format_value("K", "abc-123_./:@"), "abc-123_./:@")
        with self.assertRaises(ie.InfisicalError):
            ie.format_value("K", "it's")

    def test_render_keeps_example_layout(self):
        content, defaults = ie.render(ROOT_EXAMPLE, {"MONGO_PASSWORD": MONGO, "EXTRA_KEY": "x y"})
        self.assertEqual(content, f"# Gốc\nMONGO_PASSWORD={MONGO}\nJWT_SECRET=\n\n# Cổng\nWEB_PUBLISH_PORT=5173\n\n"
                                  f"{ie.EXTRA_HEADER}\nEXTRA_KEY='x y'\n")
        self.assertEqual(defaults, ["JWT_SECRET", "WEB_PUBLISH_PORT"])

    # --- push ---

    def test_push_creates_folders_and_never_exposes_values(self):
        self.write_local(f"MONGO_PASSWORD={MONGO}\nJWT_SECRET={JWT}\nWEB_PUBLISH_PORT=5173\nEMPTY=\n",
                         f"PORT=3001\nJWT_SECRET={JWT}\n")
        code, output = self.run_cmd(ie.push, False)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.remote(), {
            "prod:/": {"MONGO_PASSWORD": MONGO, "JWT_SECRET": JWT, "WEB_PUBLISH_PORT": "5173"},
            "prod:/auth": {"PORT": "3001", "JWT_SECRET": JWT}})
        self.assertIn("bỏ qua 1 khóa rỗng", output)  # Infisical không nhận giá trị rỗng
        self.assertNotIn(MONGO, output)
        self.assertNotIn(JWT, output)
        for call in self.calls():
            self.assertNotIn(JWT, " ".join(call["argv"]))       # giá trị đi qua file tạm, không qua argv
            self.assertIn("--projectId=proj-1", call["argv"])
            self.assertEqual(call["token"], "tok-env")
        self.assertTrue(all(len(c["argv"]) < 12 for c in self.calls()))  # cả file đi qua --file, không theo từng khóa

    def test_push_rejects_values_infisical_would_trim(self):
        self.write_local("MONGO_PASSWORD='pad '\n", "PORT=3001\n")
        with self.assertRaises(ie.InfisicalError) as ctx:
            self.run_cmd(ie.push, False)
        self.assertIn("MONGO_PASSWORD", str(ctx.exception))
        self.assertFalse(self.store.exists() and self.remote())

    def test_push_refuses_to_overwrite_and_is_all_or_nothing(self):
        self.write_local(f"MONGO_PASSWORD={MONGO}\n", "PORT=3001\n")
        self.assertEqual(self.run_cmd(ie.push, False)[0], 0)
        self.write_local(f"MONGO_PASSWORD={MONGO}\nNEW=1\n", "PORT=9999\n")  # auth đổi PORT → chặn cả root
        code, output = self.run_cmd(ie.push, False)
        self.assertEqual(code, 1)
        self.assertIn("PORT", output)
        self.assertNotIn("NEW", self.remote()["prod:/"])
        code, _ = self.run_cmd(ie.push, True)
        self.assertEqual(code, 0)
        self.assertEqual(self.remote()["prod:/auth"]["PORT"], "9999")
        self.assertEqual(self.remote()["prod:/"]["NEW"], "1")

    def test_cli_errors_are_redacted(self):
        self.write_local(f"MONGO_PASSWORD={MONGO}\n", "PORT=3001\n")
        with self.assertRaises(ie.InfisicalError) as ctx:
            self.run_cmd(ie.push, False, FAKE_FAIL_SET="1")
        self.assertNotIn(MONGO, str(ctx.exception))
        self.assertIn("***", str(ctx.exception))

    # --- pull ---

    def seed_remote(self):
        self.write_local(f"MONGO_PASSWORD={MONGO}\nJWT_SECRET={JWT}\nURL=http://x:1/a?b=c\n", f"JWT_SECRET={JWT}\n")
        self.assertEqual(self.run_cmd(ie.push, False)[0], 0)
        (self.repo / ".env").unlink()
        (self.repo / "services/auth/.env").unlink()

    def test_pull_writes_private_files_from_example_template(self):
        self.seed_remote()
        code, output = self.run_cmd(ie.pull, False)
        self.assertEqual(code, 0, output)
        root_env = self.repo / ".env"
        self.assertEqual(stat.S_IMODE(root_env.stat().st_mode), 0o600)
        self.assertEqual(root_env.read_text(), f"# Gốc\nMONGO_PASSWORD={MONGO}\nJWT_SECRET={JWT}\n\n# Cổng\n"
                                               f"WEB_PUBLISH_PORT=5173\n\n{ie.EXTRA_HEADER}\nURL=http://x:1/a?b=c\n")
        self.assertEqual(ie.parse_env((self.repo / "services/auth/.env").read_text()), {"PORT": "3001", "JWT_SECRET": JWT})
        self.assertIn("giữ mặc định example: WEB_PUBLISH_PORT", output)
        self.assertNotIn(JWT, output)
        self.assertEqual(self.run_cmd(ie.pull, False)[1].count("đã khớp Infisical"), 2)

    def test_pull_refuses_to_clobber_local_changes(self):
        self.seed_remote()
        self.write_local("MONGO_PASSWORD=local-only\n", "PORT=3001\n")
        code, output = self.run_cmd(ie.pull, False)
        self.assertEqual(code, 1)
        self.assertIn("đổi giá trị MONGO_PASSWORD", output)
        self.assertNotIn("local-only", output)
        self.assertEqual((self.repo / ".env").read_text(), "MONGO_PASSWORD=local-only\n")
        self.assertEqual(self.run_cmd(ie.pull, True)[0], 0)
        self.assertEqual(ie.parse_env((self.repo / ".env").read_text())["MONGO_PASSWORD"], MONGO)

    def test_pull_writes_nothing_when_a_folder_is_missing(self):
        self.write_local(f"MONGO_PASSWORD={MONGO}\n", "PORT=3001\n")
        self.files = [f for f in ie.FILES if f.name == "root"]
        self.assertEqual(self.run_cmd(ie.push, False)[0], 0)
        (self.repo / ".env").unlink()
        self.files = [f for f in ie.FILES if f.name in ("root", "auth")]
        with self.assertRaises(ie.InfisicalError):
            self.run_cmd(ie.pull, False)  # /auth chưa có trên Infisical
        self.assertFalse((self.repo / ".env").exists())

    # --- check ---

    def test_check_reports_key_names_only(self):
        self.seed_remote()
        self.assertEqual(self.run_cmd(ie.pull, False)[0], 0)
        code, output = self.run_cmd(ie.check)
        self.assertEqual(code, 0, output)
        self.assertIn("thiếu trên Infisical (pull giữ mặc định example): WEB_PUBLISH_PORT", output)
        self.write_local(f"MONGO_PASSWORD=khac\nJWT_SECRET={JWT}\n", f"JWT_SECRET={JWT}\nPORT=3001\n")
        code, output = self.run_cmd(ie.check)
        self.assertEqual(code, 1)
        self.assertIn("MONGO_PASSWORD", output)
        self.assertNotIn("khac", output)
        self.assertNotIn(JWT, output)

    # --- đăng nhập ---

    def test_machine_identity_logs_in_and_passes_token_by_env(self):
        self.write_local(f"MONGO_PASSWORD={MONGO}\n", "PORT=3001\n")
        code, _ = self.run_cmd(ie.push, False, INFISICAL_TOKEN=None, INFISICAL_UNIVERSAL_AUTH_CLIENT_ID="cid",
                               INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET="csecret")
        self.assertEqual(code, 0)
        calls = self.calls()
        self.assertEqual(calls[0]["argv"][:2], ["login", "--method=universal-auth"])
        self.assertNotIn("--projectId=proj-1", calls[0]["argv"])
        self.assertTrue(all(c["token"] == "tok-from-login" for c in calls[1:]))
        self.assertFalse(any("tok-from-login" in " ".join(c["argv"]) for c in calls))

    def test_credentials_file_outside_repo(self):
        creds = self.tmp / "infisical.env"
        creds.write_text("INFISICAL_PROJECT_ID=proj-file\nINFISICAL_UNIVERSAL_AUTH_CLIENT_ID=cid\n"
                         "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET=csecret\nOTHER=bo-qua\n")
        creds.chmod(0o644)
        with self.assertRaises(ie.InfisicalError) as ctx:  # người khác đọc được → từ chối
            self.cli(INFISICAL_CREDENTIALS=str(creds))
        self.assertIn("chmod 600", str(ctx.exception))
        creds.chmod(0o600)
        cli = self.cli(INFISICAL_CREDENTIALS=str(creds), INFISICAL_TOKEN=None, INFISICAL_PROJECT_ID=None)
        self.assertEqual(cli.project_id, "proj-file")
        self.assertEqual(cli.env["INFISICAL_TOKEN"], "tok-from-login")
        self.assertNotIn("OTHER", cli.env)
        cli = self.cli(INFISICAL_CREDENTIALS=str(creds))  # biến môi trường thắng file
        self.assertEqual((cli.project_id, cli.env["INFISICAL_TOKEN"]), ("proj-1", "tok-env"))
        with self.assertRaises(ie.InfisicalError):
            self.cli(INFISICAL_CREDENTIALS=str(self.tmp / "khong-co.env"))
        self.assertIsNone(ie.load_credentials({"HOME": str(self.tmp)}))  # mặc định không có file: bỏ qua

    def test_configuration_errors(self):
        cases = [dict(INFISICAL_TOKEN=None, INFISICAL_UNIVERSAL_AUTH_CLIENT_ID="cid"),  # thiếu client secret
                 dict(INFISICAL_PROJECT_ID=None)]                                         # token mà không có project
        for extra in cases:
            with self.assertRaises(ie.InfisicalError, msg=extra):
                self.cli(**extra)
        with self.assertRaises(ie.InfisicalError):
            ie.select("root,khong-co")


if __name__ == "__main__":
    unittest.main()
