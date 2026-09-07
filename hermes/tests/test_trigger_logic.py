import types

import discord
import pytest

from hermes.listener import clean_bot_mentions, should_respond


def make_user(bot=False, user_id=1):
    return types.SimpleNamespace(bot=bot, id=user_id)


def make_message(
    author=make_user(),
    guild=True,
    channel_id=100,
    content="hello",
    mentions=None,
    reference=None,
):
    return types.SimpleNamespace(
        author=author,
        guild=object() if guild else None,
        channel=types.SimpleNamespace(id=channel_id),
        content=content,
        mentions=mentions or [],
        reference=reference,
    )


def make_bot(bot_user_id=999):
    bot_user = types.SimpleNamespace(id=bot_user_id)
    return types.SimpleNamespace(user=bot_user)


class TestCleanBotMentions:
    def test_strips_plain_mention(self):
        assert clean_bot_mentions("<@999> hi", 999) == "hi"

    def test_strips_nickname_mention(self):
        assert clean_bot_mentions("<@!999> hi", 999) == "hi"

    def test_strips_mention_after_text(self):
        assert clean_bot_mentions("hi <@999>", 999) == "hi"

    def test_strips_multiple_mentions(self):
        assert clean_bot_mentions("<@999> <@!999> hi", 999) == "hi"

    def test_other_mentions_kept(self):
        assert clean_bot_mentions("<@111> hi", 999) == "<@111> hi"

    def test_no_mentions_unchanged(self):
        assert clean_bot_mentions("just text", 999) == "just text"

    def test_mention_only_becomes_empty(self):
        assert clean_bot_mentions("<@999>   ", 999) == ""


class TestShouldRespond:
    def test_basic_all_mode(self):
        msg = make_message()
        assert should_respond(msg, make_bot(), 100, True, "all") is True

    def test_ignores_bot_authors(self):
        msg = make_message(author=make_user(bot=True))
        assert should_respond(msg, make_bot(), 100, True, "all") is False

    def test_ignores_dm_messages(self):
        msg = make_message(guild=False)
        assert should_respond(msg, make_bot(), 100, True, "all") is False

    def test_ignores_other_channels(self):
        msg = make_message(channel_id=200)
        assert should_respond(msg, make_bot(), 100, True, "all") is False

    def test_ignores_when_disabled(self):
        msg = make_message()
        assert should_respond(msg, make_bot(), 100, False, "all") is False

    def test_ignores_when_no_channel_assigned(self):
        msg = make_message()
        assert should_respond(msg, make_bot(), None, True, "all") is False

    def test_mention_mode_requires_mention(self):
        msg = make_message(content="hello")
        assert should_respond(msg, make_bot(), 100, True, "mention") is False

    def test_mention_mode_with_mention(self):
        bot = make_bot()
        msg = make_message(content=f"<@{bot.user.id}> hello", mentions=[bot.user])
        assert should_respond(msg, bot, 100, True, "mention") is True

    def test_mention_mode_with_reply_to_bot(self):
        bot = make_bot()
        reference = types.SimpleNamespace(
            type=discord.MessageType.reply,
            resolved=types.SimpleNamespace(author=types.SimpleNamespace(id=999)),
        )
        msg = make_message(reference=reference)
        assert should_respond(msg, bot, 100, True, "mention") is True

    def test_mention_mode_with_reply_to_other_user(self):
        bot = make_bot()
        reference = types.SimpleNamespace(
            type=discord.MessageType.reply,
            resolved=types.SimpleNamespace(author=types.SimpleNamespace(id=1)),
        )
        msg = make_message(reference=reference)
        assert should_respond(msg, bot, 100, True, "mention") is False

    def test_mention_mode_with_unresolved_reply(self):
        bot = make_bot()
        reference = types.SimpleNamespace(type=discord.MessageType.reply, resolved=None)
        msg = make_message(reference=reference)
        assert should_respond(msg, bot, 100, True, "mention") is False

    def test_mention_mode_with_non_reply_reference(self):
        bot = make_bot()
        reference = types.SimpleNamespace(type=discord.MessageType.default, resolved=None)
        msg = make_message(reference=reference)
        assert should_respond(msg, bot, 100, True, "mention") is False

    def test_unknown_mode_falls_back_to_all(self):
        msg = make_message()
        assert should_respond(msg, make_bot(), 100, True, "weird-mode") is True
