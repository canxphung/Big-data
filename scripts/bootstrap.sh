#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

echo "=== Bootstrapping Greenhouse IoT & Big Data environment files ==="

copy_if_missing() {
  local src="$1"
  local dst="$2"
  if [ ! -f "$dst" ]; then
    echo "Creating $dst from $src"
    cp "$src" "$dst"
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

echo "=== Bootstrap completed successfully ==="
