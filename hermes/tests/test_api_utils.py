import pytest

from hermes.api import build_payload, extract_text


class TestExtractText:
    def test_official_output_format(self):
        data = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "Hello there!"}],
                }
            ]
        }
        assert extract_text(data) == "Hello there!"

    def test_multiple_message_items_are_joined(self):
        data = {
            "output": [
                {"type": "message", "content": [{"type": "output_text", "text": "one"}]},
                {"type": "message", "content": [{"type": "output_text", "text": "two"}]},
            ]
        }
        assert extract_text(data) == "one\ntwo"

    def test_multiple_content_parts_are_joined(self):
        data = {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {"type": "output_text", "text": "part one"},
                        {"type": "output_text", "text": "part two"},
                    ],
                }
            ]
        }
        assert extract_text(data) == "part one\npart two"

    def test_plain_text_content_type(self):
        data = {"output": [{"type": "message", "content": [{"type": "text", "text": "hi"}]}]}
        assert extract_text(data) == "hi"

    def test_output_text_shortcut_field(self):
        data = {"output_text": "shortcut"}
        assert extract_text(data) == "shortcut"

    def test_skips_non_message_items(self):
        data = {
            "output": [
                {"type": "reasoning", "summary": []},
                {"type": "function_call", "name": "tool", "arguments": "{}"},
                {"type": "message", "content": [{"type": "output_text", "text": "real text"}]},
            ]
        }
        assert extract_text(data) == "real text"

    def test_empty_output(self):
        assert extract_text({"output": []}) == ""

    def test_missing_output(self):
        assert extract_text({}) == ""

    def test_none_input(self):
        assert extract_text(None) == ""

    def test_non_dict_input(self):
        assert extract_text("just a string") == ""

    def test_whitespace_only_text_is_stripped(self):
        data = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "  \n  "}]}]}
        assert extract_text(data) == ""

    def test_null_text_entries_ignored(self):
        data = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": None}, {"type": "output_text", "text": "kept"}],
                }
            ]
        }
        assert extract_text(data) == "kept"

    def test_malformed_items_ignored(self):
        data = {
            "output": [
                "not a dict",
                {"content": "not a list"},
                {"type": "message", "content": ["not a dict", {"type": "output_text", "text": "ok"}]},
            ]
        }
        assert extract_text(data) == "ok"


class TestBuildPayload:
    def test_payload_fields(self):
        payload = build_payload("hello", "discord-123-abc")
        assert payload == {
            "model": "hermes-agent",
            "input": "hello",
            "conversation": "discord-123-abc",
            "store": True,
        }

    def test_custom_model(self):
        payload = build_payload("hello", "conv", model="custom-model")
        assert payload["model"] == "custom-model"
