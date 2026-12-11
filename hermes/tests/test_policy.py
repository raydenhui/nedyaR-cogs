"""Unit tests for Discord admission, mention, threading, backfill, and DM policies."""

from hermes.policy import (
    DMPolicy,
    GuildPolicy,
    PROFILE_NAME_RE,
    ProfileRoutingPolicy,
    clean_bot_mentions,
    evaluate_dm_message,
    evaluate_guild_message,
    is_user_authorized_dm,
    is_user_authorized_guild,
    is_valid_profile_name,
    normalize_profile_name,
    resolve_target_profile,
    starts_with_command_prefix,
)

BOT_ID = 999


def _eval_guild(**overrides):
    defaults = dict(
        author_id=1,
        author_is_bot=False,
        author_role_ids=(),
        is_owner=False,
        bot_id=BOT_ID,
        channel_id=100,
        parent_channel_id=None,
        is_thread=False,
        bot_participated_in_thread=False,
        content=f"<@{BOT_ID}> hello",
        mention_user_ids=(BOT_ID,),
        mention_role_ids=(),
        mention_everyone=False,
        is_reply_to_bot=False,
        is_reply_message=False,
        has_attachments=False,
        policy=GuildPolicy(enabled=True, allow_all_users=True),
    )
    defaults.update(overrides)
    return evaluate_guild_message(**defaults)


class TestCleanBotMentions:
    def test_strips_plain_and_nickname_mentions(self):
        assert clean_bot_mentions(f"<@{BOT_ID}> <@!{BOT_ID}> hi", BOT_ID) == "hi"
        assert clean_bot_mentions("<@123> hi", BOT_ID) == "<@123> hi"


class TestGuildAuthorization:
    def test_fail_closed_by_default(self):
        policy = GuildPolicy(enabled=True)
        assert is_user_authorized_guild(1, (), is_owner=False, policy=policy) is False
        assert is_user_authorized_guild(1, (), is_owner=True, policy=policy) is True

    def test_allowed_user_and_role(self):
        policy = GuildPolicy(enabled=True, allowed_users=(10,), allowed_roles=(20,))
        assert is_user_authorized_guild(10, (), is_owner=False, policy=policy) is True
        assert is_user_authorized_guild(11, (20,), is_owner=False, policy=policy) is True
        assert is_user_authorized_guild(11, (21,), is_owner=False, policy=policy) is False


class TestGuildEvaluation:
    def test_disabled_and_ignored_and_allowed_channels(self):
        assert _eval_guild(policy=GuildPolicy(enabled=False, allow_all_users=True)).reason == "guild_disabled"
        ignored = GuildPolicy(enabled=True, allow_all_users=True, ignored_channels=(100,))
        assert _eval_guild(policy=ignored).reason == "ignored_channel"

        allowed_only = GuildPolicy(enabled=True, allow_all_users=True, allowed_channels=(200,))
        assert _eval_guild(policy=allowed_only, channel_id=100).reason == "channel_not_allowed"
        assert _eval_guild(policy=allowed_only, channel_id=200).admit is True

        # Thread inherits parent channel allow/ignore rules.
        assert (
            _eval_guild(
                policy=allowed_only,
                channel_id=900,
                parent_channel_id=200,
                is_thread=True,
                bot_participated_in_thread=True,
                content="follow up",
                mention_user_ids=(),
            ).admit
            is True
        )

    def test_mention_free_response_and_other_mentions(self):
        p = GuildPolicy(enabled=True, allow_all_users=True, free_response_channels=(100,))
        d_free = _eval_guild(policy=p, content="hi", mention_user_ids=())
        assert d_free.admit is True
        assert d_free.is_free_response is True
        assert d_free.should_auto_thread is False
        assert d_free.should_backfill is False

        # Ignoring messages mentioning other users without mentioning the bot.
        d_other = _eval_guild(policy=p, content="<@555> look", mention_user_ids=(555,))
        assert d_other.admit is False
        assert d_other.reason == "mentions_others"

    def test_auto_thread_and_backfill(self):
        d = _eval_guild()
        assert d.admit is True
        assert d.should_auto_thread is True
        assert d.should_backfill is True
        assert d.cleaned_text == "hello"

        # No-thread channel suppresses auto-thread.
        p_nothread = GuildPolicy(enabled=True, allow_all_users=True, no_thread_channels=(100,))
        assert _eval_guild(policy=p_nothread).should_auto_thread is False

        # Free-response auto-thread opt-in.
        p_free_th = GuildPolicy(
            enabled=True,
            allow_all_users=True,
            free_response_channels=(100,),
            free_response_auto_thread=True,
        )
        d_free_th = _eval_guild(policy=p_free_th, content="topic", mention_user_ids=())
        assert d_free_th.should_auto_thread is True

        # Reply message or slash command does not auto-thread.
        assert _eval_guild(is_reply_message=True, is_reply_to_bot=True).should_auto_thread is False
        d_cmd = _eval_guild(content=f"<@{BOT_ID}> /status")
        assert d_cmd.is_command is True
        assert d_cmd.should_auto_thread is False
        assert d_cmd.should_backfill is False

    def test_thread_mention_rules(self):
        p = GuildPolicy(enabled=True, allow_all_users=True, thread_require_mention=False)
        assert (
            _eval_guild(
                policy=p,
                is_thread=True,
                bot_participated_in_thread=True,
                content="continue",
                mention_user_ids=(),
            ).admit
            is True
        )
        assert (
            _eval_guild(
                policy=p,
                is_thread=True,
                bot_participated_in_thread=False,
                content="stranger",
                mention_user_ids=(),
            ).reason
            == "thread_mention_required"
        )
        p_strict = GuildPolicy(enabled=True, allow_all_users=True, thread_require_mention=True)
        assert (
            _eval_guild(
                policy=p_strict,
                is_thread=True,
                bot_participated_in_thread=True,
                content="continue",
                mention_user_ids=(),
            ).reason
            == "thread_mention_required"
        )

    def test_allow_bots_modes(self):
        assert _eval_guild(author_is_bot=True).reason == "bot_ignored"

        p_mentions = GuildPolicy(enabled=True, allow_all_users=True, allow_bots="mentions")
        assert (
            _eval_guild(
                policy=p_mentions,
                author_is_bot=True,
                content="reply ping only",
                mention_user_ids=(),
                is_reply_to_bot=True,
            ).reason
            == "bot_missing_inline_mention"
        )
        assert (
            _eval_guild(
                policy=p_mentions,
                author_is_bot=True,
                content=f"<@{BOT_ID}> handoff",
                mention_user_ids=(BOT_ID,),
            ).admit
            is True
        )

        p_all = GuildPolicy(
            enabled=True,
            allow_all_users=True,
            allow_bots="all",
            free_response_channels=(100,),
        )
        assert (
            _eval_guild(
                policy=p_all,
                author_is_bot=True,
                content="untagged alert",
                mention_user_ids=(),
            ).admit
            is True
        )


class TestDMPolicy:
    def test_dm_modes(self):
        allowlist = DMPolicy(mode="allowlist", allowed_users=(10,), allowed_roles=(50,))
        assert is_user_authorized_dm(10, (), is_owner=False, user_opted_in=False, policy=allowlist) is True
        assert is_user_authorized_dm(11, (50,), is_owner=False, user_opted_in=False, policy=allowlist) is True
        assert is_user_authorized_dm(11, (), is_owner=False, user_opted_in=True, policy=allowlist) is False
        assert is_user_authorized_dm(11, (), is_owner=True, user_opted_in=False, policy=allowlist) is True

        optin = DMPolicy(mode="optin")
        assert is_user_authorized_dm(11, (), is_owner=False, user_opted_in=True, policy=optin) is True
        assert is_user_authorized_dm(11, (), is_owner=False, user_opted_in=False, policy=optin) is False

        assert is_user_authorized_dm(11, (), is_owner=False, user_opted_in=False, policy=DMPolicy(mode="all")) is True
        assert is_user_authorized_dm(11, (), is_owner=False, user_opted_in=True, policy=DMPolicy(mode="disabled")) is False
        assert is_user_authorized_dm(11, (), is_owner=True, user_opted_in=False, policy=DMPolicy(mode="disabled")) is True

    def test_evaluate_dm_message(self):
        policy = DMPolicy(mode="optin")
        d = evaluate_dm_message(
            author_id=7,
            author_is_bot=False,
            mutual_role_ids=(),
            is_owner=False,
            user_opted_in=True,
            bot_id=BOT_ID,
            content="/status",
            has_attachments=False,
            policy=policy,
        )
        assert d.admit is True
        assert d.is_command is True
        assert d.cleaned_text == "/status"


class TestProfileRoutingPolicy:
    def test_normalize_and_validate_profile_names(self):
        assert normalize_profile_name(None) is None
        assert normalize_profile_name("   ") is None
        assert normalize_profile_name(True) is None
        assert normalize_profile_name(" SandBox_1 ") == "sandbox_1"

        for valid in ("default", "sandbox", "dev-1_a", "a" * 64):
            assert PROFILE_NAME_RE.match(valid)
            assert is_valid_profile_name(valid) is True

        for invalid in ("", None, "   ", "../escape", "dev/1", "with space", "-lead", "_lead", "a" * 65):
            assert is_valid_profile_name(invalid) is False

    def test_from_mapping_filters_invalid_values_and_counts_rules(self):
        policy = ProfileRoutingPolicy.from_mapping(
            {
                "profile_dm_owner": " Default ",
                "profile_dm_default": "../bad",
                "profile_dm_users": {
                    "10": "vip",
                    "not-an-int": "sandbox",
                    "20": "bad slash",
                    30: "sandbox",
                },
                "profile_guild_default": "sandbox",
                "profile_guilds": {"100": "ops", "101": ""},
                "profile_channels": {"200": "trusted"},
            }
        )
        assert policy.dm_owner_profile == "default"
        assert policy.dm_default_profile is None
        assert policy.dm_user_map() == {10: "vip", 30: "sandbox"}
        assert policy.guild_default_profile == "sandbox"
        assert policy.guild_map() == {100: "ops"}
        assert policy.channel_map() == {200: "trusted"}
        assert policy.rule_count == 6

    def test_resolve_target_profile_dm_precedence(self):
        empty = ProfileRoutingPolicy()
        assert resolve_target_profile(empty, user_id=1, is_owner=True) is None
        assert resolve_target_profile(empty, user_id=2, is_owner=False) is None

        policy = ProfileRoutingPolicy(
            dm_owner_profile="default",
            dm_default_profile="sandbox",
            dm_user_profiles=((1, "ops"), (555, "vip")),
        )
        assert resolve_target_profile(policy, user_id=999, is_owner=True) == "default"
        assert resolve_target_profile(policy, user_id=2, is_owner=False) == "sandbox"
        assert resolve_target_profile(policy, user_id=555, is_owner=False) == "vip"
        assert resolve_target_profile(policy, user_id=1, is_owner=True) == "ops"

    def test_resolve_target_profile_guild_precedence_and_owner_isolation(self):
        policy = ProfileRoutingPolicy(
            dm_owner_profile="default",
            guild_default_profile="sandbox",
            guild_profiles=((10, "guildprof"),),
            channel_profiles=((200, "chanprof"), (201, "threadprof")),
        )
        # Bot owner inside an un-overridden guild still gets guild fallback ("sandbox").
        assert resolve_target_profile(policy, user_id=1, is_owner=True, guild_id=99, channel_id=999) == "sandbox"
        assert resolve_target_profile(policy, user_id=2, is_owner=False, guild_id=10, channel_id=100) == "guildprof"
        assert resolve_target_profile(policy, user_id=2, is_owner=False, guild_id=10, channel_id=200) == "chanprof"
        # Thread inherits parent channel override unless overridden itself.
        assert (
            resolve_target_profile(
                policy, user_id=2, is_owner=False, guild_id=10, channel_id=202, parent_channel_id=200
            )
            == "chanprof"
        )
        assert (
            resolve_target_profile(
                policy, user_id=2, is_owner=False, guild_id=10, channel_id=201, parent_channel_id=200
            )
            == "threadprof"
        )


class TestCommandPrefixFiltering:
    def test_starts_with_command_prefix_matches_and_skips_mentions(self):
        assert starts_with_command_prefix("!herms typo", ("!",)) is True
        assert starts_with_command_prefix("red!ping", ("!", "red!")) is True
        assert starts_with_command_prefix("!", ("!",)) is True
        assert starts_with_command_prefix("hello !world", ("!",)) is False
        assert starts_with_command_prefix("/status", ("!",)) is False
        assert starts_with_command_prefix("", ("!",)) is False

        prefixes_with_mention = ("!", f"<@{BOT_ID}> ", f"<@!{BOT_ID}> ")
        assert starts_with_command_prefix(f"<@{BOT_ID}> hello", prefixes_with_mention, bot_id=BOT_ID) is False
        assert starts_with_command_prefix(f"<@!{BOT_ID}> hello", prefixes_with_mention, bot_id=BOT_ID) is False
        assert starts_with_command_prefix("!herms typo", prefixes_with_mention, bot_id=BOT_ID) is True

    def test_guild_message_ignores_mistyped_command_prefix_when_enabled(self):
        free_policy = GuildPolicy(enabled=True, allow_all_users=True, free_response_channels=(100,))
        prefixes = ("!", f"<@{BOT_ID}> ", f"<@!{BOT_ID}> ")

        typo = _eval_guild(
            policy=free_policy,
            content="!herms typo",
            mention_user_ids=(),
            command_prefixes=prefixes,
        )
        assert typo.admit is False
        assert typo.reason == "command_prefix"

        # @mention trigger still works even when mentionable prefixes exist.
        mention_chat = _eval_guild(
            policy=free_policy,
            content=f"<@{BOT_ID}> hello",
            mention_user_ids=(BOT_ID,),
            command_prefixes=prefixes,
        )
        assert mention_chat.admit is True

        # Disabling ignore_command_prefix lets prefix-leading messages through as chat.
        disabled_filter = GuildPolicy(
            enabled=True,
            allow_all_users=True,
            free_response_channels=(100,),
            ignore_command_prefix=False,
        )
        assert (
            _eval_guild(
                policy=disabled_filter,
                content="!herms typo",
                mention_user_ids=(),
                command_prefixes=prefixes,
            ).admit
            is True
        )

    def test_dm_message_ignores_mistyped_command_prefix_when_enabled(self):
        dm_default = DMPolicy(mode="all")
        prefixes = ("!", f"<@{BOT_ID}> ")

        typo = evaluate_dm_message(
            author_id=7,
            author_is_bot=False,
            mutual_role_ids=(),
            is_owner=True,
            user_opted_in=True,
            bot_id=BOT_ID,
            content="!herms typo",
            has_attachments=False,
            policy=dm_default,
            command_prefixes=prefixes,
        )
        assert typo.admit is False
        assert typo.reason == "command_prefix"

        slash_cmd = evaluate_dm_message(
            author_id=7,
            author_is_bot=False,
            mutual_role_ids=(),
            is_owner=True,
            user_opted_in=True,
            bot_id=BOT_ID,
            content="/status",
            has_attachments=False,
            policy=dm_default,
            command_prefixes=prefixes,
        )
        assert slash_cmd.admit is True
        assert slash_cmd.is_command is True

        dm_off = DMPolicy(mode="all", ignore_command_prefix=False)
        allowed = evaluate_dm_message(
            author_id=7,
            author_is_bot=False,
            mutual_role_ids=(),
            is_owner=True,
            user_opted_in=True,
            bot_id=BOT_ID,
            content="!herms typo",
            has_attachments=False,
            policy=dm_off,
            command_prefixes=prefixes,
        )
        assert allowed.admit is True
