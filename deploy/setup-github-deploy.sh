#!/usr/bin/env bash
# Cài tự deploy lên VM, một lần. Chạy trên máy dev ở gốc repo, không chạy trên VM:
#
#   deploy/setup-github-deploy.sh [-i ~/.ssh/<khóa-VM>.pem] azureuser@<IP-VM> [tham số make, mặc định CLOUD=1 PIPELINE=1 SERVER=1]
#
# -i: khóa SSH bạn dùng để vào VM (file .pem Azure cho tải lúc tạo VM). Bỏ trống thì ssh dùng khóa mặc định (~/.ssh/id_*).
#
# Dùng quyền SSH sẵn có của bạn để:
# 1. chuẩn bị VM (deploy/vm-bootstrap.sh): Docker, Infisical CLI, git/make; clone repo vào ~/Big-data;
# 2. lưu machine identity Infisical (role Viewer) vào ~/.config/greenhouse/infisical.env trên VM (chmod 600);
# 3. cài khóa SSH riêng cho GitHub dạng hạn chế: chỉ chạy được deploy/vm-deploy.sh với tham số make ở trên;
# 4. kiểm khóa mới: `check` phải đạt, lệnh khác phải bị từ chối;
# 5. đặt 4 secret VM_* của repo bằng `gh`.
# Thông tin Infisical lấy từ ~/.config/greenhouse/infisical.env trên máy này nếu có, không thì hỏi (secret gõ không hiện).
# Khóa riêng chỉ nằm trong thư mục tạm và bị xóa khi xong. Chạy lại được: khóa deploy cũ của repo được thay bằng khóa mới.
set -euo pipefail

fail() { echo "setup: $*" >&2; exit 1; }
usage="dùng: $0 [-i ~/.ssh/khoa.pem] user@ip-vm [CLOUD=... PIPELINE=1 SERVER=1]"
identity=()
if [ "${1:-}" = -i ]; then
  [ -n "${2:-}" ] || fail "$usage"
  [ -f "$2" ] || fail "không thấy file khóa $2"
  if [ "$(( 8#$(stat -c %a "$2") & 8#077 ))" -ne 0 ]; then
    chmod 600 "$2" && echo "Đã chmod 600 $2 (ssh từ chối khóa riêng mà người khác đọc được)"
  fi
  identity=(-i "$2" -o IdentitiesOnly=yes)
  shift 2
fi
[ "$#" -ge 1 ] || fail "$usage"
target=$1; shift
user=${target%@*}; host=${target#*@}
[ "$user" != "$target" ] && [ -n "$user" ] && [ -n "$host" ] || fail "đích phải có dạng user@ip, ví dụ azureuser@20.1.2.3"
[ "$#" -gt 0 ] || set -- CLOUD=1 PIPELINE=1 SERVER=1
for arg in "$@"; do
  [[ "$arg" =~ ^[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_.,/-]*$ ]] || fail "tham số make phải có dạng KEY=value: $arg"
done
make_args="$*"
dir=Big-data

cd "$(dirname "$0")/.."
command -v gh >/dev/null || fail "cần GitHub CLI (gh)"
gh auth status >/dev/null 2>&1 || fail "gh chưa đăng nhập: gh auth login"
repo=$(gh repo view --json nameWithOwner -q .nameWithOwner)
[[ "$repo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || fail "không đọc được tên repo từ gh"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
chmod 700 "$tmp"
ssh_mine() { ssh "${identity[@]}" -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 "$target" "$@"; }
ssh_deploy() {
  ssh -i "$tmp/key" -o IdentitiesOnly=yes -o BatchMode=yes -o UserKnownHostsFile="$tmp/known_hosts" \
    -o StrictHostKeyChecking=yes "$target" "$@"
}

echo "1/5 Thông tin Infisical (machine identity, role Viewer)"
creds=~/.config/greenhouse/infisical.env
declare -A inf=()
if [ -f "$creds" ]; then
  while IFS='=' read -r key value; do
    value=${value%%#*}; value=${value%"${value##*[![:space:]]}"}; value=${value#[\"\']}; value=${value%[\"\']}
    case "$key" in INFISICAL_*) inf[$key]=$value ;; esac
  done < <(grep -E '^\s*INFISICAL_[A-Z_]+=' "$creds" | sed 's/^\s*//')
  echo "   đọc từ $creds"
fi
[ -n "${inf[INFISICAL_PROJECT_ID]:-}" ] || read -rp "   Project ID: " 'inf[INFISICAL_PROJECT_ID]'
[ -n "${inf[INFISICAL_UNIVERSAL_AUTH_CLIENT_ID]:-}" ] || read -rp "   Client ID: " 'inf[INFISICAL_UNIVERSAL_AUTH_CLIENT_ID]'
if [ -z "${inf[INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET]:-}" ]; then
  read -rsp "   Client secret (không hiện): " 'inf[INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET]'; echo
fi
(
  umask 077
  for key in INFISICAL_PROJECT_ID INFISICAL_UNIVERSAL_AUTH_CLIENT_ID INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET INFISICAL_DOMAIN; do
    value=${inf[$key]:-}
    if [ -z "$value" ]; then
      [ "$key" = INFISICAL_DOMAIN ] || fail "thiếu $key"
      continue
    fi
    [[ "$value" =~ ^[A-Za-z0-9_.:/-]+$ ]] || fail "$key có ký tự lạ"
    printf '%s=%s\n' "$key" "$value"
  done > "$tmp/infisical.env"
)

echo "2/5 Chuẩn bị VM: Docker, Infisical CLI, clone repo (dùng quyền SSH của bạn)"
ssh-keyscan -T 10 -t ed25519 "$host" 2>/dev/null > "$tmp/known_hosts" || true
[ -s "$tmp/known_hosts" ] || fail "không lấy được host key của $host: VM chưa chạy hoặc NSG chưa mở cổng 22"
if ! ssh_mine true; then
  hint="thêm khóa công khai của bạn qua Azure Portal: VM → Reset password → Add SSH public key, user $user"
  pems=$(find ~/.ssh -maxdepth 1 -name '*.pem' 2>/dev/null | sort | head -3 | sed "s#^$HOME#~#" | tr '\n' ' ')
  if [ "${#identity[@]}" -eq 0 ] && [ -n "$pems" ]; then hint="chỉ khóa VM bằng -i, ví dụ: $0 -i ${pems%% *} $target"; fi
  fail "không SSH được vào $target (xem lỗi của ssh ở trên); $hint"
fi
# Host key GitHub sẽ tin (ssh-keyscan) phải trùng host key máy này đã biết cho VM, nếu đã biết.
known=$({ ssh-keygen -F "$host" -f "$HOME/.ssh/known_hosts" 2>/dev/null || true; } | awk '!/^#/ && $2 == "ssh-ed25519" {print $3}' | head -1)
scanned=$(awk '$2 == "ssh-ed25519" {print $3}' "$tmp/known_hosts" | head -1)
[ -z "$known" ] || [ "$known" = "$scanned" ] || fail "host key của $host khác với ~/.ssh/known_hosts; không đặt secret (VM tạo lại? thì ssh-keygen -R $host)"
ssh_mine 'bash -s' -- "https://github.com/$repo.git" "$dir" master < deploy/vm-bootstrap.sh | tee "$tmp/bootstrap.log" \
  || fail "chuẩn bị VM lỗi (xem dòng 'bootstrap:' ở trên)"
repo_dir=$(sed -n 's/^REPO_DIR=//p' "$tmp/bootstrap.log" | tail -1)
[[ "$repo_dir" =~ ^/[A-Za-z0-9_./-]+$ ]] || fail "VM không trả đường dẫn repo hợp lệ"

echo "3/5 Lưu thông tin Infisical lên VM (~/.config/greenhouse/infisical.env, 600)"
ssh_mine 'umask 077 && mkdir -p ~/.config/greenhouse && cat > ~/.config/greenhouse/infisical.env && chmod 600 ~/.config/greenhouse/infisical.env' \
  < "$tmp/infisical.env"

echo "4/5 Cài khóa deploy hạn chế cho GitHub"
ssh-keygen -q -t ed25519 -N '' -C "github-deploy $repo" -f "$tmp/key"
printf 'restrict,command="%s/deploy/vm-deploy.sh %s" %s\n' "$repo_dir" "$make_args" "$(cat "$tmp/key.pub")" > "$tmp/authorized_line"
# Bỏ khóa deploy cũ của repo này rồi thêm khóa mới; grep lỗi thật (khác "không còn dòng nào") thì không đụng file.
ssh_mine "umask 077 && mkdir -p ~/.ssh && f=~/.ssh/authorized_keys && touch \"\$f\" && { grep -vF ' github-deploy $repo' \"\$f\" || [ \$? -eq 1 ]; } > \"\$f.new\" && cat >> \"\$f.new\" && mv \"\$f.new\" \"\$f\"" \
  < "$tmp/authorized_line"
ssh_mine true || fail "sau khi sửa authorized_keys không còn SSH được bằng khóa của bạn; kiểm tra ~/.ssh/authorized_keys qua Azure Portal"

echo "5/5 Kiểm khóa mới, rồi đặt secret cho repo"
ssh_deploy check || fail "khóa deploy chạy check không đạt (xem lỗi phía trên)"
if ssh_deploy 'id' >/dev/null 2>&1; then fail "khóa deploy vẫn chạy được lệnh tùy ý; forced command chưa có hiệu lực"; fi
echo "   lệnh khác ngoài check/deploy bị từ chối: đúng"
put() { printf '%s' "$2" | gh secret set "$1" >/dev/null && echo "   secret $1"; }
put VM_HOST "$host"
put VM_USER "$user"
put VM_SSH_KEY "$(cat "$tmp/key")"
put VM_KNOWN_HOSTS "$(cat "$tmp/known_hosts")"

echo "Xong. Deploy chạy sau mỗi lần push lên master khi CI đạt; chạy ngay: gh workflow run deploy.yml"
echo "Đổi tham số make: chạy lại script này với tham số mới."
