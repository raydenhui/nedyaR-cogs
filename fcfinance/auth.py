from __future__ import annotations

import base64
import json
import time
import asyncio
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlencode

import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"


class SheetsAuthError(Exception):
    """Raised when Google Service Account authentication fails or is misconfigured."""


@dataclass(frozen=True)
class ServiceAccountCredentials:
    client_email: str
    private_key: str
    token_uri: str = DEFAULT_TOKEN_URI
    project_id: str = ""

    @classmethod
    def from_json(cls, raw_json: str) -> "ServiceAccountCredentials":
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise SheetsAuthError(f"Invalid JSON in service account key: {exc}") from exc

        if not isinstance(data, dict):
            raise SheetsAuthError("Service account key must be a JSON object.")

        client_email = str(data.get("client_email", "")).strip()
        private_key = str(data.get("private_key", "")).strip()
        token_uri = str(data.get("token_uri", "") or DEFAULT_TOKEN_URI).strip()
        project_id = str(data.get("project_id", "")).strip()

        if not client_email or "@" not in client_email:
            raise SheetsAuthError("Service account JSON is missing a valid 'client_email'.")
        if "BEGIN" not in private_key or "PRIVATE KEY" not in private_key:
            raise SheetsAuthError("Service account JSON is missing a valid PEM 'private_key'.")

        # Validate private key parses cleanly right away
        try:
            serialization.load_pem_private_key(private_key.encode("utf-8"), password=None)
        except Exception as exc:
            raise SheetsAuthError(f"Could not parse service account private key: {exc}") from exc

        return cls(
            client_email=client_email,
            private_key=private_key,
            token_uri=token_uri,
            project_id=project_id,
        )

    def to_json(self) -> str:
        return json.dumps(
            {
                "type": "service_account",
                "project_id": self.project_id,
                "client_email": self.client_email,
                "private_key": self.private_key,
                "token_uri": self.token_uri,
            }
        )


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def build_jwt_assertion(
    creds: ServiceAccountCredentials,
    scope: str = SHEETS_SCOPE,
    now: Optional[int] = None,
) -> str:
    """Create an RS256 signed JWT assertion for Google OAuth2 Service Account flow."""
    issued_at = int(now if now is not None else time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {
        "iss": creds.client_email,
        "scope": scope,
        "aud": creds.token_uri,
        "iat": issued_at,
        "exp": issued_at + 3600,
    }
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
    )

    try:
        key = serialization.load_pem_private_key(
            creds.private_key.encode("utf-8"),
            password=None,
        )
        signature = key.sign(
            signing_input.encode("ascii"),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except Exception as exc:
        raise SheetsAuthError(f"Failed to sign JWT assertion: {exc}") from exc

    return f"{signing_input}.{_b64url(signature)}"


class GoogleTokenProvider:
    """Caches and refreshes short-lived OAuth2 bearer tokens using Service Account JWT."""

    def __init__(
        self,
        credentials_json: Optional[str],
        scope: str = SHEETS_SCOPE,
        timeout_seconds: int = 20,
    ):
        self._creds: Optional[ServiceAccountCredentials] = (
            ServiceAccountCredentials.from_json(credentials_json)
            if credentials_json
            else None
        )
        self.scope = scope
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._access_token: Optional[str] = None
        self._expires_at: float = 0.0
        self._lock = asyncio.Lock()

    @property
    def is_configured(self) -> bool:
        return self._creds is not None

    @property
    def service_account_email(self) -> Optional[str]:
        return self._creds.client_email if self._creds else None

    async def get_token(
        self,
        session: aiohttp.ClientSession,
        now: Optional[float] = None,
    ) -> str:
        async with self._lock:
            if self._creds is None:
                raise SheetsAuthError(
                    "Google Service Account is not configured. Ask the bot owner to run "
                    "`[p]fcfinance setup serviceaccount`."
                )

            current = now if now is not None else time.time()
            if self._access_token and current < (self._expires_at - 60):
                return self._access_token

            assertion = build_jwt_assertion(self._creds, scope=self.scope, now=int(current))
            body = urlencode(
                {
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                }
            )
            headers = {"Content-Type": "application/x-www-form-urlencoded"}

            async with session.request(
                "POST",
                self._creds.token_uri,
                data=body,
                headers=headers,
                timeout=self._timeout,
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status >= 400:
                    msg = (
                        data.get("error_description")
                        or data.get("error")
                        or f"HTTP {resp.status}"
                    )
                    raise SheetsAuthError(f"Google OAuth token request failed: {msg}")
                token = data.get("access_token")
                if not token:
                    raise SheetsAuthError("Google OAuth response did not include access_token.")
                expires_in = int(data.get("expires_in", 3600))
                self._access_token = str(token)
                self._expires_at = current + expires_in
                return self._access_token
