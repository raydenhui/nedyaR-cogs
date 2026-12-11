"""Unit tests for Hermes Relay HMAC-SHA256 bearer authentication."""

import base64

from hermes.auth import (
    generate_secret,
    make_upgrade_token,
    sign_payload,
    verify_bearer,
)


class TestBearerAuth:
    def test_valid_token_roundtrip(self):
        secret = "s" * 64
        token = make_upgrade_token("gw-1", secret, ttl_seconds=300, now=1000)
        res = verify_bearer(f"Bearer {token}", secret, expected_gateway_id="gw-1", now=1050)
        assert res.ok is True
        assert res.reason == "ok"
        assert res.gateway_id == "gw-1"

    def test_token_with_zero_ttl_never_expires(self):
        secret = "my-secret"
        token = make_upgrade_token("gw-forever", secret, ttl_seconds=0, now=1000)
        res = verify_bearer(f"Bearer {token}", secret, now=9999999999)
        assert res.ok is True
        assert res.gateway_id == "gw-forever"

    def test_expired_token_returns_expired_reason(self):
        secret = "my-secret"
        token = make_upgrade_token("gw-1", secret, ttl_seconds=60, now=1000)
        res = verify_bearer(f"Bearer {token}", secret, now=1061)
        assert res.ok is False
        assert res.reason == "expired"
        assert res.gateway_id == "gw-1"

    def test_invalid_signature_with_old_timestamp_returns_unauthorized(self):
        secret = "my-secret"
        token = make_upgrade_token("gw-1", "wrong-secret", ttl_seconds=60, now=1000)
        res = verify_bearer(f"Bearer {token}", secret, now=5000)
        assert res.ok is False
        assert res.reason == "unauthorized"

    def test_gateway_id_mismatch_rejected(self):
        secret = "my-secret"
        token = make_upgrade_token("gw-other", secret, ttl_seconds=300, now=1000)
        res = verify_bearer(f"Bearer {token}", secret, expected_gateway_id="gw-expected", now=1010)
        assert res.ok is False
        assert res.reason == "unauthorized"

    def test_unpadded_token_padding_depends_on_token_length(self):
        # Craft a token whose base64url length is not divisible by 4 when "Bearer " is added.
        secret = "abc"
        for gw in ("a", "ab", "abc", "abcd", "abcde"):
            token = make_upgrade_token(gw, secret, ttl_seconds=300, now=1000)
            res = verify_bearer(f"Bearer {token}", secret, now=1000)
            assert res.ok is True, f"Failed for gateway_id={gw!r} len(token)={len(token)}"

    def test_missing_bearer_prefix_or_secret_fails(self):
        secret = "secret"
        token = make_upgrade_token("gw", secret, now=1000)
        assert verify_bearer(token, secret, now=1000).ok is False
        assert verify_bearer(None, secret, now=1000).ok is False
        assert verify_bearer(f"Bearer {token}", "", now=1000).ok is False
        assert verify_bearer(f"Bearer {token}", None, now=1000).ok is False

    def test_malformed_token_segments_rejected(self):
        bad = base64.urlsafe_b64encode(b"only:two").decode().rstrip("=")
        assert verify_bearer(f"Bearer {bad}", "secret").ok is False
        assert verify_bearer("Bearer !!!not-b64!!!", "secret").ok is False
        bad_exp = base64.urlsafe_b64encode(b"gw:notint:sig").decode().rstrip("=")
        assert verify_bearer(f"Bearer {bad_exp}", "secret").ok is False

    def test_sign_payload_and_generate_secret(self):
        sig = sign_payload("gw-1:1000", "secret")
        assert len(sig) == 64
        generated = generate_secret()
        assert len(generated) == 64
        assert generated != generate_secret()
