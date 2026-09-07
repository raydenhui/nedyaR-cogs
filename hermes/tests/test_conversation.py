import re

import pytest

from hermes.api import HermesAPIError, HermesClient


def conversation_name_matches(name: str) -> bool:
    return bool(re.fullmatch(r"discord-\d{4,25}-[0-9a-f]{12}", name))


def make_conversation_name(guild_id: int, nonce: str) -> str:
    return f"discord-{guild_id}-{nonce[:12]}"


class TestConversationNaming:
    def test_format(self):
        name = make_conversation_name(1234567890123456789, "abcdefabcdef")
        assert conversation_name_matches(name)

    def test_guild_id_is_included(self):
        name = make_conversation_name(42, "abcdefabcdef")
        assert name.startswith("discord-42-")

    def test_nonce_is_truncated_to_12_chars(self):
        name = make_conversation_name(42, "a" * 32)
        assert name == "discord-42-aaaaaaaaaaaa"


class TestClientUrlHandling:
    def test_trailing_slash_stripped(self):
        client = HermesClient("http://127.0.0.1:8642/", "key")
        assert client.url == "http://127.0.0.1:8642"

    def test_no_trailing_slash_unchanged(self):
        client = HermesClient("http://127.0.0.1:8642", "key")
        assert client.url == "http://127.0.0.1:8642"

    def test_multiple_trailing_slashes_stripped(self):
        client = HermesClient("http://127.0.0.1:8642//", "key")
        assert client.url == "http://127.0.0.1:8642"


class TestErrorFormatting:
    def test_api_error_includes_status(self):
        err = HermesAPIError("HTTP 404")
        assert "404" in str(err)

    def test_api_error_includes_detail(self):
        err = HermesAPIError("HTTP 400: unknown model")
        assert "unknown model" in str(err)
