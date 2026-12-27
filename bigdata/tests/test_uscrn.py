"""USCRN (E8) phần không cần Spark: tải và kiểm file nguồn, chọn file theo khoảng, ánh xạ trạm → zone, so kỳ vọng,
tóm tắt phép đo."""
import contextlib
import gzip
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "bigdata/spark"))

from batch import uscrn_daily_stats, uscrn_load  # noqa: E402


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def uscrn_line(wban: str, moment: datetime, air="-0.5", solar="0", solar_flag="0", humidity="80", humidity_flag="0"):
    """Một dòng subhourly01 đúng vị trí cột (README.txt mục 4); mẫu lấy từ file thật KY_Versailles_3_NNW 2024."""
    local = moment - timedelta(hours=5)
    return (f"{wban:>5} {moment:%Y%m%d} {moment:%H%M} {local:%Y%m%d} {local:%H%M} {'2.622':>6} {'-84.75':>7} {'38.09':>7} "
            f"{air:>7} {'0.0':>7} {solar:>6} {solar_flag} {'-0.8':>7} C 0 {humidity:>5} {humidity_flag} {'-99.000':>7} "
            f"{'-9999.0':>7} {'978':>5} 0 {'1.71':>6} 0")


REAL_LINE = ("63838 20240104 1125 20240104 0625  2.622  -84.75   38.09    -0.5     0.0      0 0    -0.8 C 0    80 0 "
             "-99.000 -9999.0   978 0   1.71 0")


def write_station(folder: pathlib.Path, year: int, station: str, lines):
    path = folder / str(year) / f"CRNS0101-05-{year}-{station}.txt.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(("\n".join(lines) + "\n").encode("ascii")))
    return path


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.fetch = script("fetch_uscrn")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = pathlib.Path(self.tmp.name)
        self.pages = {f"b/2024/{n}": (REAL_LINE.replace("63838", w) + "\n").encode() for n, w in
                      (("CRNS0101-05-2024-KY_A_1_N.txt", "63838"), ("CRNS0101-05-2024-TX_B_2_S.txt", "03047"))}
        self.pages["b/2024/"] = b"".join(f'<a href="{k[7:]}">{k[7:]}</a>\n'.encode() for k in self.pages) \
            + b'<a href="CRNS0101-05-2023-KY_A_1_N.txt">x</a>'
        self.calls = []

        def get(url, timeout, attempts=4):
            self.calls.append(url)
            return self.pages[url]
        patcher = mock.patch.object(self.fetch, "_get", get)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_fetch(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return self.fetch.fetch(self.dest, [2024], base="b")

    def test_fixture_line_has_the_layout_of_the_real_file(self):
        self.assertEqual(uscrn_line("63838", datetime(2024, 1, 4, 11, 25)), REAL_LINE)
        self.assertEqual(len(REAL_LINE), self.fetch.LINE_CHARS)

    def test_download_is_compressed_indexed_and_not_repeated(self):
        self.assertEqual(self.run_fetch(), 0)
        index = json.loads((self.dest / "INDEX.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(index["files"]), ["2024/CRNS0101-05-2024-KY_A_1_N.txt.gz",
                                                  "2024/CRNS0101-05-2024-TX_B_2_S.txt.gz"])
        path = self.dest / "2024/CRNS0101-05-2024-KY_A_1_N.txt.gz"
        self.assertEqual(gzip.decompress(path.read_bytes()), self.pages["b/2024/CRNS0101-05-2024-KY_A_1_N.txt"])
        self.calls.clear()
        self.assertEqual(self.run_fetch(), 0)
        self.assertEqual(self.calls, ["b/2024/"])  # chỉ xem danh sách, không tải lại file

    def test_broken_file_is_reported_and_not_kept(self):
        for body in (b"", b"<html>503 Service Unavailable</html>", REAL_LINE.encode() + b"\n" + REAL_LINE[:60].encode()):
            with self.subTest(body=body[:20]):
                self.pages["b/2024/CRNS0101-05-2024-TX_B_2_S.txt"] = body
                self.assertEqual(self.run_fetch(), 1)
                self.assertFalse((self.dest / "2024/CRNS0101-05-2024-TX_B_2_S.txt.gz").exists())


class SelectionTest(unittest.TestCase):
    def test_files_by_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            for year in (2022, 2023, 2024):
                write_station(folder, year, "KY_A_1_N", [REAL_LINE])
            years = lambda a, b: [int(p.parent.name) for p in uscrn_load.select_files(  # noqa: E731
                folder, date.fromisoformat(a), date.fromisoformat(b))]
            self.assertEqual(years("2024-06-01", "2024-07-01"), [2024])
            self.assertEqual(years("2024-01-01", "2025-01-01"), [2024])
            self.assertEqual(years("2022-06-01", "2024-01-01"), [2022, 2023])
            self.assertEqual(uscrn_load.station_of(folder / "2024/CRNS0101-05-2024-KY_A_1_N.txt.gz"), "63838")

    def test_zone_map_is_stable_and_unique(self):
        wbans = [f"{n:05d}" for n in range(159)]
        zones = uscrn_load.zone_map(reversed(wbans))
        self.assertEqual(zones["00000"], ("gh31", "z1"))
        self.assertEqual(zones["00040"], ("gh32", "z1"))
        self.assertEqual(len(set(zones.values())), 159)
        self.assertEqual({gh for gh, _ in zones.values()}, {"gh31", "gh32", "gh33", "gh34"})
        with self.assertRaises(ValueError):
            uscrn_load.zone_map(wbans, greenhouse_start=99)

    def test_digest_follows_the_files_used(self):
        files = [pathlib.Path("/d/2024/a.gz"), pathlib.Path("/d/2023/a.gz")]
        index = {"files": {"2024/a.gz": {"sha256": "1"}, "2023/a.gz": {"sha256": "2"}, "2022/a.gz": {"sha256": "3"}}}
        self.assertEqual(uscrn_load.source_digest(index, files), uscrn_load.source_digest(index, files[::-1]))
        self.assertNotEqual(uscrn_load.source_digest(index, files), uscrn_load.source_digest(index, files[:1]))
        self.assertIsNone(uscrn_load.source_digest(None, files))

    def test_full_local_days_drop_the_partial_edges(self):
        # Giờ VN = UTC+7: ngày 1/6 bắt đầu lúc 31/5 17:00Z (ngoài khoảng), ngày 3/6 kết thúc lúc 3/6 17:00Z (trong khoảng).
        days = uscrn_daily_stats.full_local_days("2024-06-01T00:00:00.000Z", "2024-06-04T00:00:00.000Z",
                                                 "Asia/Ho_Chi_Minh")
        self.assertEqual(days, [date(2024, 6, 2), date(2024, 6, 3)])


class CheckTest(unittest.TestCase):
    def setUp(self):
        zero = {"values": 0, "out_of_range": 0}
        self.expected = {"2024-06-01": {"temperature": {"values": 10, "out_of_range": 0}, "humidity": zero,
                                        "light": {"values": 5, "out_of_range": 2}}}

    def failed(self, bronze, silver):
        return [c["name"] for c in uscrn_load.source_checks(self.expected, bronze, silver) if not c["ok"]]

    def test_matching_and_lost_rows(self):
        bronze = {"by_sensor": {"temperature": 10, "light": 5}, "invalid_by_reason": {"out_of_range": 2}}
        silver = {"rows_by_date": {"2024-06-01": 13}, "duplicates_removed": 0}
        self.assertEqual(self.failed(bronze, silver), [])
        self.assertEqual(self.failed({**bronze, "by_sensor": {"temperature": 9, "light": 5}}, silver),
                         ["bronze_rows_by_sensor"])
        self.assertEqual(self.failed({**bronze, "invalid_by_reason": {"out_of_range": 2, "identity_mismatch": 1}}, silver),
                         ["bronze_invalid_by_reason"])
        self.assertEqual(self.failed(bronze, {"rows_by_date": {"2024-06-01": 12}, "duplicates_removed": 1}),
                         ["silver_rows_by_date", "duplicates_removed"])


class BenchTest(unittest.TestCase):
    def setUp(self):
        self.bench = script("bench_batch")

    def test_level_and_statistics(self):
        self.assertEqual(self.bench.parse_level("y1=2024-01-01:2025-01-01"),
                         {"name": "y1", "start": "2024-01-01", "end": "2025-01-01", "days": 366})
        for bad in ("y1=2024-01-01:2024-01-01", "=2024-01-01:2024-02-01"):
            with self.assertRaises(Exception):
                self.bench.parse_level(bad)
        self.assertEqual(self.bench.median([3, 1, 2]), 2)
        self.assertEqual(self.bench.median([4, 1, 2, 3]), 2.5)
        self.assertEqual(self.bench.tail_mean([1] * 18 + [5, 7]), 6)  # 10% cuối của 20 ngày = 2 ngày

    def test_failed_step_stops_the_run_and_keeps_the_lake(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            tmp = pathlib.Path(tmp)
            code = self.bench.main(["--lake", str(tmp / "lake"), "--out", str(tmp / "out"), "--submit", "false",
                                    "--level", "a=2024-01-01:2024-01-02", "--level", "b=2024-01-01:2024-01-03"])
            self.assertEqual(code, 1)
            self.assertFalse((tmp / "out/E8.json").exists())
            self.assertEqual([p.name for p in (tmp / "out").glob("*.log")], ["e8-1-a-load.log"])


if __name__ == "__main__":
    unittest.main()
