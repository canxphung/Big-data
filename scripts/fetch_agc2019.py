#!/usr/bin/env python3
"""Tải bộ Autonomous Greenhouse Challenge 2019 (cho replay, `greenhouse_sim/agc2019.py`), kiểm sha256 rồi giải nén.

    python3 scripts/fetch_agc2019.py [--dest .cache/datasets/agc2019]

Nguồn: Hemming, S. và cộng sự (2020), "Autonomous Greenhouse Challenge, Second Edition (2019)", 4TU.ResearchData,
https://doi.org/10.4121/uuid:88d22c60-21b3-4ea8-90db-20249a5be2a7 (version 2), giấy phép CC0.

4TU chỉ phát một file .7z (8,4 MB, md5 do 4TU công bố 2a0c7f3332881caef54ca8f4dc60c9a3 khớp với bản tải ngày
2026-12-11). Python chuẩn không đọc được 7z nên giải nén bằng `bsdtar` (gói libarchive-tools) hoặc `7z`/`7za`/`7zz`
(p7zip). Chỉ lấy file replay cần: GreenhouseClimate.csv và GrodanSens.csv của 6 khoang (≈ 98 MB), cùng ReadMe.pdf
(mô tả cột, đơn vị). Đã có đủ file thì không tải, không giải nén lại.
"""
import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ARCHIVE = "AutonomousGreenhouseChallenge_edition2.7z"
SHA256 = "b889e9ab1663fe3b8a90a3dab71d4340a6ecd49492532c43784cc82d799708ca"
URLS = ("https://data.4tu.nl/file/8b35675d-7549-49cc-a8c3-dedec8d3f23e/12ed099a-41b1-4a1c-a7be-12b588f2e34a",)
DATASET = ("Autonomous Greenhouse Challenge, Second Edition (2019), 4TU.ResearchData, CC0, "
           "https://doi.org/10.4121/uuid:88d22c60-21b3-4ea8-90db-20249a5be2a7")
# Thứ tự khoang giữ khớp greenhouse_sim/agc2019.py (COMPARTMENTS).
COMPARTMENTS = ("Reference", "AICU", "Automatoes", "Digilog", "IUACAAS", "TheAutomators")
MEMBERS = tuple(f"{c}/{name}" for c in COMPARTMENTS for name in ("GreenhouseClimate.csv", "GrodanSens.csv")) \
    + ("ReadMe.pdf",)


def _load_fetcher():
    """Dùng lại phần tải + kiểm sha256 của fetch_intel_lab.py (thư mục scripts/ không phải package)."""
    spec = importlib.util.spec_from_file_location("fetch_intel_lab", Path(__file__).with_name("fetch_intel_lab.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def extract_command(archive: Path, out: Path, members=MEMBERS):
    """Lệnh giải nén bằng công cụ có sẵn trên máy, hoặc None nếu không có."""
    if shutil.which("bsdtar"):
        return ["bsdtar", "-xf", str(archive), "-C", str(out), *members]
    for tool in ("7z", "7za", "7zz"):
        if shutil.which(tool):
            return [tool, "x", "-y", "-bd", f"-o{out}", str(archive), *members]
    return None


def extract(archive: Path, dest: Path, members=MEMBERS) -> int:
    tmp = Path(tempfile.mkdtemp(prefix=".extract-", dir=dest))
    try:
        command = extract_command(archive, tmp, members)
        if command is None:
            print("Cần bsdtar hoặc 7z để giải nén .7z: sudo apt install libarchive-tools (hoặc p7zip-full)",
                  file=sys.stderr)
            return 1
        result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        missing = [m for m in members if not (tmp / m).is_file()]
        if result.returncode != 0 or missing:
            print(f"Giải nén lỗi ({command[0]}, mã {result.returncode}); thiếu {missing or '-'}\n{result.stderr}",
                  file=sys.stderr)
            return 1
        for member in members:  # chuyển vào chỗ sau khi đủ file: lần chạy bị ngắt không để lại bộ dở dang
            target = dest / member
            target.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(tmp / member, 0o644)  # container replay chạy bằng user khác (uid 10001) cần đọc được
            os.replace(tmp / member, target)
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fetch(dest: Path, urls=URLS, expected: str = SHA256, timeout: float = 60.0, members=MEMBERS) -> int:
    dest.mkdir(parents=True, exist_ok=True)
    if all((dest / m).is_file() for m in members):
        print(f"Đã có dữ liệu giải nén ở {dest}")
        return 0
    code = _load_fetcher().fetch(dest, urls, expected, timeout, filename=ARCHIVE, dataset=DATASET)
    if code != 0:
        return code
    code = extract(dest / ARCHIVE, dest, members)
    if code == 0:
        print(f"  giải nén {len(members)} file vào {dest}")
    return code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dest", default=".cache/datasets/agc2019", help="thư mục đích")
    parser.add_argument("--timeout", type=float, default=60.0, help="timeout mỗi lần đọc mạng, giây")
    args = parser.parse_args(argv)
    return fetch(Path(args.dest), timeout=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
