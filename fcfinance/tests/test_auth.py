import base64
import json

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from fcfinance.auth import (
    GoogleTokenProvider,
    ServiceAccountCredentials,
    SheetsAuthError,
    build_jwt_assertion,
)


def _generate_sa_json(client_email: str = "bot@test-project.iam.gserviceaccount.com") -> tuple[str, rsa.RSAPrivateKey]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    payload = json.dumps(
        {
            "type": "service_account",
            "project_id": "test-project",
            "client_email": client_email,
            "private_key": pem,
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )
    return payload, private_key


class FakeResponse:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self._payload = payload

    async def json(self, content_type=None):
        return self._payload


class FakeContext:
    def __init__(self, response: FakeResponse):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, *args):
        return False


class FakeSession:
    def __init__(self, responses: list[FakeResponse]):
        self._responses = list(responses)
        self.requests = []

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        return FakeContext(self._responses.pop(0))


def test_service_account_from_json_validates_fields():
    with pytest.raises(SheetsAuthError):
        ServiceAccountCredentials.from_json("not json")
    with pytest.raises(SheetsAuthError):
        ServiceAccountCredentials.from_json(json.dumps({"client_email": "bad"}))

    raw, _ = _generate_sa_json()
    creds = ServiceAccountCredentials.from_json(raw)
    assert creds.client_email == "bot@test-project.iam.gserviceaccount.com"


def test_build_jwt_assertion_signature_verifies_with_public_key():
    raw, private_key = _generate_sa_json()
    creds = ServiceAccountCredentials.from_json(raw)
    jwt_token = build_jwt_assertion(creds, now=1_700_000_000)

    header_b64, payload_b64, sig_b64 = jwt_token.split(".")
    pad = lambda s: s + "=" * (-len(s) % 4)
    header = json.loads(base64.urlsafe_b64decode(pad(header_b64)))
    payload = json.loads(base64.urlsafe_b64decode(pad(payload_b64)))

    assert header == {"alg": "RS256", "typ": "JWT"}
    assert payload["iss"] == creds.client_email
    assert payload["iat"] == 1_700_000_000
    assert payload["exp"] == 1_700_003_600

    sig = base64.urlsafe_b64decode(pad(sig_b64))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    private_key.public_key().verify(sig, signing_input, padding.PKCS1v15(), hashes.SHA256())


@pytest.mark.asyncio
async def test_token_provider_caches_and_refreshes_near_expiry():
    raw, _ = _generate_sa_json()
    provider = GoogleTokenProvider(raw)
    session = FakeSession(
        [
            FakeResponse(200, {"access_token": "tok-1", "expires_in": 3600}),
            FakeResponse(200, {"access_token": "tok-2", "expires_in": 3600}),
        ]
    )

    t1 = await provider.get_token(session, now=1000.0)
    t2 = await provider.get_token(session, now=2000.0)  # cached
    t3 = await provider.get_token(session, now=4550.0)  # within 60s expiry margin -> refresh

    assert t1 == "tok-1"
    assert t2 == "tok-1"
    assert t3 == "tok-2"
    assert len(session.requests) == 2


@pytest.mark.asyncio
async def test_token_provider_raises_on_oauth_error():
    raw, _ = _generate_sa_json()
    provider = GoogleTokenProvider(raw)
    session = FakeSession([FakeResponse(400, {"error": "invalid_grant", "error_description": "Bad JWT"})])

    with pytest.raises(SheetsAuthError, match="Bad JWT"):
        await provider.get_token(session, now=1000.0)
