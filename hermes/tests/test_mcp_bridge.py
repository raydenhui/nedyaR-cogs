"""Unit and behavioral tests for RedbotMCPBridge and CapturedContext."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import discord
import pytest
from discord.ext import commands as dpy_commands

from hermes.mcp_bridge import CapturedContext, RedbotMCPBridge, resolve_command_from_text
from hermes.mcp_policy import MCPPolicy


class _SlowView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=60.0)
        self.source = SimpleNamespace(entries=["page 1", "page 2", "page 3"])


class _FakeRole:
    def __init__(self, role_id: int, name: str, position: int = 1) -> None:
        self.id = role_id
        self.name = name
        self.position = position
        self.color = discord.Color.blue()
        self.managed = False
        self.mentionable = True
        self.deleted_reason = None

    async def delete(self, *, reason=None):
        self.deleted_reason = reason


class _FakeVoiceChannel:
    def __init__(self, channel_id: int, name: str, guild) -> None:
        self.id = channel_id
        self.name = name
        self.guild = guild
        self.category_id = None
        self.members = []


class _FakeMember:
    def __init__(self, user_id: int, name: str, *, guild=None, roles=(), voice=None, bot: bool = False) -> None:
        self.id = user_id
        self.name = name
        self.display_name = name
        self.bot = bot
        self.guild = guild
        self.roles = list(roles)
        self.voice = voice
        self.added_roles = []
        self.removed_roles = []

    async def add_roles(self, *roles, reason=None):
        self.added_roles.extend((r.id, reason) for r in roles)
        for r in roles:
            if r not in self.roles:
                self.roles.append(r)

    async def remove_roles(self, *roles, reason=None):
        self.removed_roles.extend((r.id, reason) for r in roles)
        for r in roles:
            if r in self.roles:
                self.roles.remove(r)

    async def create_dm(self):
        return _FakeTextChannel(888001, "dm", guild=None)


class _FakeMessageObj:
    def __init__(self, msg_id: int, content: str, author) -> None:
        self.id = msg_id
        self.content = content
        self.author = author
        self.created_at = datetime.now(timezone.utc)
        self.embeds = []
        self.attachments = []
        self.reference = None
        self.pinned = False

    async def pin(self, *, reason=None):  # noqa: ARG002
        self.pinned = True

    async def unpin(self, *, reason=None):  # noqa: ARG002
        self.pinned = False


class _FakeTextChannel:
    def __init__(self, channel_id: int, name: str, *, guild=None) -> None:
        self.id = channel_id
        self.name = name
        self.guild = guild
        self.category_id = None
        self.topic = "test topic"
        self.position = 0
        self.sent_payloads = []
        self.history_items = []
        self.edited_args = None
        self.deleted_reason = None

    def permissions_for(self, _member):
        return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)

    async def send(self, content=None, **kwargs):
        msg_id = 7000 + len(self.sent_payloads) + 1
        self.sent_payloads.append({"id": msg_id, "content": content, **kwargs})
        return _FakeMessageObj(msg_id, content or "", SimpleNamespace(id=999, name="Bot"))

    async def fetch_message(self, mid: int):
        return _FakeMessageObj(mid, "pinned target", SimpleNamespace(id=1, name="User"))

    async def edit(self, **kwargs):
        self.edited_args = kwargs
        if "name" in kwargs:
            self.name = kwargs["name"]

    async def delete(self, *, reason=None):
        self.deleted_reason = reason

    async def history(self, limit=20, before=None, oldest_first=False):  # noqa: ARG002
        items = list(self.history_items)
        items.reverse()
        for item in items[:limit]:
            yield item


class _FakeGuild:
    def __init__(self, guild_id: int, name: str, owner_id: int) -> None:
        self.id = guild_id
        self.name = name
        self.owner_id = owner_id
        self.categories = []
        self.text_channels = []
        self.voice_channels = []
        self.threads = []
        self.roles = []
        self.members = []
        self.system_channel = None
        self.me = _FakeMember(999, "Redbot", guild=self, bot=True)

    @property
    def member_count(self) -> int:
        return len(self.members)

    def get_member(self, uid: int):
        return next((m for m in self.members if m.id == uid), None)

    def get_role(self, rid: int):
        return next((r for r in self.roles if r.id == rid), None)

    def get_channel(self, cid: int):
        for col in (self.text_channels, self.voice_channels, self.categories, self.threads):
            for ch in col:
                if ch.id == cid:
                    return ch
        return None

    def get_channel_or_thread(self, cid: int):
        return self.get_channel(cid)

    async def create_role(self, **kwargs):
        role = _FakeRole(9001, kwargs["name"])
        self.roles.append(role)
        return role

    async def create_text_channel(self, name: str, **_kwargs):
        ch = _FakeTextChannel(5009, name, guild=self)
        self.text_channels.append(ch)
        return ch


class _SampleAudioCog(dpy_commands.Cog, name="Audio"):
    """Music player cog."""

    @dpy_commands.command(name="play", aliases=["p"])
    async def play_cmd(self, ctx: dpy_commands.Context, *, query: str):
        """Play a song or URL."""
        vc = getattr(getattr(ctx.author, "voice", None), "channel", None)
        embed = discord.Embed(title="Queued Track", description=f"{query} in {getattr(vc, 'name', 'none')}")
        await ctx.send(embed=embed)
        await ctx.tick()

    @dpy_commands.group(name="audioset", invoke_without_command=True)
    async def audioset_group(self, ctx: dpy_commands.Context):
        """Audio settings."""
        await ctx.send("Audio settings root")

    @audioset_group.command(name="lyrics")
    async def audioset_lyrics(self, ctx: dpy_commands.Context):
        """Toggle lyrics."""
        await ctx.send("Lyrics toggled")


class _SampleUtilityCog(dpy_commands.Cog, name="Utility"):
    """Utility commands for testing."""

    @dpy_commands.command(name="secretleak")
    async def leak_cmd(self, ctx: dpy_commands.Context):
        await ctx.send("Here is relay-secret-abcdef123456")

    @dpy_commands.command(name="interactive")
    async def interactive_cmd(self, ctx: dpy_commands.Context):
        view = _SlowView()
        await ctx.send("Page 1", view=view)
        await asyncio.wait_for(view.wait(), timeout=2.0)

    @dpy_commands.command(name="pages")
    async def pages_cmd(self, ctx: dpy_commands.Context):
        await ctx.send_interactive(["alpha", "beta"], box_lang="txt")

    @dpy_commands.command(name="slow")
    async def slow_cmd(self, ctx: dpy_commands.Context):
        await ctx.send("started")
        await asyncio.sleep(5.0)

    @dpy_commands.command(name="owneronly")
    @dpy_commands.is_owner()
    async def owneronly_cmd(self, ctx: dpy_commands.Context):
        await ctx.send("owner ok")

    @dpy_commands.command(name="eval")
    async def fake_eval_cmd(self, ctx: dpy_commands.Context):
        await ctx.send("should never execute")


def _build_bot_and_world():
    intents = discord.Intents.none()
    bot = dpy_commands.Bot(command_prefix="!", intents=intents, owner_ids={386785248471678986})

    guild = _FakeGuild(144, "Test Guild", 386785248471678986)
    role_dj = _FakeRole(301, "DJ")
    vc = _FakeVoiceChannel(601, "Music Lounge", guild)
    owner = _FakeMember(386785248471678986, "OwnerUser", guild=guild, roles=[role_dj], voice=SimpleNamespace(channel=vc, mute=False, deaf=False))
    guest = _FakeMember(555555, "GuestUser", guild=guild)
    vc.members.append(owner)

    text_ch = _FakeTextChannel(501, "general", guild=guild)
    text_ch.history_items = [
        _FakeMessageObj(10, "first", guest),
        _FakeMessageObj(11, "second", owner),
    ]
    guild.roles.append(role_dj)
    guild.text_channels.append(text_ch)
    guild.voice_channels.append(vc)
    guild.members.extend([owner, guest])
    guild.system_channel = text_ch

    # Monkeypatch guild lookup & user/channel helpers on real dpy Bot for testing.
    bot.get_guild = lambda gid: guild if gid == guild.id else None
    bot.get_channel = lambda cid: text_ch if cid == text_ch.id else None
    bot.get_user = lambda uid: owner if uid == owner.id else (guest if uid == guest.id else None)
    bot._connection._guilds = {guild.id: guild}
    bot._connection.user = SimpleNamespace(id=999, name="Redbot", display_name="Redbot", bot=True)  # type: ignore[assignment]
    bot.get_valid_prefixes = lambda _g=None: asyncio.sleep(0, result=["!"])

    async def _add_cogs():
        await bot.add_cog(_SampleAudioCog())
        await bot.add_cog(_SampleUtilityCog())

    return bot, _add_cogs, guild, text_ch, owner, guest, role_dj


class TestResolveAndInspection:
    @pytest.mark.asyncio
    async def test_resolve_command_aliases_and_subcommands(self):
        bot, add_cogs, *_ = _build_bot_and_world()
        await add_cogs()

        cmd, qname, cname = resolve_command_from_text(bot, "!p lofi beats", prefixes=("!",))
        assert cmd is not None
        assert qname == "play"
        assert cname == "Audio"

        cmd2, qname2, cname2 = resolve_command_from_text(bot, "audioset lyrics")
        assert cmd2 is not None
        assert qname2 == "audioset lyrics"
        assert cname2 == "Audio"

    @pytest.mark.asyncio
    async def test_inspection_and_discovery_tools(self):
        bot, add_cogs, guild, text_ch, *_ = _build_bot_and_world()
        await add_cogs()

        policy = MCPPolicy(enabled=True, command_mode="allowlist", allowed_cogs=("audio",))
        bridge = RedbotMCPBridge(bot, get_mcp_policy=lambda: policy)

        res_guilds, err = await bridge.execute_tool("redbot_list_guilds", {})
        assert not err
        assert res_guilds["guilds"][0]["id"] == str(guild.id)

        res_info, err = await bridge.execute_tool(
            "redbot_get_guild_info",
            {"guild_id": str(guild.id), "include_members": True, "member_query": "owner"},
        )
        assert not err
        assert res_info["voice_channels"][0]["connected_members"][0]["name"] == "OwnerUser"
        assert [m["name"] for m in res_info["members"]] == ["OwnerUser"]

        res_hist, err = await bridge.execute_tool("redbot_get_channel_history", {"channel_id": str(text_ch.id), "limit": 10})
        assert not err
        assert [m["content"] for m in res_hist["messages"]] == ["first", "second"]

        res_cogs, err = await bridge.execute_tool("redbot_list_cogs", {})
        assert not err
        by_name = {c["name"]: c for c in res_cogs["cogs"]}
        assert by_name["Audio"]["allowed_commands_count"] == 3
        assert by_name["Utility"]["allowed_commands_count"] == 0

        res_cmds, err = await bridge.execute_tool("redbot_list_commands", {"cog": "audio"})
        assert not err
        assert any(c["qualified_name"] == "audioset lyrics" and c["allowed_by_mcp"] for c in res_cmds["commands"])

        res_help, err = await bridge.execute_tool("redbot_get_command_help", {"command": "p"})
        assert not err
        assert res_help["qualified_name"] == "play"
        assert res_help["parameters"][0]["name"] == "query"


class TestRunCommandAndWrites:
    def test_captured_context_subclasses_redbot_context(self):
        from redbot.core import commands as red_commands

        if hasattr(red_commands, "Context"):
            assert issubclass(CapturedContext, red_commands.Context)

    @pytest.mark.asyncio
    async def test_run_command_policy_and_execution(self):
        bot, add_cogs, guild, text_ch, owner, guest, _ = _build_bot_and_world()
        await add_cogs()

        policy = MCPPolicy(
            enabled=True,
            command_mode="allowlist",
            allowed_cogs=("audio", "utility"),
            denied_commands=("audioset",),
            command_timeout=1.5,
        )
        bridge = RedbotMCPBridge(
            bot,
            get_mcp_policy=lambda: policy,
            get_secrets=lambda: ("relay-secret-abcdef123456",),
        )

        # Runs allowed cog command via alias cleanly with owner voice state + silent capture.
        res_play, err = await bridge.execute_tool(
            "redbot_run_command",
            {"command": "p jazz hop", "guild_id": str(guild.id)},
        )
        assert not err
        assert res_play["ok"] is True
        assert res_play["command"] == "play"
        assert res_play["messages"][0]["embeds"][0]["title"] == "Queued Track"
        assert "Music Lounge" in res_play["messages"][0]["embeds"][0]["description"]
        assert text_ch.sent_payloads == []

        # deliver_to_channel=True actually calls channel.send.
        res_loud, err = await bridge.execute_tool(
            "redbot_run_command",
            {"command": "play rain", "guild_id": str(guild.id), "deliver_to_channel": True},
        )
        assert not err
        assert len(text_ch.sent_payloads) == 1

        # Denied subcommand & hard-blocked command even though Utility is allowlisted.
        res_denied, err = await bridge.execute_tool("redbot_run_command", {"command": "audioset lyrics"})
        assert err and res_denied["policy_reason"] == "denied_by_policy"

        res_eval, err = await bridge.execute_tool("redbot_run_command", {"command": "eval"})
        assert err and res_eval["policy_reason"] == "hard_blocked_command"

        # Non-owner actor rejected by fail-closed allowed_actors.
        res_actor, err = await bridge.execute_tool(
            "redbot_run_command",
            {"command": "play x", "actor_user_id": str(guest.id)},
        )
        assert err and "not authorized" in res_actor["error"]

        # Scrubs secret from output.
        res_leak, err = await bridge.execute_tool("redbot_run_command", {"command": "secretleak"})
        assert not err
        assert res_leak["messages"][0]["content"] == "Here is [REDACTED]"

        # View.wait() is stopped cleanly in silent capture mode + menu pages captured.
        res_view, err = await bridge.execute_tool("redbot_run_command", {"command": "interactive"})
        assert not err
        assert res_view["messages"][0]["menu_pages"] == ["page 1", "page 2", "page 3"]

        # send_interactive emits all pages cleanly.
        res_pages, err = await bridge.execute_tool("redbot_run_command", {"command": "pages"})
        assert not err
        assert [m["content"] for m in res_pages["messages"]] == ["```txt\nalpha\n```", "```txt\nbeta\n```"]

        # Timeout returns partial captured output and timed_out=True.
        res_slow, err = await bridge.execute_tool("redbot_run_command", {"command": "slow", "timeout": 1.0})
        assert err and res_slow["timed_out"] is True
        assert res_slow["messages"][0]["content"] == "started"

    @pytest.mark.asyncio
    async def test_discord_writes_fail_closed_then_succeed(self):
        bot, add_cogs, guild, text_ch, _, guest, role_dj = _build_bot_and_world()
        await add_cogs()

        state = {"writes": False}
        bridge = RedbotMCPBridge(
            bot,
            get_mcp_policy=lambda: MCPPolicy(enabled=True, allow_discord_writes=state["writes"]),
        )

        denied, err = await bridge.execute_tool(
            "redbot_send_message",
            {"channel_id": str(text_ch.id), "content": "hello"},
        )
        assert err and "allow_discord_writes=False" in denied["error"]

        state["writes"] = True
        sent, err = await bridge.execute_tool(
            "redbot_send_message",
            {"channel_id": str(text_ch.id), "content": "hello"},
        )
        assert not err and sent["ok"] is True
        assert text_ch.sent_payloads[-1]["content"] == "hello"

        added, err = await bridge.execute_tool(
            "redbot_manage_role",
            {"guild_id": str(guild.id), "action": "add", "user_id": str(guest.id), "role_id": str(role_dj.id)},
        )
        assert not err and role_dj in guest.roles

        created_ch, err = await bridge.execute_tool(
            "redbot_manage_channel",
            {"guild_id": str(guild.id), "action": "create_text", "name": "hermes-admin"},
        )
        assert not err and created_ch["name"] == "hermes-admin"


class TestCogCommandBinding:
    def test_mcp_and_relay_commands_bind_cleanly_without_ctx_param(self):
        from hermes.hermes import Hermes

        assert len(Hermes.hermes_mcp.commands) == 16
        bad_mcp = [cmd.name for cmd in Hermes.hermes_mcp.commands if "ctx" in cmd.params]
        bad_relay = [cmd.name for cmd in Hermes.hermes_relay.commands if "ctx" in cmd.params]
        bad_profile = [cmd.name for cmd in Hermes.hermes_profile.commands if "ctx" in cmd.params]
        assert bad_mcp == []
        assert bad_relay == []
        assert bad_profile == []
        assert len(Hermes.hermes_profile.commands) == 8
        assert list(Hermes.hermes_mcp.all_commands["allowcog"].params.keys()) == ["cog_name"]
        assert list(Hermes.hermes_mcp.all_commands["endpoint"].params.keys()) == ["state"]
        assert list(Hermes.hermes_profile.all_commands["owner"].params.keys()) == ["profile"]
        assert list(Hermes.hermes_profile.all_commands["user"].params.keys()) == ["user", "profile"]
        assert list(Hermes.hermes_profile.all_commands["guild"].params.keys()) == ["profile", "guild_id"]
        assert list(Hermes.hermes_profile.all_commands["channel"].params.keys()) == ["profile", "channel"]
        assert "ignoreprefix" in Hermes.hermes_setting.all_commands
        assert "ignoreprefix" in Hermes.hermes_dm.all_commands
        bad_setting = [cmd.name for cmd in Hermes.hermes_setting.commands if "ctx" in cmd.params]
        bad_dm = [cmd.name for cmd in Hermes.hermes_dm.commands if "ctx" in cmd.params]
        bad_economy = [cmd.name for cmd in Hermes.hermes_economy.commands if "ctx" in cmd.params]
        assert bad_setting == []
        assert bad_dm == []
        assert bad_economy == []
        assert len(Hermes.hermes_economy.commands) == 19
        assert list(Hermes.hermes_setting.all_commands["ignoreprefix"].params.keys()) == ["state"]
        assert list(Hermes.hermes_dm.all_commands["ignoreprefix"].params.keys()) == ["state"]
        assert list(Hermes.hermes_economy.all_commands["rates"].params.keys()) == [
            "input_per_1k",
            "output_per_1k",
            "cache_read_per_1k",
        ]
        assert list(Hermes.hermes_economy.all_commands["usage"].params.keys()) == ["member"]


class TestPerGuildMCPIsolation:
    @pytest.mark.asyncio
    async def test_per_guild_isolation_across_discovery_commands_and_writes(self):
        bot, add_cogs, guild_a, ch_a, owner, guest, role_dj = _build_bot_and_world()
        await add_cogs()

        guild_b = _FakeGuild(288, "Private Guild", owner.id)
        ch_b = _FakeTextChannel(502, "private-chat", guild=guild_b)
        role_b = _FakeRole(302, "Mod")
        guild_b.roles.append(role_b)
        guild_b.text_channels.append(ch_b)
        guild_b.members.append(_FakeMember(owner.id, "OwnerUser", guild=guild_b))
        guild_b.system_channel = ch_b

        guilds = {guild_a.id: guild_a, guild_b.id: guild_b}
        channels = {ch_a.id: ch_a, ch_b.id: ch_b}
        bot.get_guild = lambda gid: guilds.get(gid)
        bot.get_channel = lambda cid: channels.get(cid)
        bot._connection._guilds = guilds

        state = {"global_enabled": True, "guild_a_writes": False}
        bridge = RedbotMCPBridge(
            bot,
            get_mcp_policy=lambda: MCPPolicy(
                enabled=state["global_enabled"],
                command_mode="all_safe",
                allow_discord_writes=True,
            ),
            get_guild_mcp_policy=lambda gid: (
                MCPPolicy(
                    enabled=True,
                    command_mode="allowlist",
                    allowed_cogs=("audio",),
                    allow_discord_writes=state["guild_a_writes"],
                )
                if gid == guild_a.id
                else MCPPolicy(enabled=False)
            ),
        )

        # list_guilds hides guild_b where MCP is disabled and surfaces guild_a policy.
        listed, err = await bridge.execute_tool("redbot_list_guilds", {})
        assert not err
        assert [g["id"] for g in listed["guilds"]] == [str(guild_a.id)]
        assert listed["guilds"][0]["mcp_policy"]["command_mode"] == "allowlist"
        assert listed["guilds"][0]["mcp_policy"]["allow_discord_writes"] is False

        # guild_info and channel_history fail closed on disabled guild_b.
        info_a, err = await bridge.execute_tool("redbot_get_guild_info", {"guild_id": str(guild_a.id)})
        assert not err and info_a["mcp_policy"]["allowed_cogs"] == ["audio"]
        info_b, err = await bridge.execute_tool("redbot_get_guild_info", {"guild_id": str(guild_b.id)})
        assert err and "disabled for guild" in info_b["error"]

        hist_a, err = await bridge.execute_tool("redbot_get_channel_history", {"channel_id": str(ch_a.id)})
        assert not err and hist_a["guild_id"] == str(guild_a.id)
        hist_b, err = await bridge.execute_tool("redbot_get_channel_history", {"channel_id": str(ch_b.id)})
        assert err and "disabled for guild" in hist_b["error"]

        # Cog/command discovery honors per-guild allowlist and blocks disabled guild_b.
        cogs_a, err = await bridge.execute_tool("redbot_list_cogs", {"guild_id": str(guild_a.id)})
        assert not err
        counts_a = {c["name"]: c["allowed_commands_count"] for c in cogs_a["cogs"]}
        assert counts_a == {"Audio": 3, "Utility": 0}
        _, err = await bridge.execute_tool("redbot_list_cogs", {"guild_id": str(guild_b.id)})
        assert err

        cmds_a, err = await bridge.execute_tool("redbot_list_commands", {"guild_id": str(guild_a.id)})
        assert not err
        allowed_map = {c["qualified_name"]: c["allowed_by_mcp"] for c in cmds_a["commands"]}
        assert allowed_map["play"] is True
        assert allowed_map["pages"] is False

        help_play, err = await bridge.execute_tool(
            "redbot_get_command_help", {"command": "play", "guild_id": str(guild_a.id)}
        )
        assert not err and help_play["allowed_by_mcp"] is True
        _, err = await bridge.execute_tool(
            "redbot_get_command_help", {"command": "play", "guild_id": str(guild_b.id)}
        )
        assert err

        # run_command defaults to the single enabled guild (guild_a), blocks Utility, blocks guild_b.
        ok_play, err = await bridge.execute_tool("redbot_run_command", {"command": "play lofi"})
        assert not err and ok_play["guild_id"] == str(guild_a.id)
        _, err = await bridge.execute_tool(
            "redbot_run_command", {"command": "pages", "guild_id": str(guild_a.id)}
        )
        assert err
        blocked_b, err = await bridge.execute_tool(
            "redbot_run_command", {"command": "play lofi", "guild_id": str(guild_b.id)}
        )
        assert err and "disabled for guild" in blocked_b["error"]

        # Discord writes stay blocked in guild_a until guild_a itself allows them (global writes True is not enough).
        for tool_name, payload in (
            ("redbot_send_message", {"channel_id": str(ch_a.id), "content": "hi"}),
            (
                "redbot_manage_role",
                {"guild_id": str(guild_a.id), "action": "add", "user_id": str(guest.id), "role_id": str(role_dj.id)},
            ),
            ("redbot_manage_channel", {"guild_id": str(guild_a.id), "action": "create_text", "name": "ok"}),
        ):
            res, err = await bridge.execute_tool(tool_name, payload)
            assert err and "allow_discord_writes=False" in res["error"]

        state["guild_a_writes"] = True
        sent_a, err = await bridge.execute_tool(
            "redbot_send_message", {"channel_id": str(ch_a.id), "content": "hi"}
        )
        assert not err and sent_a["ok"] is True

        # Disabled guild_b still refuses writes even after guild_a enables writes.
        refused_b, err = await bridge.execute_tool(
            "redbot_send_message", {"channel_id": str(ch_b.id), "content": "nope"}
        )
        assert err and "disabled for guild" in refused_b["error"]

        # Master kill switch blocks everything including guild_a.
        state["global_enabled"] = False
        master_off, err = await bridge.execute_tool("redbot_list_guilds", {})
        assert err and "endpoint is disabled" in master_off["error"]
