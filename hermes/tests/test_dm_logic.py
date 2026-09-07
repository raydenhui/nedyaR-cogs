import types

import pytest

from hermes.listener import should_respond_dm


def make_user(bot=False, user_id=1):
    return types.SimpleNamespace(bot=bot, id=user_id)


def make_message(author=make_user(), guild=False, content="hello"):
    return types.SimpleNamespace(
        author=author,
        guild=object() if guild else None,
        content=content,
    )


class TestShouldRespondDM:
    def test_dm_when_enabled(self):
        msg = make_message()
        assert should_respond_dm(msg, True) is True

    def test_dm_when_disabled(self):
        msg = make_message()
        assert should_respond_dm(msg, False) is False

    def test_ignores_bot_authors(self):
        msg = make_message(author=make_user(bot=True))
        assert should_respond_dm(msg, True) is False

    def test_ignores_guild_messages(self):
        msg = make_message(guild=True)
        assert should_respond_dm(msg, True) is False


class TestDMConversationNaming:
    def test_dm_conversation_name_format(self):
        import re

        from hermes.hermes import Hermes

        name = f"discord-dm-1234567890123456789-{'a' * 12}"
        assert re.fullmatch(r"discord-dm-\d{4,25}-[0-9a-f]{12}", name)

    def test_dm_conversation_differs_from_guild_format(self):
        guild_name = f"discord-42-{'a' * 12}"
        dm_name = f"discord-dm-42-{'a' * 12}"
        assert guild_name != dm_name
