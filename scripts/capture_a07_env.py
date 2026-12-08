#!/usr/bin/env python3
"""Chụp thông tin môi trường Giai đoạn 0 vào `artifacts/a07/<run_id>/env.json`."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.a07_harness import capture_env_snapshot, new_run_id  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default=new_run_id())
    parser.add_argument("--no-docker", action="store_true", help="chỉ lấy git/host, bỏ qua Docker checks")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    dest = args.output or (ROOT / "artifacts" / "a07" / args.run_id / "env.json")
    snapshot = capture_env_snapshot(args.run_id, output_path=dest, include_docker=not args.no_docker)
    summary = {
        "output": str(dest.relative_to(ROOT) if dest.is_relative_to(ROOT) else dest),
        "run_id": snapshot["run_id"],
        "commit": snapshot["commit"],
        "git_clean": snapshot["git_clean"],
        "nproc": snapshot["host"]["nproc"],
    }
    if "docker" in snapshot:
        summary["doctor_returncode"] = snapshot["docker"]["doctor_returncode"]
        summary["manifest_returncode"] = snapshot["docker"]["manifest_returncode"]
        summary["running_containers"] = len(snapshot["docker"]["running_containers"])
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if "docker" in snapshot and (snapshot["docker"]["doctor_returncode"] != 0 or snapshot["docker"]["manifest_returncode"] != 0):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
