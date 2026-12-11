#!/usr/bin/env python3
"""Lưu các file env của repo trong Infisical, qua Infisical CLI.

    python3 scripts/infisical_env.py push  --env dev    # file .env local → Infisical
    python3 scripts/infisical_env.py pull  --env prod   # Infisical → file .env (server)
    python3 scripts/infisical_env.py check --env prod   # so tên khóa local / Infisical / example

Mỗi file env là một folder trong cùng project và environment (bảng FILES, cùng danh sách với scripts/bootstrap.sh).
`pull` dựng file từ `.env.example` tương ứng, thay giá trị bằng giá trị trên Infisical, nên giữ nguyên thứ tự và chú
thích; khóa không có trên Infisical giữ mặc định của example. Infisical không nhận giá trị rỗng nên `push` bỏ qua khóa
rỗng (pull lại ra giá trị của example, thường cũng rỗng). `push` và `pull` không ghi đè giá trị đang khác nhau nếu không
có `--force`; mọi file được kiểm tra xong mới bắt đầu ghi.

Đăng nhập, theo thứ tự ưu tiên:
- `INFISICAL_TOKEN`: access token sẵn có.
- `INFISICAL_UNIVERSAL_AUTH_CLIENT_ID` + `INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET`: machine identity (server). Script
  gọi `infisical login --method=universal-auth` lấy token, không ghi token ra đĩa.
- Phiên `infisical login` của người dùng (máy dev).
Project: `INFISICAL_PROJECT_ID`, hoặc `.infisical.json` do `infisical init` tạo. Không phải US Cloud thì đặt
`INFISICAL_DOMAIN` (vd https://eu.infisical.com hoặc địa chỉ self-host).
Các biến `INFISICAL_*` trên có thể để trong file ngoài repo `INFISICAL_CREDENTIALS` (mặc định
~/.config/greenhouse/infisical.env, phải chmod 600); biến môi trường thắng giá trị trong file.

Không in giá trị secret. Giá trị đẩy lên đi qua file YAML tạm quyền 600 (`infisical secrets set --file`), không nằm
trên dòng lệnh; output của CLI có giá trị bị nuốt, lỗi được che giá trị trước khi in. (CLI 0.43 không đọc file ở cú pháp
`KEY=@file` dù help có nhắc: nó lưu nguyên chuỗi `@...`.)
"""
import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CREDENTIALS = "~/.config/greenhouse/infisical.env"


@dataclass(frozen=True)
class EnvFile:
    name: str
    local: str
    example: str
    folder: str


FILES = (
    EnvFile("root", ".env", ".env.example", "/"),
    EnvFile("api-gateway", "services/api-gateway/.env", "services/api-gateway/.env.example", "/api-gateway"),
    EnvFile("auth", "services/auth/.env", "services/auth/.env.example", "/auth"),
    EnvFile("core-operations", "services/core-operations/.env", "services/core-operations/.env.example",
            "/core-operations"),
    EnvFile("ai", "services/ai/.env", "services/ai/.env.example", "/ai"),
    EnvFile("web", "apps/web/.env", "apps/web/.env.example", "/web"),
)

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
# Ghi không nháy khi chỉ gồm ký tự này; còn lại bọc nháy đơn (compose, dotenv của Node/Go/Python đều đọc nguyên văn,
# không nội suy `$`).
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9_./:@,+=%~^?*&-]*$")
EXTRA_HEADER = "# Có trên Infisical, không có trong file example"


class InfisicalError(RuntimeError):
    pass


# --- Đọc / ghi định dạng .env ---------------------------------------------------------------

def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        inner = value[1:-1]
        return inner if value[0] == "'" else inner.replace('\\"', '"').replace("\\\\", "\\")
    return re.split(r"\s+#", value, maxsplit=1)[0]


def parse_env(text: str) -> Dict[str, str]:
    """KEY=value → dict; bỏ dòng trống và chú thích; khóa lặp thì lấy lần cuối (như bootstrap.sh)."""
    values: Dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _LINE.match(line)
        if match:
            values[match.group(1)] = _unquote(match.group(2))
    return values


def format_value(key: str, value: str) -> str:
    if _SAFE_VALUE.match(value):
        return value
    if "'" in value or "\n" in value or "\r" in value:
        raise InfisicalError(f"{key}: giá trị chứa dấu ' hoặc xuống dòng, không ghi an toàn vào .env; sửa trên Infisical")
    return f"'{value}'"


def render(example_text: Optional[str], secrets: Dict[str, str]) -> Tuple[str, List[str]]:
    """Nội dung file env và danh sách khóa giữ mặc định của example (không có trên Infisical)."""
    lines: List[str] = []
    seen, defaults = set(), []
    for line in (example_text or "").splitlines():
        match = None if line.lstrip().startswith("#") else _LINE.match(line)
        if not match:
            lines.append(line)
            continue
        key = match.group(1)
        if key in seen:
            continue
        seen.add(key)
        if key in secrets:
            lines.append(f"{key}={format_value(key, secrets[key])}")
        else:
            lines.append(line)
            defaults.append(key)
    extra = sorted(k for k in secrets if k not in seen)
    if extra:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(EXTRA_HEADER)
        lines.extend(f"{key}={format_value(key, secrets[key])}" for key in extra)
    return "\n".join(lines) + "\n", defaults


def diff_keys(current: Dict[str, str], new: Dict[str, str]) -> str:
    """Mô tả khác biệt chỉ bằng tên khóa."""
    parts = []
    added = sorted(set(new) - set(current))
    removed = sorted(set(current) - set(new))
    changed = sorted(k for k in set(current) & set(new) if current[k] != new[k])
    if added:
        parts.append("thêm " + ", ".join(added))
    if removed:
        parts.append("bỏ " + ", ".join(removed))
    if changed:
        parts.append("đổi giá trị " + ", ".join(changed))
    return "; ".join(parts) or "giống nhau"


def write_private(path: Path, content: str) -> None:
    """Ghi nguyên tử, quyền 600 ngay từ đầu (file chứa secret)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- Infisical CLI --------------------------------------------------------------------------

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _redact(text: str, secrets: Iterable[str]) -> str:
    text = _ANSI.sub("", text)
    for value in sorted({s for s in secrets if len(s) >= 4}, key=len, reverse=True):
        text = text.replace(value, "***")
    return " | ".join(line.strip() for line in text.splitlines() if line.strip())


class Cli:
    def __init__(self, binary: str, env: Dict[str, str], project_id: Optional[str], cwd: Path):
        self.binary, self.env, self.project_id, self.cwd = binary, env, project_id, cwd

    def run(self, args: Sequence[str], secrets: Iterable[str] = (), project: bool = True) -> str:
        cmd = [self.binary, *args, "--silent"]
        if project and self.project_id:
            cmd.append(f"--projectId={self.project_id}")
        try:
            # stdin đóng: chưa đăng nhập thì CLI tự mở luồng login tương tác, không được để script treo chờ nhập.
            proc = subprocess.run(cmd, cwd=self.cwd, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=120)
        except FileNotFoundError:
            raise InfisicalError(f"không thấy Infisical CLI `{self.binary}` (cài: https://infisical.com/docs/cli/overview)")
        except subprocess.TimeoutExpired:
            raise InfisicalError(f"`infisical {args[0]}` quá 120 s")
        if proc.returncode != 0:
            message = _redact(proc.stderr or proc.stdout or f"exit {proc.returncode}", secrets)
            if "login" in message.lower() and not self.env.get("INFISICAL_TOKEN"):
                message += " (chạy `infisical login`, hoặc đặt machine identity trong INFISICAL_CREDENTIALS)"
            raise InfisicalError(f"`infisical {' '.join(args[:2])}` lỗi: {message}")
        return proc.stdout

    def login_universal_auth(self) -> str:
        token = self.run(["login", "--method=universal-auth", "--plain"], project=False).strip()
        if not token or len(token.split()) != 1:
            raise InfisicalError("`infisical login --method=universal-auth` không trả token")
        return token

    def export(self, environment: str, folder: str) -> Dict[str, str]:
        out = self.run(["export", f"--env={environment}", f"--path={folder}", "--format=json"])
        try:
            data = json.loads(out or "[]")
        except json.JSONDecodeError:
            raise InfisicalError(f"`infisical export` {folder}: output không phải JSON")
        if isinstance(data, dict):
            return {str(k): "" if v is None else str(v) for k, v in data.items()}
        return {str(item["key"]): "" if item.get("value") is None else str(item["value"]) for item in data}

    def create_folder(self, environment: str, folder: str) -> None:
        parent, name = posixpath.split(folder.rstrip("/"))
        self.run(["secrets", "folders", "create", f"--env={environment}", f"--path={parent or '/'}",
                  f"--name={name}"])

    def set_secrets(self, environment: str, folder: str, values: Dict[str, str]) -> None:
        for key, value in values.items():
            if value == "" or value != value.strip():
                raise InfisicalError(f"{key}: Infisical không nhận giá trị rỗng và cắt khoảng trắng đầu/cuối")
        with tempfile.TemporaryDirectory(prefix="infisical-push-") as tmp:  # thư mục 700
            path = Path(tmp) / "secrets.yaml"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                # Chuỗi JSON là chuỗi YAML nháy kép hợp lệ: không lẫn #, //, nháy hay `: ` trong giá trị với cú pháp.
                handle.writelines(f"{key}: {json.dumps(value)}\n" for key, value in values.items())
            self.run(["secrets", "set", f"--env={environment}", f"--path={folder}", f"--file={path}"],
                     secrets=values.values())


def load_credentials(env: Dict[str, str]) -> Optional[Path]:
    """Nạp biến INFISICAL_* từ file INFISICAL_CREDENTIALS (nếu có) vào `env`, không đè biến đã đặt."""
    explicit = env.get("INFISICAL_CREDENTIALS")
    path = Path(os.path.expanduser(explicit or DEFAULT_CREDENTIALS.replace("~", env.get("HOME", "~"), 1)))
    if not path.is_file():
        if explicit:
            raise InfisicalError(f"INFISICAL_CREDENTIALS={explicit}: không thấy file")
        return None
    if path.stat().st_mode & 0o077:
        raise InfisicalError(f"{path} chứa client secret nhưng người khác đọc được: chmod 600 {path}")
    for key, value in parse_env(path.read_text(encoding="utf-8")).items():
        if key.startswith("INFISICAL_") and value:
            env.setdefault(key, value)
    return path


def make_cli(env: Optional[Dict[str, str]] = None, root: Path = ROOT, binary: Optional[str] = None) -> Tuple[Cli, str]:
    env = dict(os.environ if env is None else env)
    env.setdefault("INFISICAL_DISABLE_UPDATE_CHECK", "true")
    load_credentials(env)
    binary = binary or env.get("INFISICAL_CLI") or "infisical"
    project_id = env.get("INFISICAL_PROJECT_ID") or None
    if not project_id and not (root / ".infisical.json").is_file():
        raise InfisicalError("chưa chọn project: đặt INFISICAL_PROJECT_ID hoặc chạy `infisical init` ở gốc repo")
    cli = Cli(binary, env, project_id, root)
    if env.get("INFISICAL_TOKEN"):
        if not project_id:
            raise InfisicalError("đăng nhập bằng INFISICAL_TOKEN cần INFISICAL_PROJECT_ID")
        return cli, "INFISICAL_TOKEN"
    client_id = env.get("INFISICAL_UNIVERSAL_AUTH_CLIENT_ID")
    client_secret = env.get("INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET")
    if client_id or client_secret:
        if not (client_id and client_secret):
            raise InfisicalError("machine identity cần cả INFISICAL_UNIVERSAL_AUTH_CLIENT_ID và _CLIENT_SECRET")
        if not project_id:
            raise InfisicalError("machine identity cần INFISICAL_PROJECT_ID")
        env["INFISICAL_TOKEN"] = cli.login_universal_auth()
        return cli, "machine identity"
    return cli, "phiên infisical login"


# --- Lệnh -----------------------------------------------------------------------------------

def select(only: Optional[str]) -> List[EnvFile]:
    if not only:
        return list(FILES)
    names = [n.strip() for n in only.split(",") if n.strip()]
    known = {f.name: f for f in FILES}
    unknown = [n for n in names if n not in known]
    if unknown or not names:
        raise InfisicalError(f"--only không hợp lệ: {', '.join(unknown) or '(trống)'}; chọn trong {', '.join(known)}")
    return [known[n] for n in names]


def _read(root: Path, relative: str) -> Optional[str]:
    path = root / relative
    return path.read_text(encoding="utf-8") if path.is_file() else None


def push(cli: Cli, environment: str, files: Sequence[EnvFile], root: Path, force: bool) -> int:
    plan, blocked = [], []
    for item in files:
        text = _read(root, item.local)
        if text is None:
            print(f"{item.local}: chưa có, bỏ qua (tạo bằng `make bootstrap`)")
            continue
        parsed = parse_env(text)
        local = {k: v for k, v in parsed.items() if v != ""}
        empty = sorted(k for k, v in parsed.items() if v == "")
        padded = sorted(k for k, v in local.items() if v != v.strip())
        if padded:
            raise InfisicalError(f"{item.local}: Infisical cắt khoảng trắng đầu/cuối của {', '.join(padded)}; sửa file trước")
        if not local:
            print(f"{item.local}: không có khóa nào có giá trị, bỏ qua")
            continue
        if item.folder != "/":
            try:
                cli.create_folder(environment, item.folder)
            except InfisicalError:
                pass  # đã có folder; lỗi thật (đăng nhập, quyền) sẽ lộ ở export ngay dưới
        remote = cli.export(environment, item.folder)
        conflict = sorted(k for k in local if k in remote and remote[k] != local[k])
        if conflict and not force:
            blocked.append(f"{item.local} → {item.folder}: Infisical đang có giá trị khác cho {', '.join(conflict)}")
        changes = {k: v for k, v in local.items() if remote.get(k) != v}
        plan.append((item, changes, sorted(set(remote) - set(parsed)), empty))
    if blocked:
        print("Không đẩy gì vì sẽ ghi đè giá trị trên Infisical (chạy lại với --force nếu đúng ý):", file=sys.stderr)
        for line in blocked:
            print(f"  {line}", file=sys.stderr)
        return 1
    for item, changes, remote_only, empty in plan:
        if changes:
            cli.set_secrets(environment, item.folder, changes)
        notes = [f"bỏ qua {len(empty)} khóa rỗng"] if empty else []
        if remote_only:
            notes.append(f"chỉ có trên Infisical: {', '.join(remote_only)}")
        note = f" ({'; '.join(notes)})" if notes else ""
        print(f"{item.local} → {environment}:{item.folder}: ghi {len(changes)} khóa{note}")
    return 0


def pull(cli: Cli, environment: str, files: Sequence[EnvFile], root: Path, force: bool) -> int:
    plan, blocked = [], []
    for item in files:
        content, defaults = render(_read(root, item.example), cli.export(environment, item.folder))
        current_text = _read(root, item.local)
        if current_text is not None:
            difference = diff_keys(parse_env(current_text), parse_env(content))
            if difference == "giống nhau":
                print(f"{item.local}: đã khớp Infisical")
                continue
            if not force:
                blocked.append(f"{item.local}: {difference}")
                continue
        plan.append((item, content, defaults))
    if blocked:
        print("Không ghi file nào vì file local khác Infisical (chạy lại với --force để ghi đè):", file=sys.stderr)
        for line in blocked:
            print(f"  {line}", file=sys.stderr)
        return 1
    for item, content, defaults in plan:
        write_private(root / item.local, content)
        note = f"; giữ mặc định example: {', '.join(defaults)}" if defaults else ""
        print(f"{environment}:{item.folder} → {item.local} (600){note}")
    return 0


def check(cli: Cli, environment: str, files: Sequence[EnvFile], root: Path) -> int:
    in_sync = True
    for item in files:
        try:
            remote = cli.export(environment, item.folder)
        except InfisicalError as exc:
            print(f"{item.local}: {exc}")
            in_sync = False
            continue
        example_text = _read(root, item.example)
        example = parse_env(example_text or "")
        notes = []
        missing = sorted(set(example) - set(remote))
        if missing:
            notes.append("thiếu trên Infisical (pull giữ mặc định example): " + ", ".join(missing))
        extra = sorted(set(remote) - set(example))
        if extra:
            notes.append("chỉ có trên Infisical: " + ", ".join(extra))
        current_text = _read(root, item.local)
        if current_text is None:
            notes.append("chưa có file local")
            in_sync = False
        else:
            difference = diff_keys(parse_env(current_text), parse_env(render(example_text, remote)[0]))
            if difference != "giống nhau":
                notes.append(f"pull sẽ {difference}")
                in_sync = False
        print(f"{item.local} ↔ {environment}:{item.folder}: " + ("; ".join(notes) or "khớp"))
    return 0 if in_sync else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("push", "pull", "check"))
    parser.add_argument("--env", default=os.getenv("INFISICAL_ENV", "dev"),
                        help="environment slug trên Infisical: dev, staging, prod (INFISICAL_ENV)")
    parser.add_argument("--only", help=f"chỉ các file: {', '.join(f.name for f in FILES)} (phân cách bằng dấu phẩy)")
    parser.add_argument("--force", action="store_true", help="cho ghi đè giá trị đang khác (push: trên Infisical; pull: file local)")
    args = parser.parse_args(argv)
    try:
        files = select(args.only)
        cli, auth = make_cli()
        print(f"Infisical: environment {args.env}, đăng nhập bằng {auth}")
        if args.command == "push":
            return push(cli, args.env, files, ROOT, args.force)
        if args.command == "pull":
            return pull(cli, args.env, files, ROOT, args.force)
        return check(cli, args.env, files, ROOT)
    except InfisicalError as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
