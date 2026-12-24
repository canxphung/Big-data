#!/usr/bin/env python3
import argparse
import datetime as dt
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "deploy/env/runtime-manifest.json"
PROFILES = ["bigdata", "ai", "tools", "pipeline", "backfill", "monitoring"]


def run(command, timeout=60):
    return subprocess.run(command, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout, check=False)


def command_version(command):
    result = run(command)
    text = (result.stdout or result.stderr).strip()
    return {"command": command, "version": text.splitlines()[0] if text else None, "exit_code": result.returncode}


def image_manifest():
    compose = ["docker", "compose", "-f", "compose.yaml"]
    for profile in PROFILES:
        compose += ["--profile", profile]
    result = run(compose + ["config", "--images"])
    if result.returncode:
        raise RuntimeError(f"docker compose config --images exit {result.returncode}")
    images = {}
    for name in sorted(set(result.stdout.splitlines())):
        inspected = run(["docker", "image", "inspect", name])
        if inspected.returncode:
            images[name] = {"present": False}
            continue
        item = json.loads(inspected.stdout)[0]
        images[name] = {
            "present": True,
            "id": item.get("Id"),
            "repo_digests": item.get("RepoDigests") or [],
            "created": item.get("Created"),
        }
    return images


def connector_specs():
    specs = []
    for line in (ROOT / "infra/spark/connectors.txt").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        sha256, maven_path = line.split(maxsplit=1)
        specs.append({"sha256": sha256, "maven_path": maven_path,
                      "file": Path(maven_path).name})
    return specs


def spark_manifest(specs):
    image = "da_cnpm_242-spark:local"
    jar_names = " ".join(f"/opt/spark/jars/{spec['file']}" for spec in specs)
    command = (
        "python3 --version; java -version; /opt/spark/bin/spark-submit --version; "
        f"sha256sum {jar_names}"
    )
    result = run(["docker", "run", "--rm", "--entrypoint", "/bin/sh", image, "-c", command], timeout=120)
    report = (result.stdout + result.stderr).strip().splitlines()
    manifest = {"image": image, "exit_code": result.returncode, "runtime_report": report}
    if result.returncode == 0:
        hashes = {}
        for line in result.stdout.splitlines():
            fields = line.strip().split()
            if len(fields) == 2 and len(fields[0]) == 64:
                hashes[Path(fields[1]).name] = fields[0]
        manifest["connectors"] = [{**spec, "actual_sha256": hashes.get(spec["file"]),
                                   "verified": hashes.get(spec["file"]) == spec["sha256"]} for spec in specs]
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Ghi manifest phiên bản từ runtime và Docker image thật")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    specs = connector_specs()
    manifest = {
        "schema_version": 1,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "host": {
            "python": command_version(["python3", "--version"]),
            "node": command_version(["node", "--version"]),
            "npm": command_version(["npm", "--version"]),
            "go": command_version(["go", "version"]),
            "docker": command_version(["docker", "--version"]),
        },
        "images": image_manifest(),
        "spark": spark_manifest(specs),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    print(f"Đã ghi {args.output.relative_to(ROOT) if args.output.is_relative_to(ROOT) else args.output}")
    return 0 if manifest["spark"]["exit_code"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
