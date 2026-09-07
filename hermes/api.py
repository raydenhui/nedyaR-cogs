import asyncio
import contextlib
import logging
from typing import Optional

import aiohttp

log = logging.getLogger("red.nedyar.hermes")

DEFAULT_TIMEOUT_SECONDS = 300


class HermesNotConfigured(Exception):
    """Raised when the API server URL or key has not been set up."""


class HermesAPIError(Exception):
    """Raised when the Hermes API server returns an error response."""


class HermesClient:
    """Minimal async client for the Hermes agent API server."""

    def __init__(self, url: str, key: str, timeout: int = DEFAULT_TIMEOUT_SECONDS):
        self.url = url.rstrip("/")
        self.key = key
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: Optional[aiohttp.ClientSession] = None
        self._lock = asyncio.Lock()

    async def _get_session(self) -> aiohttp.ClientSession:
        async with self._lock:
            if self._session is None or self._session.closed:
                self._session = aiohttp.ClientSession()
            return self._session

    async def close(self):
        async with self._lock:
            if self._session and not self._session.closed:
                await self._session.close()
            self._session = None

    async def request(self, method: str, path: str, **kwargs) -> dict:
        """Send an authenticated request to the API server and return the JSON response"""
        session = await self._get_session()
        headers = {
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        }
        async with session.request(
            method, f"{self.url}{path}", headers=headers, timeout=self.timeout, **kwargs
        ) as resp:
            if resp.status >= 400:
                detail = ""
                with contextlib.suppress(Exception):
                    data = await resp.json(content_type=None)
                    if isinstance(data, dict):
                        detail = data.get("detail") or data.get("message") or ""
                raise HermesAPIError(f"HTTP {resp.status}{': ' + str(detail) if detail else ''}")
            return await resp.json()

    async def health(self) -> dict:
        return await self.request("GET", "/health")

    async def responses(self, payload: dict) -> dict:
        return await self.request("POST", "/v1/responses", json=payload)


def extract_text(data: dict) -> str:
    """Extract the assistant's text from a /v1/responses API payload.

    Handles both the official output-item format (``output`` list of typed
    items) and a plain ``output_text`` convenience field.
    """
    if not isinstance(data, dict):
        return ""
    direct = data.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    parts = []
    for item in data.get("output", []) or []:
        if not isinstance(item, dict) or item.get("type") not in ("message", None):
            continue
        for content in item.get("content", []) or []:
            if not isinstance(content, dict):
                continue
            if content.get("type") in ("output_text", "text") and content.get("text"):
                parts.append(content["text"])
    return "\n".join(parts).strip()


def build_payload(text: str, conversation: str, model: str = "hermes-agent") -> dict:
    """Build the /v1/responses request payload"""
    return {
        "model": model,
        "input": text,
        "conversation": conversation,
        "store": True,
    }
