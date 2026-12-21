#!/usr/bin/env bash
# Chuẩn bị VM một lần cho tự deploy, chạy bằng quyền SSH của chủ VM. deploy/setup-github-deploy.sh gửi qua SSH:
#
#   ssh user@vm 'bash -s' -- <repo-url> <thư-mục-trong-home> <nhánh> < deploy/vm-bootstrap.sh
#
# Cài nếu thiếu: git, make, python3, Docker Engine + Compose (repo apt của Docker), Infisical CLI (repo apt của Infisical);
# thêm user vào nhóm docker; clone repo nếu chưa có (đã có thì để nguyên, lần deploy sau tự cập nhật). Chỉ tự cài trên
# Ubuntu, cần sudo không hỏi mật khẩu (mặc định của user admin trên VM Azure). Chạy lại được.
# Dòng cuối in `REPO_DIR=<đường dẫn tuyệt đối>` cho setup ghi vào forced command.
set -euo pipefail

MIN_COMPOSE=2.24.4

fail() { echo "bootstrap: $*" >&2; exit 1; }
as_root() { if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo -n "$@"; fi; }
apt_get() { as_root env DEBIAN_FRONTEND=noninteractive apt-get -y -qq "$@"; }
need_ubuntu() {
  # shellcheck source=/dev/null
  . /etc/os-release
  [ "${ID:-}" = ubuntu ] || fail "chỉ tự cài trên Ubuntu; hãy cài tay $1"
}

install_docker() {
  need_ubuntu "Docker Engine + Compose >= $MIN_COMPOSE"
  echo "bootstrap: cài Docker Engine + Compose từ download.docker.com"
  apt_get update
  apt_get install ca-certificates curl
  as_root install -m 0755 -d /etc/apt/keyrings
  as_root curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  as_root chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc]" \
    "https://download.docker.com/linux/ubuntu ${UBUNTU_CODENAME:-$VERSION_CODENAME} stable" \
    | as_root tee /etc/apt/sources.list.d/docker.list >/dev/null
  apt_get update
  apt_get install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
}

install_infisical() {
  need_ubuntu "Infisical CLI (https://infisical.com/docs/cli/overview)"
  echo "bootstrap: cài Infisical CLI từ artifacts-cli.infisical.com"
  local setup
  setup=$(mktemp)
  curl -1sLf https://artifacts-cli.infisical.com/setup.deb.sh -o "$setup"
  as_root bash "$setup"
  rm -f "$setup"
  apt_get update
  apt_get install infisical
}

main() {
  exec </dev/null   # script đến qua stdin của ssh: không cho apt/git đọc nhầm phần còn lại
  [ "$#" -eq 3 ] || fail "dùng: vm-bootstrap.sh <repo-url> <thư-mục-trong-home> <nhánh>"
  local url=$1 dir="$HOME/$2" branch=$3
  local missing=()
  command -v git >/dev/null || missing+=(git)
  command -v make >/dev/null || missing+=(make)
  command -v python3 >/dev/null || missing+=(python3)
  command -v curl >/dev/null || missing+=(curl)
  if [ "${#missing[@]}" -gt 0 ] || ! docker compose version >/dev/null 2>&1 || ! command -v infisical >/dev/null; then
    [ "$(id -u)" -eq 0 ] || sudo -n true 2>/dev/null || fail "cần sudo không hỏi mật khẩu để cài phần còn thiếu"
  fi
  if [ "${#missing[@]}" -gt 0 ]; then
    echo "bootstrap: cài ${missing[*]}"
    apt_get update
    apt_get install "${missing[@]}"
  fi
  docker compose version >/dev/null 2>&1 || install_docker
  local version
  version=$(docker compose version --short | sed 's/^v//')
  [ "$(printf '%s\n%s\n' "$MIN_COMPOSE" "$version" | sort -V | head -1)" = "$MIN_COMPOSE" ] \
    || fail "Docker Compose $version cũ hơn $MIN_COMPOSE (overlay dùng !override); nâng cấp Docker trên VM"
  if ! id -nG | tr ' ' '\n' | grep -qx docker && getent group docker >/dev/null; then
    as_root usermod -aG docker "$(id -un)"   # có hiệu lực từ lần SSH sau
  fi
  command -v infisical >/dev/null || install_infisical

  if [ -d "$dir/.git" ]; then
    echo "bootstrap: đã có repo ở $dir, để nguyên"
  elif [ -e "$dir" ] && [ -n "$(ls -A "$dir")" ]; then
    fail "$dir đã có nhưng không phải repo git; không ghi đè"
  else
    echo "bootstrap: clone $url vào $dir"
    git clone --quiet --branch "$branch" "$url" "$dir"
  fi
  echo "REPO_DIR=$dir"
}

main "$@"
