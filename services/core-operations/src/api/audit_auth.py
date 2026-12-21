"""Xác thực danh tính và vai trò ở core cho Audit Log (không tin header tự khai).

Thứ tự xác thực:
1. Nếu `CORE_GATEWAY_SECRET` được cấu hình và request có `X-Gateway-Auth-Secret` khớp (so sánh hằng thời gian),
   chấp nhận `X-Auth-User-ID` và `X-Auth-User-Role` do gateway gắn.
2. Nếu request có `Authorization: Bearer <access_jwt>` và `JWT_SECRET` được cấu hình, tự xác minh chữ ký
   HS256, `type == "access"`, `exp`, `nbf`, `sub`/`user_id` và `role` bằng thư viện chuẩn Python.
3. Mọi trường hợp khác (header giả mạo không qua kênh xác thực) đều trả `None`.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from typing import FrozenSet, Mapping, Optional

DEFAULT_AUDIT_ROLES: FrozenSet[str] = frozenset({"admin", "manager"})
HEADER_USER_ID = "x-auth-user-id"
HEADER_USER_ROLE = "x-auth-user-role"
HEADER_GATEWAY_SECRET = "x-gateway-auth-secret"


@dataclass(frozen=True)
class VerifiedIdentity:
    user_id: str
    role: str
    via: str  # "gateway_secret" | "jwt"


def allowed_audit_roles(env: Optional[Mapping[str, str]] = None) -> FrozenSet[str]:
    source = os.environ if env is None else env
    raw = source.get("CORE_WRITE_ROLES", "")
    roles = frozenset(part.strip() for part in str(raw).split(",") if part.strip())
    return roles or DEFAULT_AUDIT_ROLES


def _b64url_decode(segment: str) -> bytes:
    padded = segment + "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def verify_hs256_access_jwt(token: str, secret: str, now_ts: Optional[float] = None) -> Optional[VerifiedIdentity]:
    """Xác minh access JWT HS256 do auth/gateway cấp (không thêm dependency ngoài stdlib)."""
    if not token or not secret:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        signature = _b64url_decode(sig_b64)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        return None
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(expected_sig, signature):
        return None
    if not isinstance(payload, dict) or payload.get("type") != "access":
        return None

    now = time.time() if now_ts is None else now_ts
    exp = payload.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)) or now >= float(exp):
        return None
    nbf = payload.get("nbf")
    if nbf is not None:
        if isinstance(nbf, bool) or not isinstance(nbf, (int, float)) or now < float(nbf):
            return None

    user_id = payload.get("sub") or payload.get("user_id")
    role = payload.get("role")
    if not isinstance(user_id, str) or not user_id.strip():
        return None
    if not isinstance(role, str) or not role.strip():
        return None
    return VerifiedIdentity(user_id=user_id.strip(), role=role.strip(), via="jwt")


def extract_verified_identity(
    headers: Mapping[str, str],
    env: Optional[Mapping[str, str]] = None,
    now_ts: Optional[float] = None,
) -> Optional[VerifiedIdentity]:
    """Lấy danh tính tin cậy từ header request; từ chối header giả mạo chưa được xác thực."""
    source = os.environ if env is None else env
    lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items()}

    gw_secret = (source.get("CORE_GATEWAY_SECRET") or "").strip()
    if gw_secret:
        provided_gw = lowered.get(HEADER_GATEWAY_SECRET, "")
        if provided_gw and hmac.compare_digest(
            hashlib.sha256(gw_secret.encode("utf-8")).digest(),
            hashlib.sha256(provided_gw.encode("utf-8")).digest(),
        ):
            user_id = lowered.get(HEADER_USER_ID, "").strip()
            role = lowered.get(HEADER_USER_ROLE, "").strip()
            if user_id and role:
                return VerifiedIdentity(user_id=user_id, role=role, via="gateway_secret")
            return None

    auth_header = lowered.get("authorization", "")
    jwt_secret = (source.get("JWT_SECRET") or "").strip()
    if jwt_secret and auth_header.startswith("Bearer "):
        token = auth_header[len("Bearer "):].strip()
        return verify_hs256_access_jwt(token, jwt_secret, now_ts=now_ts)

    return None
