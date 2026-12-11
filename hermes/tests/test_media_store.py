"""Unit tests for the bounded in-memory Relay media store."""

import pytest

from hermes.media_store import (
    MEDIA_MAX_BYTES,
    MediaError,
    MediaStore,
    MediaTooLargeError,
    extract_local_media_id,
)


class TestMediaStore:
    def test_put_and_get_roundtrip(self):
        store = MediaStore(ttl_seconds=60.0)
        item = store.put(b"hello-png", "image/png", "test.png", now=100.0)
        assert item.content_type == "image/png"
        assert item.filename == "test.png"
        assert store.total_bytes == 9
        fetched = store.get(item.id, now=159.0)
        assert fetched is not None
        assert fetched.data == b"hello-png"

    def test_rejects_empty_and_oversize_payloads(self):
        store = MediaStore(max_bytes=10)
        with pytest.raises(MediaError):
            store.put(b"", "text/plain")
        with pytest.raises(MediaTooLargeError):
            store.put(b"x" * 11, "text/plain")
        assert MEDIA_MAX_BYTES == 25 * 1024 * 1024

    def test_expires_items_after_ttl(self):
        store = MediaStore(ttl_seconds=10.0)
        item = store.put(b"abc", "text/plain", now=100.0)
        assert store.get(item.id, now=110.0) is None
        assert store.total_bytes == 0
        assert len(store) == 0

    def test_fifo_eviction_respects_total_cap(self):
        store = MediaStore(max_bytes=10, max_total_bytes=12, ttl_seconds=3600.0)
        a = store.put(b"a" * 5, "text/plain", now=1.0)
        b = store.put(b"b" * 5, "text/plain", now=2.0)
        c = store.put(b"c" * 5, "text/plain", now=3.0)
        assert store.get(a.id, now=4.0) is None
        assert store.get(b.id, now=4.0) is not None
        assert store.get(c.id, now=4.0) is not None
        assert store.total_bytes == 10


class TestExtractLocalMediaId:
    def test_extracts_valid_id(self):
        assert extract_local_media_id("http://127.0.0.1:42356/relay/media/abcd1234efgh") == "abcd1234efgh"
        assert extract_local_media_id("/relay/media/m_12345678") == "m_12345678"

    def test_rejects_traversal_and_unrelated_paths(self):
        assert extract_local_media_id("http://127.0.0.1:42356/relay/media/../secret") is None
        assert extract_local_media_id("http://127.0.0.1:42356/relay/media/%2e%2e/secret") is None
        assert extract_local_media_id("https://cdn.discordapp.com/attachments/1/2/a.png") is None
        assert extract_local_media_id("") is None
