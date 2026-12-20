#!/usr/bin/env bash
# Lệnh duy nhất khóa deploy của GitHub được chạy trên VM: forced command trong ~/.ssh/authorized_keys, do
# deploy/setup-github-deploy.sh ghi:
#
#   restrict,command="<repo>/deploy/vm-deploy.sh CLOUD=1 PIPELINE=1 SERVER=1" ssh-ed25519 ... github-deploy <owner/repo>
#
# Tham số make nằm ở VM, GitHub không đổi được. Yêu cầu từ GitHub đến qua SSH_ORIGINAL_COMMAND, chỉ nhận:
#   check            Docker dùng được và đăng nhập Infisical được; không ghi gì
#   deploy <commit>  commit 40 ký tự hex phải nằm trên origin/master: fast-forward tới đó (không lùi về bản cũ hơn),
#                    kéo 6 file .env từ Infisical (environment prod, ghi đè bản trên VM), rồi `make up <tham số>`
# Không nhận lệnh, file hay stdin nào khác. VM có file tracked sửa tay hoặc nhánh lệch với GitHub thì dừng, không ghi đè.
# Thông tin đăng nhập Infisical: ~/.config/greenhouse/infisical.env (machine identity Viewer, chmod 600).
set -euo pipefail

BRANCH=master
INFISICAL_ENVIRONMENT=prod
ARG='^[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_.,/-]*$'

fail() { echo "deploy: $*" >&2; exit 1; }

check_ready() {
  docker info >/dev/null 2>&1 || fail "user $(id -un) chưa dùng được Docker (daemon chưa chạy hoặc chưa vào nhóm docker)"
  python3 - "$INFISICAL_ENVIRONMENT" <<'PY'
import sys
sys.path.insert(0, "scripts")
import infisical_env as m
try:
    cli, how = m.make_cli()
    count = len(cli.export(sys.argv[1], "/"))
except m.InfisicalError as exc:
    sys.exit(f"deploy: Infisical chưa dùng được: {exc}")
print(f"deploy: Infisical đăng nhập được ({how}), env gốc có {count} khóa")
PY
}

sync_code() {
  local sha=$1 before deployed
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    fail "VM có file tracked đã sửa tay, không ghi đè (git status để xem); sửa trên GitHub rồi git restore trên VM"
  fi
  before=$(git rev-parse --short HEAD)
  git fetch --quiet origin "$BRANCH"
  git merge-base --is-ancestor "$sha" "origin/$BRANCH" 2>/dev/null || fail "commit $sha không nằm trên origin/$BRANCH"
  deployed=$(git config --get greenhouse.deployed || true)
  if [ -z "$deployed" ]; then
    git checkout --quiet -B "$BRANCH" "$sha"   # lần deploy đầu: đúng commit CI đã kiểm, không phải đầu nhánh lúc clone
  else
    git checkout --quiet "$BRANCH"
    if git merge-base --is-ancestor "$sha" HEAD; then
      echo "deploy: VM đã có commit này hoặc mới hơn, giữ nguyên"
    elif ! git merge --quiet --ff-only "$sha"; then
      fail "nhánh $BRANCH trên VM lệch với origin, không fast-forward được; xử lý tay"
    fi
  fi
  git config greenhouse.deployed "$(git rev-parse HEAD)"
  echo "deploy: code $before -> $(git rev-parse --short HEAD)"
}

main() {
  exec </dev/null
  cd "$(dirname "$0")/.."
  local arg
  for arg in "$@"; do [[ "$arg" =~ $ARG ]] || fail "tham số make trong forced command không hợp lệ: $arg"; done
  local request=${SSH_ORIGINAL_COMMAND:-}
  case "$request" in
    check)
      check_ready
      echo "deploy: VM sẵn sàng, tham số make: ${*:-(không có)}"
      ;;
    "deploy "*)
      local sha=${request#deploy }
      [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || fail "commit phải là 40 ký tự hex"
      exec 9>"${TMPDIR:-/tmp}/greenhouse-deploy.lock"
      flock -n 9 || fail "đang có lượt deploy khác chạy"
      check_ready
      sync_code "$sha"
      python3 scripts/infisical_env.py pull --env "$INFISICAL_ENVIRONMENT" --force
      make up "$@"
      ;;
    *)
      fail "chỉ nhận 'check' hoặc 'deploy <commit 40 ký tự hex>'"
      ;;
  esac
}

main "$@"
