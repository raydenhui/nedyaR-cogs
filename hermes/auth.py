"""HMAC-SHA256 bearer authentication for the Hermes Relay connector.

Wire format matches ``gateway/relay/auth.py`` in Hermes Agent:
``Authorization: Bearer base64url(f"{gateway_id}:{exp}:{sig}")``
where ``sig = HMAC_SHA256(f"{gateway_id}:{exp}", secret).hexdigest()``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from typing import Optional

_DEFAULT_TOKEN_TTL_SECONDS = 300


@dataclass(frozen=True)
class AuthResult:
    """Outcome of verifying a Relay bearer token."""

    ok: bool
    reason: str
    gateway_id: Optional[str] = None


def generate_secret() -> str:
    """Generate a fresh 256-bit hex secret for Relay authentication."""
    return secrets.token_hex(32)


def sign_payload(payload: str, secret: str) -> str:
    """Compute the lowercase hex HMAC-SHA256 digest matching Hermes Relay."""
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def make_upgrade_token(
    gateway_id: str,
    secret: str,
    ttl_seconds: int = _DEFAULT_TOKEN_TTL_SECONDS,
    now: Optional[float] = None,
) -> str:
    """Mint an unpadded base64url Relay bearer token."""
    current = int(time.time() if now is None else now)
    exp = current + ttl_seconds if ttl_seconds > 0 else 0
    signed = f"{gateway_id}:{exp}"
    raw = f"{signed}:{sign_payload(signed, secret)}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def verify_bearer(
    auth_header: Optional[str],
    expected_secret: Optional[str],
    expected_gateway_id: Optional[str] = None,
    now: Optional[float] = None,
) -> AuthResult:
    """Verify an ``Authorization: Bearer <token>`` header against the configured secret.

    Returns ``reason="expired"`` only when the HMAC signature and gateway ID are valid
    and the token's ``exp`` timestamp has elapsed, so Hermes treats token expiry as
    reconnectable rather than a revoked credential.
    """
    if not expected_secret or not auth_header:
        return AuthResult(ok=False, reason="unauthorized")
    if not auth_header.startswith("Bearer "):
        return AuthResult(ok=False, reason="unauthorized")

    token_b64 = auth_header[len("Bearer ") :].strip()
    if not token_b64:
        return AuthResult(ok=False, reason="unauthorized")

    # Pad based on token_b64 length, never the full Authorization header length.
    padded = token_b64 + ("=" * (-len(token_b64) % 4))
    try:
        raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        decoded = raw_bytes.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return AuthResult(ok=False, reason="unauthorized")

    parts = decoded.rsplit(":", 2)
    if len(parts) != 3:
        return AuthResult(ok=False, reason="unauthorized")
    gateway_id, exp_str, sig = parts
    if not gateway_id or not exp_str or not sig:
        return AuthResult(ok=False, reason="unauthorized")

    try:
        exp = int(exp_str)
    except ValueError:
        return AuthResult(ok=False, reason="unauthorized")

    if expected_gateway_id and not hmac.compare_digest(gateway_id, expected_gateway_id):
        return AuthResult(ok=False, reason="unauthorized")

    expected_sig = sign_payload(f"{gateway_id}:{exp_str}", expected_secret)
    if not hmac.compare_digest(expected_sig, sig):
        return AuthResult(ok=False, reason="unauthorized")

    current = time.time() if now is None else now
    if exp > 0 and exp < current:
        return AuthResult(ok=False, reason="expired", gateway_id=gateway_id)

    return AuthResult(ok=True, reason="ok", gateway_id=gateway_id)
