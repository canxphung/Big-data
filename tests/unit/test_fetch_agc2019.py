"""scripts/fetch_agc2019.py: chọn công cụ giải nén, bỏ qua khi đã đủ file, tải đúng sha256 rồi giải nén, không để lại
bộ dở dang khi file nén thiếu thành phần.

Nguồn giả là file:// trong thư mục tạm; không ra mạng. Test giải nén thật cần bsdtar (cũng dùng để tạo file .7z mẫu).
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import pathlib
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("fetch_agc2019", ROOT / "scripts" / "fetch_agc2019.py")
fetch_agc2019 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch_agc2019)

MEMBERS = ("Reference/GreenhouseClimate.csv", "Reference/GrodanSens.csv", "ReadMe.pdf")


class FetchAgcTest(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = pathlib.Path(holder.name)
        self.dest = self.tmp / "dest"

    def make_archive(self, members):
        src = self.tmp / "src"
        for member in members:
            (src / member).parent.mkdir(parents=True, exist_ok=True)
            (src / member).write_text(f"{member}\n", encoding="utf-8")
        archive = self.tmp / "agc.7z"
        subprocess.run(["bsdtar", "--format", "7zip", "-cf", str(archive), "-C", str(src), *members], check=True)
        return archive, hashlib.sha256(archive.read_bytes()).hexdigest()

    def fetch(self, url, expected, members=MEMBERS):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = fetch_agc2019.fetch(self.dest, [url], expected, timeout=5, members=members)
        return code, err.getvalue()

    def test_extract_command_prefers_bsdtar_then_7z(self):
        archive, out = pathlib.Path("a.7z"), pathlib.Path("out")
        with mock.patch.object(fetch_agc2019.shutil, "which", lambda tool: tool if tool == "bsdtar" else None):
            self.assertEqual(fetch_agc2019.extract_command(archive, out, ("x",))[:2], ["bsdtar", "-xf"])
        with mock.patch.object(fetch_agc2019.shutil, "which", lambda tool: tool if tool == "7za" else None):
            self.assertEqual(fetch_agc2019.extract_command(archive, out, ("x",))[:3], ["7za", "x", "-y"])
        with mock.patch.object(fetch_agc2019.shutil, "which", lambda tool: None):
            self.assertIsNone(fetch_agc2019.extract_command(archive, out, ("x",)))

    def test_skips_download_when_every_member_is_present(self):
        for member in MEMBERS:
            (self.dest / member).parent.mkdir(parents=True, exist_ok=True)
            (self.dest / member).write_text("x")
        code, _ = self.fetch((self.tmp / "khong-co.7z").as_uri(), "0" * 64)
        self.assertEqual(code, 0)

    @unittest.skipUnless(shutil.which("bsdtar"), "cần bsdtar")
    def test_downloads_checks_sha256_and_extracts_readable_files(self):
        archive, sha = self.make_archive(MEMBERS)
        code, err = self.fetch(archive.as_uri(), sha)
        self.assertEqual(code, 0, err)
        for member in MEMBERS:
            path = self.dest / member
            self.assertEqual(path.read_text(encoding="utf-8"), f"{member}\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
        source = json.loads((self.dest / "SOURCE.json").read_text(encoding="utf-8"))
        self.assertEqual((source["file"], source["sha256"]), (fetch_agc2019.ARCHIVE, sha))
        self.assertIn("Autonomous Greenhouse Challenge", source["dataset"])
        self.assertEqual([p.name for p in self.dest.iterdir() if p.name.startswith(".")], [])

    @unittest.skipUnless(shutil.which("bsdtar"), "cần bsdtar")
    def test_wrong_sha256_is_rejected(self):
        archive, _ = self.make_archive(MEMBERS)
        code, err = self.fetch(archive.as_uri(), "0" * 64)
        self.assertEqual(code, 1)
        self.assertIn("sha256 không khớp", err)
        self.assertFalse((self.dest / "ReadMe.pdf").exists())

    @unittest.skipUnless(shutil.which("bsdtar"), "cần bsdtar")
    def test_archive_missing_a_member_leaves_no_partial_set(self):
        archive, sha = self.make_archive(MEMBERS[:2])
        code, err = self.fetch(archive.as_uri(), sha)
        self.assertEqual(code, 1)
        self.assertIn("ReadMe.pdf", err)
        self.assertFalse((self.dest / "Reference").exists())
        self.assertEqual([p.name for p in self.dest.iterdir() if p.name.startswith(".")], [])

    @unittest.skipUnless(shutil.which("bsdtar"), "cần bsdtar")
    def test_no_extract_tool(self):
        archive, sha = self.make_archive(MEMBERS)
        with mock.patch.object(fetch_agc2019.shutil, "which", lambda tool: None):
            code, err = self.fetch(archive.as_uri(), sha)
        self.assertEqual(code, 1)
        self.assertIn("libarchive-tools", err)


if __name__ == "__main__":
    unittest.main()
