"""Bounded in-memory media store for the Hermes Relay ``/relay/media`` plane."""

from __future__ import annotations

import re
import time
import urllib.parse
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Optional

MEDIA_MAX_BYTES = 25 * 1024 * 1024  # 25 MiB per item (matches Hermes RelayMediaClient)
MAX_TOTAL_BYTES = 100 * 1024 * 1024  # 100 MiB total cap inside Redbot container
DEFAULT_TTL_SECONDS = 3600.0

_MEDIA_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class MediaError(Exception):
    """Base error for invalid media uploads."""


class MediaTooLargeError(MediaError):
    """Raised when an upload exceeds ``max_bytes``."""


@dataclass(frozen=True)
class MediaItem:
    """Stored media payload served on ``GET /relay/media/{id}``."""

    id: str
    data: bytes
    content_type: str
    filename: str
    expires_at: float


class MediaStore:
    """FIFO + TTL bounded in-memory media store."""

    def __init__(
        self,
        *,
        max_bytes: int = MEDIA_MAX_BYTES,
        max_total_bytes: int = MAX_TOTAL_BYTES,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
    ) -> None:
        self.max_bytes = max_bytes
        self.max_total_bytes = max_total_bytes
        self.ttl_seconds = ttl_seconds
        self._items: OrderedDict[str, MediaItem] = OrderedDict()
        self._total_bytes = 0

    @property
    def total_bytes(self) -> int:
        return self._total_bytes

    def __len__(self) -> int:
        return len(self._items)

    def sweep_expired(self, now: Optional[float] = None) -> int:
        """Remove expired items and return the count evicted."""
        current = time.time() if now is None else now
        expired = [k for k, item in self._items.items() if item.expires_at <= current]
        for key in expired:
            self.delete(key)
        return len(expired)

    def put(
        self,
        data: bytes,
        content_type: str = "application/octet-stream",
        filename: str = "",
        *,
        now: Optional[float] = None,
    ) -> MediaItem:
        """Store ``data`` and return the created ``MediaItem``."""
        if not data:
            raise MediaError("Media payload must not be empty.")
        if len(data) > self.max_bytes:
            raise MediaTooLargeError(f"Media payload exceeds {self.max_bytes} bytes.")

        current = time.time() if now is None else now
        self.sweep_expired(now=current)

        while self._items and (self._total_bytes + len(data) > self.max_total_bytes):
            _, oldest = self._items.popitem(last=False)
            self._total_bytes -= len(oldest.data)

        media_id = uuid.uuid4().hex
        item = MediaItem(
            id=media_id,
            data=data,
            content_type=(content_type or "application/octet-stream").strip(),
            filename=filename[:255],
            expires_at=current + self.ttl_seconds,
        )
        self._items[media_id] = item
        self._total_bytes += len(data)
        return item

    def get(self, media_id: str, *, now: Optional[float] = None) -> Optional[MediaItem]:
        """Return a non-expired item by ID, or ``None`` if missing/expired."""
        current = time.time() if now is None else now
        self.sweep_expired(now=current)
        item = self._items.get(media_id)
        if item is None:
            return None
        if item.expires_at <= current:
            self.delete(media_id)
            return None
        return item

    def delete(self, media_id: str) -> bool:
        """Delete an item by ID if present."""
        item = self._items.pop(media_id, None)
        if item is None:
            return False
        self._total_bytes -= len(item.data)
        return True

    def clear(self) -> None:
        """Drop all stored items."""
        self._items.clear()
        self._total_bytes = 0


def extract_local_media_id(url: str) -> Optional[str]:
    """Extract ``media_id`` from a local ``/relay/media/<id>`` URL, rejecting traversal."""
    if not url:
        return None
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    decoded_path = urllib.parse.unquote(parsed.path).replace("\\", "/")
    segments = [seg for seg in decoded_path.split("/") if seg]
    if ".." in segments:
        return None
    if len(segments) >= 3 and segments[-3] == "relay" and segments[-2] == "media":
        candidate = segments[-1]
        if _MEDIA_ID_RE.match(candidate):
            return candidate
    return None
