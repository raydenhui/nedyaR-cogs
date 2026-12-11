"""Unit tests for Hermes Relay protocol helpers and Discord formatting."""

import pytest

from hermes.protocol import (
    CONTRACT_VERSION,
    DISCORD_MAX_MESSAGE_LENGTH,
    SUPPORTED_OPS,
    build_discord_descriptor,
    classify_attachment_kind,
    decode_prompt_token,
    encode_frame,
    encode_prompt_token,
    extract_chat_id_from_session_key,
    parse_ndjson_chunk,
    parse_typed_command,
    split_discord_message,
)


class TestDescriptorAndFraming:
    def test_discord_descriptor_shape(self):
        desc = build_discord_descriptor()
        assert desc["contract_version"] == CONTRACT_VERSION
        assert desc["platform"] == "discord"
        assert desc["max_message_length"] == DISCORD_MAX_MESSAGE_LENGTH
        assert desc["supports_edit"] is True
        assert desc["supports_threads"] is True
        assert desc["markdown_dialect"] == "discord"
        assert desc["len_unit"] == "chars"
        assert set(SUPPORTED_OPS).issubset(set(desc["supported_ops"]))

    def test_ndjson_chunk_parsing(self):
        line1 = encode_frame({"type": "hello", "platform": "discord"})
        line2 = encode_frame({"type": "going_idle"})
        combined = line1 + line2[:-4]
        frames, rem = parse_ndjson_chunk("", combined)
        assert frames == [{"type": "hello", "platform": "discord"}]
        assert rem == line2[:-4]

        frames2, rem2 = parse_ndjson_chunk(rem, line2[-4:])
        assert frames2 == [{"type": "going_idle"}]
        assert rem2 == ""

    def test_ndjson_ignores_malformed_lines(self):
        frames, rem = parse_ndjson_chunk("", 'not-json\n{"type":"ok"}\n[1,2]\n')
        assert frames == [{"type": "ok"}]
        assert rem == ""


class TestPromptCodec:
    def test_roundtrip(self):
        token = encode_prompt_token("abc123.deadbeef", "once")
        assert token == "hp1:abc123.deadbeef:once"
        assert decode_prompt_token(token) == ("abc123.deadbeef", "once")

    def test_rejects_foreign_and_invalid_tokens(self):
        assert decode_prompt_token("other:1:2") is None
        assert decode_prompt_token("hp1:onlytwo") is None
        assert decode_prompt_token("hp1:bad space:once") is None
        assert decode_prompt_token("hp1:" + ("a" * 31) + ":" + ("b" * 31)) is None
        with pytest.raises(ValueError):
            encode_prompt_token("bad space", "once")


class TestAttachmentAndCommandParsing:
    @pytest.mark.parametrize(
        ("mime", "filename", "expected"),
        [
            ("image/png", "photo.png", "image"),
            ("audio/ogg; codecs=opus", "voice.ogg", "audio"),
            ("video/mp4", "clip.mp4", "video"),
            ("application/pdf", "notes.pdf", "document"),
            (None, "photo.jpg", "image"),
            (None, "unknown.xyz123", "document"),
        ],
    )
    def test_classify_attachment_kind(self, mime, filename, expected):
        assert classify_attachment_kind(mime, filename) == expected

    def test_parse_typed_command(self):
        assert parse_typed_command("/status") == ("status", "")
        assert parse_typed_command("  /model  claude-sonnet  ") == ("model", "claude-sonnet")
        assert parse_typed_command("/branch my title") == ("branch", "my title")
        assert parse_typed_command("//not-a-command") is None
        assert parse_typed_command("/123") is None
        assert parse_typed_command("hello world") is None

    def test_extract_chat_id_from_session_key(self):
        assert extract_chat_id_from_session_key("agent:main:discord:group:111:222") == "111"
        assert extract_chat_id_from_session_key("agent:main:discord:thread:333:333") == "333"
        assert extract_chat_id_from_session_key("agent:main:discord:dm:444") == "444"
        assert extract_chat_id_from_session_key("short") == ""


class TestSplitDiscordMessage:
    def test_short_text_unchanged(self):
        assert split_discord_message("hello", limit=2000) == ["hello"]
        assert split_discord_message("", limit=2000) == [""]

    def test_splits_long_paragraphs_within_limit(self):
        text = ("Alpha paragraph.\n\n" * 180).strip()
        chunks = split_discord_message(text, limit=200)
        assert len(chunks) > 1
        assert all(len(c) <= 200 for c in chunks)
        assert "Alpha paragraph." in chunks[0]

    def test_preserves_code_fences_across_split(self):
        lines = ["```python"] + [f"    line_{i} = {i}" for i in range(40)] + ["```"]
        text = "\n".join(lines)
        chunks = split_discord_message(text, limit=220)
        assert len(chunks) > 1
        for chunk in chunks:
            assert len(chunk) <= 220
            # Every chunk must have balanced triple-backtick fences.
            assert chunk.count("```") % 2 == 0
        assert chunks[0].endswith("\n```")
        assert chunks[1].startswith("```python\n")
        assert "    line_" in chunks[1]

    def test_hard_splits_long_unbroken_line(self):
        text = "x" * 4500
        chunks = split_discord_message(text, limit=2000)
        assert [len(c) for c in chunks] == [2000, 2000, 500]
        assert "".join(chunks) == text
