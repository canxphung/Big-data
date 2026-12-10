"""scripts/fetch_intel_lab.py: chỉ giữ file đúng sha256, đọc được bởi user khác, thử nguồn kế khi nguồn trước hỏng.

Nguồn giả là file:// trong thư mục tạm; không ra mạng.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import pathlib
import stat
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("fetch_intel_lab", ROOT / "scripts" / "fetch_intel_lab.py")
fetch_intel_lab = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch_intel_lab)

CONTENT = b"2004-02-28 00:59:16.02785 3 1 19.9884 37.0933 45.08 2.69964\n"
GOOD_SHA = hashlib.sha256(CONTENT).hexdigest()


class FetchIntelLabTest(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = pathlib.Path(holder.name)
        self.dest = self.tmp / "dest"
        self.good = self.tmp / "good.gz"
        self.good.write_bytes(CONTENT)
        self.tampered = self.tmp / "tampered.gz"
        self.tampered.write_bytes(CONTENT + b"x")

    def fetch(self, *paths, expected=GOOD_SHA):
        urls = [p if isinstance(p, str) else p.as_uri() for p in paths]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = fetch_intel_lab.fetch(self.dest, urls, expected, timeout=5)
        return code, err.getvalue()

    def leftovers(self):
        return sorted(p.name for p in self.dest.iterdir() if p.name.startswith(".download-"))

    def test_falls_through_broken_and_tampered_sources(self):
        code, err = self.fetch(self.tmp / "missing.gz", self.tampered, self.good)
        self.assertEqual(code, 0)
        self.assertIn("không tải được", err)
        self.assertIn("sha256 không khớp", err)
        final = self.dest / fetch_intel_lab.FILENAME
        self.assertEqual(final.read_bytes(), CONTENT)
        self.assertEqual(stat.S_IMODE(final.stat().st_mode), 0o644)  # container replay (uid khác) đọc được
        source = json.loads((self.dest / "SOURCE.json").read_text(encoding="utf-8"))
        self.assertEqual((source["sha256"], source["url"]), (GOOD_SHA, self.good.as_uri()))
        self.assertEqual(self.leftovers(), [])

    def test_no_matching_source_leaves_nothing(self):
        code, _ = self.fetch(self.tampered)
        self.assertEqual(code, 1)
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()), [])

    def test_existing_good_file_is_not_downloaded_again(self):
        self.assertEqual(self.fetch(self.good)[0], 0)
        self.good.unlink()  # nguồn mất: vẫn xong vì file đích đã đúng sha256
        self.assertEqual(self.fetch(self.good)[0], 0)

    def test_corrupt_existing_file_is_replaced(self):
        self.dest.mkdir()
        (self.dest / fetch_intel_lab.FILENAME).write_bytes(b"hong")
        self.assertEqual(self.fetch(self.good)[0], 0)
        self.assertEqual((self.dest / fetch_intel_lab.FILENAME).read_bytes(), CONTENT)

    def test_pinned_mirror_is_a_fixed_commit(self):
        mirror = fetch_intel_lab.URLS[-1]
        self.assertRegex(mirror, r"/[0-9a-f]{40}/data\.txt\.gz$")
        self.assertRegex(fetch_intel_lab.SHA256, r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
