#!/usr/bin/env bash
# Tạo env còn thiếu từ *.example và sinh secret. Không ghi đè giá trị đã có, trừ JWT_SECRET
# rỗng/yếu (đổi JWT chỉ làm phiên đăng nhập cũ hết hạn). Không bao giờ in secret ra màn hình.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "=== Bootstrapping Greenhouse IoT & Big Data environment files ==="

MIN_JWT_SECRET_LENGTH=32
PLACEHOLDERS=" dev-secret-key-change-in-production your-secret-key-here-change-this-in-production your-secret-key secret changeme "

random_hex() {  # random_hex <bytes>
  od -An -tx1 -N"$1" /dev/urandom | tr -d ' \n'
}

env_value() {  # env_value <file> <key>: giá trị (rỗng nếu thiếu)
  [ -f "$1" ] || return 0
  grep -E "^$2=" "$1" | tail -n 1 | cut -d= -f2- || true
}

has_key() {
  [ -f "$1" ] && grep -qE "^$2=" "$1"
}

set_env_value() {  # set_env_value <file> <key> <value>: thay dòng key= hoặc thêm cuối file
  local file="$1" key="$2" value="$3" tmp
  tmp="$(mktemp "${file}.XXXXXX")"
  if has_key "$file" "$key"; then
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k {print k "=" v; next} {print}' "$file" > "$tmp"
  else
    cat "$file" > "$tmp"
    [ -z "$(tail -c1 "$file")" ] || echo >> "$tmp"
    echo "$key=$value" >> "$tmp"
  fi
  chmod --reference="$file" "$tmp" 2>/dev/null || chmod 600 "$tmp"
  mv "$tmp" "$file"
}

weak_jwt() {
  local value="$1" lower
  lower="$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]')"
  [ "${#value}" -lt "$MIN_JWT_SECRET_LENGTH" ] || [[ "$PLACEHOLDERS" == *" $lower "* ]]
}

CREATED=()
copy_if_missing() {
  local src="$1" dst="$2"
  if [ ! -f "$dst" ]; then
    echo "Creating $dst from $src"
    cp "$src" "$dst"
    chmod 600 "$dst"
    CREATED+=("$dst")
  else
    echo "Preserving existing $dst"
  fi
}

copy_if_missing ".env.example" ".env"
copy_if_missing "services/api-gateway/.env.example" "services/api-gateway/.env"
copy_if_missing "services/auth/.env.example" "services/auth/.env"
copy_if_missing "services/core-operations/.env.example" "services/core-operations/.env"
copy_if_missing "services/ai/.env.example" "services/ai/.env"
copy_if_missing "apps/web/.env.example" "apps/web/.env"

was_created() {
  local item
  for item in "${CREATED[@]}"; do [ "$item" = "$1" ] && return 0; done
  return 1
}

# JWT dùng chung: giữ secret mạnh sẵn có ở .env gốc, nếu không thì sinh mới.
JWT_SECRET_VALUE="$(env_value .env JWT_SECRET)"
if weak_jwt "$JWT_SECRET_VALUE"; then
  JWT_SECRET_VALUE="$(random_hex 32)"
fi
for target in ".env:JWT_SECRET" "services/auth/.env:JWT_SECRET" "services/api-gateway/.env:JWT_SECRET_KEY"; do
  file="${target%%:*}"
  key="${target##*:}"
  [ -f "$file" ] || continue
  current="$(env_value "$file" "$key")"
  if weak_jwt "$current"; then
    set_env_value "$file" "$key" "$JWT_SECRET_VALUE"
    echo "Set $key in $file (generated/shared secret, not printed)"
  fi
done

# MongoDB: chỉ sinh khi .env vừa được tạo. Volume cũ đã khởi tạo với mật khẩu cũ, nên không tự đổi.
MONGO_VALUE="$(env_value .env MONGO_PASSWORD)"
if [ -z "$MONGO_VALUE" ]; then
  if was_created ".env"; then
    set_env_value .env MONGO_PASSWORD "$(random_hex 24)"
    echo "Set MONGO_PASSWORD in .env (generated, not printed)"
  else
    echo "WARNING: MONGO_PASSWORD is empty in .env. If volume mongodb_data already exists, set it to"
    echo "         the password it was created with (old default: password); otherwise run:"
    echo "         echo \"MONGO_PASSWORD=\$(openssl rand -hex 24)\" >> .env"
  fi
elif [ "$MONGO_VALUE" = "password" ]; then
  echo "WARNING: MONGO_PASSWORD is the old default 'password'. Fine for a local volume; use a strong"
  echo "         value on a server with a fresh volume (openssl rand -hex 24)."
fi

# PostgreSQL (chỉ profile AI): như MongoDB, chỉ sinh khi .env vừa được tạo. Compose rơi về `postgres` nếu trống.
PG_VALUE="$(env_value .env POSTGRES_PASSWORD)"
if [ -z "$PG_VALUE" ]; then
  if was_created ".env"; then
    set_env_value .env POSTGRES_PASSWORD "$(random_hex 24)"
    echo "Set POSTGRES_PASSWORD in .env (generated, not printed)"
  else
    echo "WARNING: POSTGRES_PASSWORD is empty in .env; Compose falls back to 'postgres' (only used with AI=1)."
  fi
elif [ "$PG_VALUE" = "postgres" ]; then
  echo "WARNING: POSTGRES_PASSWORD is the default 'postgres'. Fine locally; use a strong value on a server."
fi

# Grafana (chỉ MONITORING=1): sinh khi trống. Grafana chỉ đọc mật khẩu này lúc volume grafana_data được tạo lần đầu.
if [ -z "$(env_value .env GRAFANA_ADMIN_PASSWORD)" ]; then
  set_env_value .env GRAFANA_ADMIN_PASSWORD "$(random_hex 24)"
  echo "Set GRAFANA_ADMIN_PASSWORD in .env (generated, not printed; user admin)"
fi

echo "=== Bootstrap completed successfully ==="
