#!/usr/bin/env python3
"""Tải data.txt.gz của Intel Berkeley Research Lab (cho replay, `greenhouse_sim/intel_lab.py`) và kiểm sha256.

    python3 scripts/fetch_intel_lab.py [--dest .cache/datasets/intel_lab]

Thử nguồn gốc MIT CSAIL trước, rồi bản sao trên GitHub ghim theo commit. Mọi nguồn phải ra đúng SHA256 bên dưới,
nên bản sao không thể thay nội dung. Đã có file đúng sha256 thì không tải lại.

Vì sao tin được SHA256 này (2026-12-10, lúc db.csail.mit.edu không kết nối được): bản `.gz` của mirror giải nén ra
150.910.946 byte, 2.313.682 dòng, 54 mote, timestamp 28/2–3/4/2004, khớp mô tả của trang MIT (≈ 2,3 triệu dòng, 34 MB gzip,
150 MB giải nén); một mirror độc lập khác (zip) trùng từng byte ở 2.313.153 dòng đầu và chỉ bị cắt cụt ở cuối.

Điều kiện dùng của MIT: được dùng/tái bản dưới mọi hình thức, đề nghị ghi nhận nguồn khi công bố.
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

FILENAME = "data.txt.gz"
DATASET = "Intel Berkeley Research Lab, https://db.csail.mit.edu/labdata/labdata.html"
SHA256 = "d99288c8f406ca6604d359ceaa0d8adfffa79e7095061a1e27dc4399f48c7225"
URLS = (
    "https://db.csail.mit.edu/labdata/data.txt.gz",
    "https://raw.githubusercontent.com/melodytangus/IntelLabData/5ffd39ddfd7b22f137353ae6075a926c10ad754e/data.txt.gz",
)
CHUNK = 1 << 20


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, target: Path, timeout: float) -> str:
    """Tải về `target`, trả sha256. Lỗi mạng ném exception."""
    digest = hashlib.sha256()
    request = urllib.request.Request(url, headers={"User-Agent": "dataset-fetch/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response, open(target, "wb") as out:
        for chunk in iter(lambda: response.read(CHUNK), b""):
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def fetch(dest: Path, urls=URLS, expected: str = SHA256, timeout: float = 60.0,
          filename: str = FILENAME, dataset: str = DATASET) -> int:
    """Tải `filename` vào `dest` từ nguồn đầu tiên cho đúng sha256 (dùng chung cho scripts/fetch_agc2019.py)."""
    dest.mkdir(parents=True, exist_ok=True)
    final = dest / filename
    if final.is_file() and sha256_of(final) == expected:
        print(f"Đã có {final} (sha256 khớp)")
        return 0
    for url in urls:
        fd, tmp_name = tempfile.mkstemp(prefix=".download-", dir=dest)
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            print(f"Tải {url} ...", flush=True)  # lỗi in ra stderr (không đệm): giữ đúng thứ tự khi bị pipe
            got = download(url, tmp, timeout)
            if got != expected:
                print(f"  sha256 không khớp ({got}), bỏ nguồn này", file=sys.stderr)
                continue
            os.chmod(tmp, 0o644)  # mkstemp tạo 600; container replay chạy bằng user khác (uid 10001) cần đọc được
            os.replace(tmp, final)
            (dest / "SOURCE.json").write_text(json.dumps(
                {"file": filename, "sha256": expected, "url": url,
                 "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "dataset": dataset},
                ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"  xong: {final} ({final.stat().st_size} byte, sha256 khớp)")
            return 0
        except OSError as exc:  # URLError, timeout, lỗi ghi đĩa
            print(f"  không tải được: {exc}", file=sys.stderr)
        finally:
            tmp.unlink(missing_ok=True)
    print("Không nguồn nào cho đúng sha256; chưa có dữ liệu.", file=sys.stderr)
    return 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dest", default=".cache/datasets/intel_lab", help="thư mục đích")
    parser.add_argument("--timeout", type=float, default=60.0, help="timeout mỗi lần đọc mạng, giây")
    args = parser.parse_args(argv)
    return fetch(Path(args.dest), timeout=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
