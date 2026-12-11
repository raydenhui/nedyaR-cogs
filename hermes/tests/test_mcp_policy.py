"""Unit tests for pure fail-closed Redbot MCP policy and secret scrubbing."""

from hermes.mcp_policy import (
    HARD_BLOCKED_COMMANDS,
    MCPPolicy,
    evaluate_mcp_command,
    is_mcp_actor_allowed,
    normalize_command_name,
    resolve_effective_mcp_policy,
    scrub_obj,
    scrub_secrets,
)


class TestMCPPolicyDefaultsAndNormalization:
    def test_fail_closed_defaults(self):
        policy = MCPPolicy.from_mapping({})
        assert policy.enabled is True
        assert policy.command_mode == "allowlist"
        assert policy.allowed_cogs == ()
        assert policy.denied_cogs == ()
        assert policy.allowed_commands == ()
        assert policy.denied_commands == ()
        assert policy.allow_discord_writes is False
        assert policy.default_deliver_to_channel is False
        assert policy.allowed_actors == ()
        assert policy.command_timeout == 15.0

    def test_reads_prefixed_keys_and_clamps_timeout(self):
        policy = MCPPolicy.from_mapping(
            {
                "mcp_enabled": True,
                "mcp_command_mode": "ALL_SAFE",
                "mcp_allowed_cogs": ["Audio", "  audio ", "FCFinance"],
                "mcp_denied_commands": ["AudioSet   Lyrics"],
                "mcp_allow_discord_writes": True,
                "mcp_command_timeout": 999,
            }
        )
        assert policy.command_mode == "all_safe"
        assert policy.allowed_cogs == ("audio", "fcfinance")
        assert policy.denied_commands == ("audioset lyrics",)
        assert policy.allow_discord_writes is True
        assert policy.command_timeout == 60.0

    def test_invalid_command_mode_fails_closed_to_allowlist(self):
        policy = MCPPolicy.from_mapping({"command_mode": "yolo"})
        assert policy.command_mode == "allowlist"

    def test_normalize_command_name(self):
        assert normalize_command_name("  Hermes   Relay   Secret  ") == "hermes relay secret"

    def test_for_guild_mapping_fail_closed_and_effective_resolution(self):
        guild_default = MCPPolicy.for_guild_mapping({})
        assert guild_default.enabled is False
        assert guild_default.command_mode == "allowlist"
        assert guild_default.allow_discord_writes is False

        guild_enabled = MCPPolicy.for_guild_mapping(
            {
                "mcp_enabled": True,
                "mcp_command_mode": "allowlist",
                "mcp_allowed_cogs": ["Audio"],
                "mcp_allow_discord_writes": False,
            }
        )
        assert guild_enabled.enabled is True
        assert guild_enabled.allowed_cogs == ("audio",)

        global_on = MCPPolicy(enabled=True, command_mode="all_safe", allow_discord_writes=True)
        global_off = MCPPolicy(enabled=False, command_mode="all_safe", allow_discord_writes=True)

        # Global endpoint kill switch overrides enabled server policies.
        killed = resolve_effective_mcp_policy(global_off, guild_enabled)
        assert killed.enabled is False
        assert killed.command_mode == "disabled"

        # Non-guild (DM) calls inherit global policy; guild calls use the guild's own policy.
        assert resolve_effective_mcp_policy(global_on, None) == global_on
        assert resolve_effective_mcp_policy(global_on, guild_enabled) == guild_enabled
        assert resolve_effective_mcp_policy(global_on, guild_default).enabled is False


class TestEvaluateMCPCommand:
    def test_hard_blocked_commands_always_rejected(self):
        policy = MCPPolicy(
            enabled=True,
            command_mode="all_safe",
            allowed_cogs=("core", "dev", "hermes"),
            allowed_commands=("eval", "hermes mcp view", "hermes profile view", "set token"),
        )
        for sample in (
            "eval",
            "Eval 1+1",
            "debug 1",
            "py print(1)",
            "shutdown",
            "restart",
            "set token foo",
            "hermes relay secret",
            "hermes relay env",
            "hermes mcp",
            "hermes mcp mode all_safe",
            "hermes profile",
            "hermes profile guilddefault default",
            "hermes economy",
            "hermes economy toggle",
        ):
            decision = evaluate_mcp_command(sample, "Core", policy)
            assert not decision.allowed
            assert decision.reason == "hard_blocked_command"

        assert "eval" in HARD_BLOCKED_COMMANDS
        assert "hermes mcp" in HARD_BLOCKED_COMMANDS
        assert "hermes profile" in HARD_BLOCKED_COMMANDS
        assert "hermes economy" in HARD_BLOCKED_COMMANDS

    def test_disabled_endpoint_or_command_mode_blocks_everything(self):
        disabled_ep = MCPPolicy(enabled=False, command_mode="all_safe")
        assert evaluate_mcp_command("play", "Audio", disabled_ep).reason == "mcp_disabled"

        disabled_cmds = MCPPolicy(enabled=True, command_mode="disabled")
        assert evaluate_mcp_command("play", "Audio", disabled_cmds).reason == "command_execution_disabled"

    def test_allowlist_mode_and_deny_precedence(self):
        policy = MCPPolicy(
            enabled=True,
            command_mode="allowlist",
            allowed_cogs=("audio", "fcfinance"),
            denied_cogs=("mod",),
            allowed_commands=("ping", "ban check"),
            denied_commands=("audioset", "fcfinance reset"),
        )
        assert evaluate_mcp_command("play", "Audio", policy).allowed
        assert evaluate_mcp_command("fcf status", "FCFinance", policy).allowed
        assert evaluate_mcp_command("ping", None, policy).allowed
        assert evaluate_mcp_command("ban check", "Mod", policy).reason == "denied_by_policy"
        assert evaluate_mcp_command("audioset lyrics", "Audio", policy).reason == "denied_by_policy"
        assert evaluate_mcp_command("kick", "Mod", policy).reason == "denied_by_policy"
        assert evaluate_mcp_command("balance", "Economy", policy).reason == "not_in_allowlist"

    def test_all_safe_mode_respects_deny_lists(self):
        policy = MCPPolicy(
            enabled=True,
            command_mode="all_safe",
            denied_cogs=("mod",),
            denied_commands=("audioset",),
        )
        assert evaluate_mcp_command("play", "Audio", policy).allowed
        assert evaluate_mcp_command("audioset autoplay", "Audio", policy).reason == "denied_by_policy"
        assert evaluate_mcp_command("kick", "Mod", policy).reason == "denied_by_policy"


class TestActorAndSecretScrubbing:
    def test_actor_allowlist_always_allows_owner(self):
        policy = MCPPolicy(allowed_actors=(222,))
        assert is_mcp_actor_allowed(111, is_owner=True, policy=policy) is True
        assert is_mcp_actor_allowed(222, is_owner=False, policy=policy) is True
        assert is_mcp_actor_allowed(333, is_owner=False, policy=policy) is False

    def test_scrub_secrets_redacts_nested_and_ignores_short(self):
        secrets = ("super-secret-relay-token", "short", None, "")
        assert scrub_secrets("tok=super-secret-relay-token short", secrets) == "tok=[REDACTED] short"

        nested = {
            "ok": True,
            "messages": [{"content": "leaked super-secret-relay-token here", "nested": ("super-secret-relay-token", 123)}],
        }
        scrubbed = scrub_obj(nested, secrets)
        assert scrubbed["messages"][0]["content"] == "leaked [REDACTED] here"
        assert scrubbed["messages"][0]["nested"] == ["[REDACTED]", 123]
