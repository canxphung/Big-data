#!/usr/bin/env bash
# Lệnh duy nhất khóa deploy của GitHub được chạy trên VM: forced command trong ~/.ssh/authorized_keys, do
# deploy/setup-github-deploy.sh ghi:
#
#   restrict,command="<repo>/deploy/vm-deploy.sh CLOUD=1 PIPELINE=1 SERVER=1" ssh-ed25519 ... github-deploy <owner/repo>
#
# Tham số make nằm ở VM, GitHub không đổi được. Yêu cầu từ GitHub đến qua SSH_ORIGINAL_COMMAND, chỉ nhận:
#   check            Docker dùng được và đăng nhập Infisical được; không ghi gì
#   deploy <commit>  commit 40 ký tự hex phải nằm trên origin/master VÀ có lượt CI (ci.yml, push lên master) đạt; VM tự
#                    hỏi GitHub, không tin người gửi. Code về ĐÚNG commit đó, kéo .env gốc từ Infisical (environment
#                    prod, folder /, ghi đè bản trên VM), rồi `make up <tham số>`. Chỉ khi make up đạt mới ghi nhận là đã deploy
#                    (git config greenhouse.deployed). Commit cũ hơn bản đã deploy thành công thì bỏ qua, không lùi bản;
#                    lượt deploy hỏng không được ghi nhận, nên vẫn deploy được commit nằm giữa.
# Không nhận lệnh, file hay stdin nào khác. VM có file tracked sửa tay hoặc commit không có trên GitHub thì dừng, không ghi đè.
# Thông tin đăng nhập Infisical: ~/.config/greenhouse/infisical.env (machine identity Viewer, chmod 600).
set -euo pipefail

BRANCH=master
CI_WORKFLOW=ci.yml
INFISICAL_ENVIRONMENT=prod
ARG='^[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_.,/-]*$'
# Chỉ test đổi được: sshd không chuyển biến môi trường của client vào forced command (PermitUserEnvironment mặc định no).
GITHUB_API=${GREENHOUSE_GITHUB_API:-https://api.github.com}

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

# Hỏi GitHub (API công khai, không cần token vì repo public) xem commit có lượt CI push lên master đạt chưa.
require_ci_passed() {
  local sha=$1 url repo
  url=$(git config --get remote.origin.url)   # URL gốc, chưa qua insteadOf
  repo=${url#https://github.com/}
  repo=${repo#git@github.com:}
  repo=${repo%.git}
  [[ "$repo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || fail "origin ($url) không phải repo GitHub, không kiểm được CI"
  python3 - "$GITHUB_API" "$repo" "$CI_WORKFLOW" "$BRANCH" "$sha" <<'PY'
import json, sys, urllib.parse, urllib.request
api, repo, workflow, branch, sha = sys.argv[1:]
query = urllib.parse.urlencode({"head_sha": sha, "event": "push", "branch": branch, "status": "success", "per_page": 20})
request = urllib.request.Request(f"{api}/repos/{repo}/actions/workflows/{workflow}/runs?{query}",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "greenhouse-vm-deploy"})
try:
    with urllib.request.urlopen(request, timeout=20) as response:
        runs = json.load(response).get("workflow_runs") or []
except Exception as exc:  # mạng, 403 do giới hạn lượt gọi, JSON hỏng: đều không deploy
    sys.exit(f"deploy: không hỏi được GitHub kết quả CI của {sha[:7]} ({exc}); không deploy")
if not any(run.get("head_sha") == sha and run.get("event") == "push" and run.get("head_branch") == branch
           and run.get("conclusion") == "success" for run in runs):
    sys.exit(f"deploy: commit {sha[:7]} chưa có lượt CI ({workflow}, push lên {branch}) đạt; không deploy")
print(f"deploy: CI đạt cho {sha[:7]}")
PY
}

deploy() {
  local sha=$1 deployed before
  shift   # còn lại: tham số make của forced command
  [ -z "$(git status --porcelain --untracked-files=no)" ] ||
    fail "VM có file tracked đã sửa tay, không ghi đè (git status để xem); sửa trên GitHub rồi git restore trên VM"
  git fetch --quiet origin "$BRANCH"
  git merge-base --is-ancestor "$sha" "origin/$BRANCH" 2>/dev/null || fail "commit $sha không nằm trên origin/$BRANCH"
  [ -z "$(git rev-list "origin/$BRANCH..HEAD")" ] ||
    fail "VM có commit không có trên origin/$BRANCH (HEAD $(git rev-parse --short HEAD)); xử lý tay"

  deployed=$(git config --get greenhouse.deployed || true)
  if [ -n "$deployed" ] && [ "$sha" != "$deployed" ] && git merge-base --is-ancestor "$sha" "$deployed" 2>/dev/null; then
    echo "deploy: VM đã deploy thành công ${deployed:0:7}, mới hơn ${sha:0:7}; bỏ qua, không lùi bản"
    return 0
  fi
  require_ci_passed "$sha"

  before=$(git rev-parse --short HEAD)
  git checkout --quiet -B "$BRANCH" "$sha"
  [ "$(git rev-parse HEAD)" = "$sha" ] || fail "không đưa được code về ${sha:0:7}"
  echo "deploy: code $before -> ${sha:0:7}"
  # Chỉ .env gốc: Docker Compose chỉ đọc file này (services/ai/.env là tùy chọn và AI tắt trên VM). Năm file .env của
  # service chỉ dùng khi chạy npm/go trực tiếp, không cần trên VM; Infisical không có folder của chúng thì pull cũng lỗi.
  python3 scripts/infisical_env.py pull --env "$INFISICAL_ENVIRONMENT" --only root --force
  deployed=${deployed:0:7}
  make up "$@" || fail "make up lỗi ở ${sha:0:7}; chưa ghi nhận là đã deploy (bản đã ghi nhận: ${deployed:-chưa có})"
  git config greenhouse.deployed "$sha"
  echo "deploy: xong ${sha:0:7}"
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
      deploy "$sha" "$@"
      ;;
    *)
      fail "chỉ nhận 'check' hoặc 'deploy <commit 40 ký tự hex>'"
      ;;
  esac
}

main "$@"
