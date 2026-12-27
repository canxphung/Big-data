#!/usr/bin/env python3
"""Tải dữ liệu 5 phút của mạng trạm khí hậu USCRN/USRCRN (NOAA NCEI) cho phép đo quy mô nhánh lô (E8).

    python3 scripts/fetch_uscrn.py --years 2024 [--dest .cache/datasets/uscrn] [--stations 8]

Nguồn: Diamond, H. J. và cộng sự (2013), "U.S. Climate Reference Network after One Decade of Operations", BAMS 94,
485–498, https://doi.org/10.1175/BAMS-D-12-00170.1. File: products/subhourly01/<năm>/CRNS0101-05-<năm>-<trạm>.txt, mỗi
trạm một file một năm, 23 cột cố định vị trí, 288 dòng mỗi ngày, khoảng 14 MB. Đây là số đo NGOÀI TRỜI ở Mỹ, không phải nhà kính.

Mỗi file được nén gzip lúc ghi (khoảng 14 MB → 1,5 MB; Spark đọc thẳng .gz). NOAA không công bố checksum và có thể sửa
file cũ, nên `INDEX.json` ghi sha256 của nội dung gốc, số byte, số dòng, giờ tải. File đã có trong index và còn trên đĩa
thì không tải lại; `digest` là sha256 của toàn bộ danh sách, dùng để biết hai lần đo có cùng dữ liệu không.
"""
import argparse
import concurrent.futures
import gzip
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://www.ncei.noaa.gov/pub/data/uscrn/products/subhourly01"
DATASET = "USCRN/USRCRN subhourly01 (5 phút), NOAA National Centers for Environmental Information, " + BASE
FILE_RE = re.compile(r'href="(CRNS0101-05-(\d{4})-[A-Za-z0-9_.-]+\.txt)"')
LINE_CHARS = 134            # 23 cột cố định vị trí (README.txt mục 4); batch/uscrn_load.py cắt theo vị trí


def _get(url: str, timeout: float, attempts: int = 4) -> bytes:
    for attempt in range(1, attempts + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "dataset-fetch/1.0"})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
                expected = response.headers.get("Content-Length")
                if expected is not None and int(expected) != len(body):
                    raise OSError(f"nhận {len(body)}/{expected} byte")
                return body
        except OSError:  # URLError, timeout, đứt giữa chừng
            if attempt == attempts:
                raise
            time.sleep(2 ** attempt)
    raise AssertionError("không tới được đây")


def station_files(listing: str, year: int) -> list:
    """Tên file của `year` trong trang liệt kê thư mục, đã sắp, không lặp."""
    return sorted({name for name, y in FILE_RE.findall(listing) if int(y) == year})


def describe(raw: bytes) -> dict:
    """Kiểm định dạng và tóm tắt một file. File cụt hoặc trang lỗi HTML thì ném ValueError."""
    lines = raw.splitlines()
    if not lines:
        raise ValueError("file rỗng")
    for number, line in enumerate(lines, 1):
        if len(line) != LINE_CHARS or not line[:5].isdigit():
            raise ValueError(f"dòng {number} không đúng định dạng {LINE_CHARS} ký tự: {line[:80]!r}")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw), "rows": len(lines)}


def digest(files: dict) -> str:
    return hashlib.sha256("\n".join(f"{n} {files[n]['sha256']}" for n in sorted(files)).encode()).hexdigest()


def fetch_one(url: str, target: Path, timeout: float) -> dict:
    raw = _get(url, timeout)
    info = describe(raw)
    tmp = target.with_name(f".{target.name}.part")
    with open(tmp, "wb") as handle, gzip.GzipFile(filename="", fileobj=handle, mode="wb", compresslevel=6, mtime=0) as out:
        out.write(raw)
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)
    return info


def fetch(dest: Path, years, stations: int = 0, workers: int = 4, timeout: float = 90.0, base: str = BASE) -> int:
    dest.mkdir(parents=True, exist_ok=True)
    index_path = dest / "INDEX.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {"files": {}}
    files, failed = index["files"], []

    def save():
        index.update(dataset=DATASET, digest=digest(files), files=dict(sorted(files.items())))
        tmp = index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, index_path)

    for year in years:
        names = station_files(_get(f"{base}/{year}/", timeout).decode("utf-8", errors="replace"), year)
        if not names:
            print(f"{year}: không thấy file trạm nào ở {base}/{year}/", file=sys.stderr)
            return 1
        names = names[:stations] if stations else names
        folder = dest / str(year)
        folder.mkdir(exist_ok=True)
        todo = [n for n in names if f"{year}/{n}.gz" not in files or not (folder / f"{n}.gz").is_file()]
        print(f"{year}: {len(names)} trạm, cần tải {len(todo)}", flush=True)
        with concurrent.futures.ThreadPoolExecutor(workers) as pool:
            jobs = {pool.submit(fetch_one, f"{base}/{year}/{n}", folder / f"{n}.gz", timeout): n for n in todo}
            for job in concurrent.futures.as_completed(jobs):
                name = jobs[job]
                try:
                    files[f"{year}/{name}.gz"] = {
                        **job.result(), "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                except (OSError, ValueError) as exc:
                    failed.append(name)
                    print(f"  lỗi {name}: {exc}", file=sys.stderr)
        save()
        have = [files[f"{year}/{n}.gz"] for n in names if f"{year}/{n}.gz" in files]
        print(f"{year}: {len(have)} file, {sum(f['rows'] for f in have)} dòng, "
              f"{sum(f['bytes'] for f in have) / 1e9:.2f} GB gốc", flush=True)
    if failed:
        print(f"Thiếu {len(failed)} file; chạy lại lệnh này để tải nốt.", file=sys.stderr)
    return 1 if failed else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dest", default=".cache/datasets/uscrn", help="thư mục đích")
    parser.add_argument("--years", required=True, help="ví dụ 2024 hoặc 2022,2023,2024")
    parser.add_argument("--stations", type=int, default=0, help="chỉ lấy N trạm đầu mỗi năm (0 = mọi trạm)")
    parser.add_argument("--workers", type=int, default=4, help="số kết nối cùng lúc")
    parser.add_argument("--timeout", type=float, default=90.0)
    args = parser.parse_args(argv)
    return fetch(Path(args.dest), [int(y) for y in args.years.split(",")], args.stations, args.workers, args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
