"""deploy/vm-deploy.sh (forced command của khóa deploy trên VM) và bước deploy trong .github/workflows/deploy.yml.

Chạy trên repo git đồ chơi: origin giả làm GitHub (url.insteadOf), API GitHub giả trả kết quả CI, docker/Infisical/make
giả. Không cần mạng, Docker hay VM. Phần workflow cần PyYAML, thiếu thì bỏ qua.
"""
import fcntl
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.parse

try:
    import yaml
except ImportError:  # pragma: no cover - CI cài PyYAML cho job deploy
    yaml = None

ROOT = pathlib.Path(__file__).resolve().parents[2]
REPO = "owner/repo"
GITHUB_URL = f"https://github.com/{REPO}.git"
CI_RUNS = f"/repos/{REPO}/actions/workflows/ci.yml/runs"

# check_ready import module này từ scripts/; `pull` là bước kéo .env.
INFISICAL_STUB = """import sys
class InfisicalError(Exception):
    pass
class _Cli:
    def export(self, env, path):
        return {"JWT_SECRET": "x"}
def make_cli():
    return _Cli(), "stub"
if __name__ == "__main__" and sys.argv[1:2] == ["pull"]:
    print("PULL " + " ".join(sys.argv[2:]))
"""
# make up thật dựng cả stack; ở đây chỉ in commit đang chạy và hỏng khi code là bản "broken".
MAKEFILE = 'up:\n\t@echo "MAKE_UP_ON=$$(cat app.txt) CLOUD=$(CLOUD)"; test "$$(cat app.txt)" != broken\n'


def write_exec(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class FakeGitHub(http.server.BaseHTTPRequestHandler):
    """GET .../actions/workflows/ci.yml/runs: lượt push lên master đạt cho các SHA trong `passed`."""
    passed = set()
    queries = []

    def do_GET(self):  # noqa: N802 - tên của BaseHTTPRequestHandler
        url = urllib.parse.urlsplit(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        type(self).queries.append(query)
        if url.path != CI_RUNS:
            self.send_error(404)
            return
        sha = query.get("head_sha", "")
        runs = []
        if sha in self.passed:
            runs = [{"head_sha": sha, "event": "push", "head_branch": "master", "conclusion": "success"}]
        body = json.dumps({"total_count": len(runs), "workflow_runs": runs}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ToyRepo:
    """origin (bare) với c1 v1 -> c2 v2 -> c3 broken -> c4 v4 trên master, và c_side trên nhánh khác."""

    def __init__(self, base):
        self.base = base
        self.origin = base / "origin.git"
        self.env = {
            "PATH": f"{base / 'stub'}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(base / "home"),
            "TMPDIR": str(base),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "LANG": "C.UTF-8",
        }
        (base / "home").mkdir()
        (base / "stub").mkdir()
        write_exec(base / "stub" / "docker", "#!/bin/sh\nexit 0\n")
        self.git("init", "-q", "--bare", "-b", "master", str(self.origin))
        dev = base / "dev"
        self.git("clone", "-q", str(self.origin), str(dev))
        (dev / "deploy").mkdir()
        (dev / "scripts").mkdir()
        shutil.copy(ROOT / "deploy" / "vm-deploy.sh", dev / "deploy" / "vm-deploy.sh")
        (dev / "scripts" / "infisical_env.py").write_text(INFISICAL_STUB, encoding="utf-8")
        (dev / "Makefile").write_text(MAKEFILE, encoding="utf-8")
        self.commits = {}
        for name, content in (("c1", "v1"), ("c2", "v2"), ("c3", "broken"), ("c4", "v4")):
            (dev / "app.txt").write_text(content + "\n", encoding="utf-8")
            self.git("-C", str(dev), "add", "-A")
            self.git("-C", str(dev), "commit", "-qm", name)
            self.commits[name] = self.git("-C", str(dev), "rev-parse", "HEAD")
        self.git("-C", str(dev), "push", "-q", "origin", "master")
        self.git("-C", str(dev), "checkout", "-qb", "side")
        (dev / "app.txt").write_text("side\n", encoding="utf-8")
        self.git("-C", str(dev), "commit", "-qam", "side")
        self.commits["side"] = self.git("-C", str(dev), "rev-parse", "HEAD")
        self.git("-C", str(dev), "push", "-q", "origin", "side")

    def git(self, *args):
        result = subprocess.run(["git", *args], env=self.env, capture_output=True, text=True, check=True)
        return result.stdout.strip()


class VmDeployTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.toy = ToyRepo(pathlib.Path(cls._tmp.name))
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
        cls.api = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls._tmp.cleanup()

    def setUp(self):
        # VM mới clone (như vm-bootstrap.sh): đang ở đầu master (c4), chưa deploy lần nào.
        self.vm = pathlib.Path(tempfile.mkdtemp(dir=self.toy.base))
        self.toy.git("clone", "-q", str(self.toy.origin), str(self.vm / "repo"))
        self.vm = self.vm / "repo"
        self.vm_git("config", "remote.origin.url", GITHUB_URL)
        self.vm_git("config", f"url.{self.toy.origin}.insteadOf", GITHUB_URL)
        FakeGitHub.passed = set()
        FakeGitHub.queries = []
        self.c = self.toy.commits

    def vm_git(self, *args):
        return self.toy.git("-C", str(self.vm), *args)

    def run_vm(self, request, args=("CLOUD=1",), api=None):
        env = {**self.toy.env, "SSH_ORIGINAL_COMMAND": request, "GREENHOUSE_GITHUB_API": api or self.api}
        result = subprocess.run(["bash", str(self.vm / "deploy" / "vm-deploy.sh"), *args], env=env,
                                capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        return result.returncode, result.stdout + result.stderr

    def deploy(self, name, **kwargs):
        return self.run_vm(f"deploy {self.c[name]}", **kwargs)

    def head(self):
        return self.vm_git("rev-parse", "HEAD")

    def recorded(self):
        result = subprocess.run(["git", "-C", str(self.vm), "config", "--get", "greenhouse.deployed"],
                                env=self.toy.env, capture_output=True, text=True)
        return result.stdout.strip() or None

    def ran_on(self, out):
        return [line.split()[0].split("=", 1)[1] for line in out.splitlines() if line.startswith("MAKE_UP_ON=")]

    def test_deploys_exactly_the_requested_commit(self):
        FakeGitHub.passed = {self.c["c2"]}
        rc, out = self.deploy("c2")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.head(), self.c["c2"])       # không phải đầu master lúc clone (c4)
        self.assertEqual(self.ran_on(out), ["v2"])
        self.assertIn("CLOUD=1", out)                     # tham số make từ forced command
        self.assertIn("PULL --env prod --only root --force", out)  # chỉ .env gốc, file duy nhất Compose đọc
        self.assertEqual(self.recorded(), self.c["c2"])
        self.assertEqual(FakeGitHub.queries[-1]["head_sha"], self.c["c2"])
        self.assertEqual((FakeGitHub.queries[-1]["event"], FakeGitHub.queries[-1]["branch"]), ("push", "master"))

    def test_refuses_a_commit_without_a_passing_ci_run(self):
        before = self.head()
        rc, out = self.deploy("c2")
        self.assertEqual(rc, 1, out)
        self.assertIn("chưa có lượt CI", out)
        self.assertEqual(self.head(), before)
        self.assertEqual(self.ran_on(out), [])
        self.assertIsNone(self.recorded())

    def test_refuses_when_github_cannot_be_asked(self):
        FakeGitHub.passed = {self.c["c2"]}
        before = self.head()
        rc, out = self.deploy("c2", api="http://127.0.0.1:9")
        self.assertEqual(rc, 1, out)
        self.assertIn("không hỏi được GitHub", out)
        self.assertEqual((self.head(), self.ran_on(out)), (before, []))

    def test_failed_make_up_is_not_recorded_and_the_commit_before_it_can_still_deploy(self):
        FakeGitHub.passed = {self.c["c1"], self.c["c2"], self.c["c3"]}
        self.assertEqual(self.deploy("c1")[0], 0)
        rc, out = self.deploy("c3")
        self.assertEqual(rc, 1, out)
        self.assertIn("make up lỗi", out)
        self.assertEqual(self.recorded(), self.c["c1"])
        # c2 cũ hơn bản hỏng c3 nhưng mới hơn bản đã chạy tốt c1: phải chạy đúng c2, không giữ c3.
        rc, out = self.deploy("c2")
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.head(), self.ran_on(out), self.recorded()), (self.c["c2"], ["v2"], self.c["c2"]))

    def test_older_than_the_deployed_commit_is_skipped_without_running_anything(self):
        FakeGitHub.passed = {self.c["c2"], self.c["c4"]}
        self.assertEqual(self.deploy("c4")[0], 0)
        rc, out = self.deploy("c2")
        self.assertEqual(rc, 0, out)
        self.assertIn("không lùi bản", out)
        self.assertEqual((self.head(), self.ran_on(out), self.recorded()), (self.c["c4"], [], self.c["c4"]))

    def test_same_commit_runs_again_to_reload_env(self):
        FakeGitHub.passed = {self.c["c2"]}
        self.assertEqual(self.deploy("c2")[0], 0)
        rc, out = self.deploy("c2")
        self.assertEqual((rc, self.ran_on(out)), (0, ["v2"]), out)

    def test_commit_outside_master_is_refused(self):
        FakeGitHub.passed = {self.c["side"]}
        rc, out = self.deploy("side")
        self.assertEqual(rc, 1, out)
        self.assertIn("không nằm trên origin/master", out)
        self.assertEqual(self.ran_on(out), [])

    def test_hand_edited_tracked_file_stops_the_deploy(self):
        FakeGitHub.passed = {self.c["c2"]}
        (self.vm / "app.txt").write_text("hand\n", encoding="utf-8")
        rc, out = self.deploy("c2")
        self.assertEqual(rc, 1, out)
        self.assertEqual((self.vm / "app.txt").read_text(encoding="utf-8"), "hand\n")

    def test_local_commit_on_the_vm_stops_the_deploy(self):
        FakeGitHub.passed = {self.c["c4"]}
        (self.vm / "local.txt").write_text("x\n", encoding="utf-8")
        self.vm_git("add", "local.txt")
        self.vm_git("commit", "-qm", "local")
        local = self.head()
        rc, out = self.deploy("c4")
        self.assertEqual(rc, 1, out)
        self.assertIn("không có trên origin/master", out)
        self.assertEqual(self.head(), local)

    def test_only_check_and_deploy_requests_are_accepted(self):
        FakeGitHub.passed = {self.c["c2"]}
        sha = self.c["c2"]
        for request in ("id", "", f"deploy {sha}; id", f"deploy {sha} && id", "deploy abc", f"deploy {sha.upper()}",
                        f"check; id"):
            rc, out = self.run_vm(request)
            self.assertEqual((rc, self.ran_on(out)), (1, []), (request, out))
        self.assertIsNone(self.recorded())

    def test_check_reports_ready_and_writes_nothing(self):
        before = self.head()
        rc, out = self.run_vm("check")
        self.assertEqual(rc, 0, out)
        self.assertIn("VM sẵn sàng, tham số make: CLOUD=1", out)
        self.assertEqual((self.head(), self.recorded()), (before, None))

    def test_odd_make_arguments_in_the_forced_command_are_refused(self):
        for args in (("CLOUD=1", "X=$(id)"), ("CLOUD=1;id",), ("-f", "evil.mk")):
            rc, out = self.run_vm("check", args=args)
            self.assertEqual(rc, 1, (args, out))
            self.assertIn("không hợp lệ", out)

    def test_concurrent_deploy_is_refused(self):
        FakeGitHub.passed = {self.c["c2"]}
        with open(self.toy.base / "greenhouse-deploy.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # một lượt deploy khác đang giữ khóa
            rc, out = self.deploy("c2")
        self.assertEqual(rc, 1, out)
        self.assertIn("lượt deploy khác", out)
        self.assertEqual(self.ran_on(out), [])


class DeployScriptsSyntaxTest(unittest.TestCase):
    def test_bash_syntax(self):
        for script in sorted((ROOT / "deploy").glob("*.sh")):
            result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, f"{script.name}: {result.stderr}")


@unittest.skipIf(yaml is None, "cần PyYAML")
class DeployWorkflowTest(unittest.TestCase):
    SHA = "a" * 40
    LATEST = "b" * 40

    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8"))
        steps = cls.workflow["jobs"]["deploy"]["steps"]
        assert len(steps) == 1
        cls.script = steps[0]["run"]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self._tmp.name)
        (self.base / "stub").mkdir()
        (self.base / "home").mkdir()
        write_exec(self.base / "stub" / "ssh", '#!/bin/sh\nprintf "%s\\n" "$@" > "$LOG/ssh"\n')
        write_exec(self.base / "stub" / "gh", '#!/bin/sh\nprintf "%s\\n" "$@" > "$LOG/gh"\nprintf "%s\\n" "$FAKE_GH_SHA"\n')

    def tearDown(self):
        self._tmp.cleanup()

    def run_step(self, event, run_sha="", latest="", secrets=True):
        env = {
            "PATH": f"{self.base / 'stub'}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(self.base / "home"), "LOG": str(self.base), "FAKE_GH_SHA": latest,
            "GITHUB_EVENT_NAME": event, "GITHUB_REPOSITORY": REPO, "RUN_SHA": run_sha, "GH_TOKEN": "t",
            "VM_HOST": "203.0.113.5" if secrets else "", "VM_USER": "azureuser",
            "VM_SSH_KEY": "-----BEGIN KEY-----", "VM_KNOWN_HOSTS": "203.0.113.5 ssh-ed25519 AAAA",
        }
        result = subprocess.run(["bash", "-eo", "pipefail", "-c", self.script], env=env, capture_output=True, text=True)
        ssh = self.base / "ssh"
        return result.returncode, result.stdout + result.stderr, ssh.read_text().splitlines() if ssh.exists() else None

    def test_triggers_only_after_ci_on_master_pushes(self):
        on = self.workflow.get("on", self.workflow.get(True))  # PyYAML đọc khóa `on` thành True
        self.assertEqual(on["workflow_run"], {"workflows": ["CI"], "types": ["completed"], "branches": ["master"]})
        condition = self.workflow["jobs"]["deploy"]["if"]
        self.assertIn("github.event.workflow_run.conclusion == 'success'", condition)
        self.assertIn("github.event.workflow_run.event == 'push'", condition)
        self.assertEqual(self.workflow["permissions"], {"actions": "read"})
        self.assertIs(self.workflow["concurrency"]["cancel-in-progress"], False)

    def test_without_secrets_it_skips(self):
        rc, out, ssh = self.run_step("workflow_run", run_sha=self.SHA, secrets=False)
        self.assertEqual((rc, ssh), (0, None), out)
        self.assertIn("bỏ qua deploy", out)

    def test_ci_run_sends_only_the_tested_commit(self):
        rc, out, ssh = self.run_step("workflow_run", run_sha=self.SHA)
        self.assertEqual(rc, 0, out)
        self.assertEqual(ssh[-1], f"deploy {self.SHA}")
        self.assertIn("IdentitiesOnly=yes", ssh)
        self.assertIn("StrictHostKeyChecking=yes", ssh)
        self.assertFalse((self.base / "gh").exists())

    def test_manual_run_deploys_the_latest_commit_that_passed_ci(self):
        rc, out, ssh = self.run_step("workflow_dispatch", latest=self.LATEST)
        self.assertEqual(rc, 0, out)
        self.assertEqual(ssh[-1], f"deploy {self.LATEST}")
        query = (self.base / "gh").read_text()
        for part in (f"repos/{REPO}/actions/workflows/ci.yml/runs", "branch=master", "event=push", "status=success"):
            self.assertIn(part, query)

    def test_manual_run_without_any_passing_ci_does_not_deploy(self):
        rc, out, ssh = self.run_step("workflow_dispatch", latest="")
        self.assertEqual((rc, ssh), (1, None), out)

    def test_malformed_commit_is_not_sent(self):
        rc, out, ssh = self.run_step("workflow_run", run_sha="abc; id")
        self.assertEqual((rc, ssh), (1, None), out)


if __name__ == "__main__":
    unittest.main()
