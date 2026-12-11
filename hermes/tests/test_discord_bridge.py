"""Unit tests for DiscordBridge inbound builders, outbound actions, and slash group."""

import types

import discord
import pytest

from hermes.commands.slash_cmds import SlashCommands
from hermes.discord_bridge import DiscordBridge, derive_thread_name
from hermes.media_store import MediaStore
from hermes.policy import GuildPolicy
from hermes.protocol import decode_prompt_token


class FakePartialMessage:
    def __init__(self, channel, msg_id: int):
        self.channel = channel
        self.id = msg_id
        self.edits: list[dict] = []
        self.deleted = False
        self.reactions_added: list[str] = []
        self.reactions_removed: list[str] = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)

    async def delete(self):
        self.deleted = True

    async def add_reaction(self, emoji):
        self.reactions_added.append(emoji)

    async def remove_reaction(self, emoji, _user):
        self.reactions_removed.append(emoji)

    async def create_thread(self, *, name: str):
        thread = FakeThread(self.id, name=name, parent=self.channel, guild=self.channel.guild)
        self.channel.bot._channels[thread.id] = thread
        return thread


class FakeChannel:
    def __init__(self, channel_id: int, *, name: str = "general", guild=None, bot=None):
        self.id = channel_id
        self.name = name
        self.topic = "Test topic"
        self.guild = guild
        self.bot = bot
        self.sent: list[dict] = []
        self.partials: dict[int, FakePartialMessage] = {}
        self.typing_calls = 0

    @property
    def mention(self):
        return f"<#{self.id}>"

    async def send(self, content=None, **kwargs):
        msg_id = 5000 + len(self.sent) + 1
        self.sent.append({"id": msg_id, "content": content, **kwargs})
        return types.SimpleNamespace(id=msg_id)

    def get_partial_message(self, msg_id: int):
        if msg_id not in self.partials:
            self.partials[msg_id] = FakePartialMessage(self, msg_id)
        return self.partials[msg_id]

    async def typing(self):
        self.typing_calls += 1

    async def create_thread(self, *, name: str, type=None):
        tid = 8000 + len(self.sent) + 1
        thread = FakeThread(tid, name=name, parent=self, guild=self.guild)
        self.bot._channels[tid] = thread
        return thread


class FakeThread(FakeChannel):
    def __init__(self, thread_id: int, *, name: str, parent: FakeChannel, guild=None):
        super().__init__(thread_id, name=name, guild=guild, bot=parent.bot)
        self.parent = parent
        self.parent_id = parent.id

    async def edit(self, *, name: str):
        self.name = name


class FakeBot:
    def __init__(self):
        self.user = types.SimpleNamespace(id=999, name="RedBot")
        self._channels: dict[int, FakeChannel] = {}

    def get_channel(self, cid: int):
        return self._channels.get(cid)

    async def fetch_channel(self, cid: int):
        return self._channels.get(cid)


def _make_bridge(policy: GuildPolicy | None = None):
    bot = FakeBot()
    guild = types.SimpleNamespace(id=10, name="TestGuild")
    channel = FakeChannel(100, name="ai-chat", guild=guild, bot=bot)
    bot._channels[100] = channel
    store = MediaStore()
    active_policy = policy or GuildPolicy(enabled=True, allow_all_users=True)
    bridge = DiscordBridge(bot=bot, media_store=store, get_guild_policy=lambda _gid: active_policy)
    return bridge, bot, channel, store


class TestBridgeOutbound:
    @pytest.mark.asyncio
    async def test_send_splits_long_messages_and_respects_reply_mode(self):
        bridge, _bot, channel, _ = _make_bridge(GuildPolicy(enabled=True, reply_to_mode="first"))
        long_text = "word " * 500
        res = await bridge.execute_outbound(
            {"op": "send", "chat_id": "100", "content": long_text, "reply_to": "42"}
        )
        assert res["success"] is True
        assert len(channel.sent) == 2
        assert channel.sent[0].get("reference") is not None
        assert channel.sent[1].get("reference") is None

    @pytest.mark.asyncio
    async def test_edit_normal_and_overflow_error_without_egress_declined(self):
        bridge, _bot, channel, _ = _make_bridge()
        ok = await bridge.execute_outbound(
            {"op": "edit", "chat_id": "100", "message_id": "42", "content": "updated"}
        )
        assert ok["success"] is True
        assert channel.partials[42].edits[0]["content"] == "updated"

        overflow = await bridge.execute_outbound(
            {"op": "edit", "chat_id": "100", "message_id": "42", "content": "x" * 2001}
        )
        assert overflow["success"] is False
        assert "2000-character" in overflow["error"]
        assert "egress declined:" not in overflow["error"].lower()

    @pytest.mark.asyncio
    async def test_typing_delete_react_and_chat_info(self):
        bridge, _bot, channel, _ = _make_bridge()
        assert (await bridge.execute_outbound({"op": "typing", "chat_id": "100"}))["success"] is True
        assert channel.typing_calls == 1

        assert (
            await bridge.execute_outbound({"op": "react", "chat_id": "100", "message_id": "7", "emoji": "👀"})
        )["success"] is True
        assert channel.partials[7].reactions_added == ["👀"]

        assert (
            await bridge.execute_outbound(
                {"op": "react", "chat_id": "100", "message_id": "7", "emoji": "👀", "remove": True}
            )
        )["success"] is True
        assert channel.partials[7].reactions_removed == ["👀"]

        info = await bridge.execute_outbound({"op": "get_chat_info", "chat_id": "100"})
        assert info["chat_info"] == {"name": "TestGuild / #ai-chat", "type": "group"}

        assert (
            await bridge.execute_outbound({"op": "delete", "chat_id": "100", "message_id": "7"})
        )["success"] is True
        assert channel.partials[7].deleted is True

    @pytest.mark.asyncio
    async def test_prompt_renders_discord_buttons_with_hp1_tokens(self):
        bridge, _bot, channel, _ = _make_bridge()
        res = await bridge.execute_outbound(
            {
                "op": "prompt",
                "chat_id": "100",
                "prompt_id": "abc.1234",
                "content": "Approve?",
                "options": [
                    {"id": "once", "label": "Approve Once", "style": "primary"},
                    {"id": "deny", "label": "Deny", "style": "danger"},
                ],
            }
        )
        assert res["success"] is True
        view = channel.sent[-1]["view"]
        assert isinstance(view, discord.ui.View)
        tokens = [decode_prompt_token(btn.custom_id) for btn in view.children]
        assert tokens == [("abc.1234", "once"), ("abc.1234", "deny")]

    @pytest.mark.asyncio
    async def test_send_media_from_local_media_store(self):
        bridge, _bot, channel, store = _make_bridge()
        item = store.put(b"PNG-BYTES", "image/png", "chart.png")
        res = await bridge.execute_outbound(
            {
                "op": "send_media",
                "chat_id": "100",
                "media_kind": "image",
                "source_url": f"http://127.0.0.1:42356/relay/media/{item.id}",
                "content": "Here is your chart",
            }
        )
        assert res["success"] is True
        sent = channel.sent[0]
        assert sent["content"] == "Here is your chart"
        assert sent["file"].filename == "chart.png"

    @pytest.mark.asyncio
    async def test_thread_create_and_no_clobber_rename(self):
        bridge, bot, _channel, _ = _make_bridge()
        created = await bridge.execute_outbound(
            {"op": "thread_create", "chat_id": "100", "thread_name": "Initial Name", "message_id": "55"}
        )
        assert created["success"] is True
        tid = created["thread_id"]
        assert tid == "55"

        # Rename succeeds while title matches initial connector-created name
        renamed = await bridge.execute_outbound(
            {
                "op": "thread_rename",
                "chat_id": "100",
                "message_id": tid,
                "thread_name": "Semantic Title",
                "only_if_connector_created": True,
            }
        )
        assert renamed["success"] is True
        assert bot.get_channel(55).name == "Semantic Title"

        # Simulate manual rename by a user -> guarded rename refuses
        bot.get_channel(55).name = "User Renamed"
        refused = await bridge.execute_outbound(
            {
                "op": "thread_rename",
                "chat_id": "100",
                "message_id": tid,
                "thread_name": "Should Not Overwrite",
                "only_if_connector_created": True,
            }
        )
        assert refused["success"] is False


class TestBridgeInboundAndSlash:
    def test_derive_thread_name_and_slash_subcommand_limit(self):
        assert derive_thread_name("   hello `world`   test  ") == "hello world test"
        assert derive_thread_name("") == "Hermes conversation"
        assert len(SlashCommands.hermes_slash.commands) == 24
        assert len(SlashCommands.hermes_slash.commands) <= 25

    def test_build_message_event_with_attachments_and_reply(self):
        bridge, _bot, channel, _ = _make_bridge()
        msg = types.SimpleNamespace(
            id=777,
            channel=channel,
            guild=channel.guild,
            author=types.SimpleNamespace(id=42, display_name="Ray", name="ray"),
            attachments=[
                types.SimpleNamespace(
                    url="https://cdn.discordapp.com/attachments/1/2/img.png",
                    content_type="image/png",
                    size=1234,
                    filename="img.png",
                )
            ],
            reference=types.SimpleNamespace(
                message_id=700,
                resolved=types.SimpleNamespace(
                    content="Earlier prompt",
                    author=types.SimpleNamespace(id=999, display_name="RedBot", name="RedBot"),
                ),
            ),
        )
        ev = bridge.build_message_event(
            msg,
            cleaned_text="Check this image",
            is_command=False,
            context=[{"text": "nearby msg", "source": {"user_id": "2", "user_name": "Bob"}}],
        )
        assert ev["message_type"] == "image"
        assert ev["source"]["platform"] == "discord"
        assert ev["source"]["scope_id"] == "10"
        assert ev["reply_to"]["is_own"] is True
        assert ev["media"][0]["kind"] == "image"
        assert ev["context"][0]["text"] == "nearby msg"
        assert "profile" not in ev["source"]

    def test_profile_stamping_on_message_slash_and_prompt_events(self):
        bridge, _bot, channel, _ = _make_bridge()
        user = types.SimpleNamespace(id=42, display_name="Ray", name="ray")
        msg = types.SimpleNamespace(
            id=778,
            channel=channel,
            guild=channel.guild,
            author=user,
            attachments=[],
            reference=None,
        )
        untagged = bridge.build_message_event(msg, cleaned_text="hi", is_command=False, profile="   ")
        assert "profile" not in untagged["source"]

        tagged = bridge.build_message_event(msg, cleaned_text="hi", is_command=False, profile=" SandBox ")
        assert tagged["source"]["profile"] == "sandbox"

        interaction = types.SimpleNamespace(
            id=888,
            guild_id=channel.guild.id,
            channel=channel,
            user=user,
            message=types.SimpleNamespace(id=887),
        )
        slash_ev = bridge.build_interaction_command_event(interaction, "/status", profile="default")
        assert slash_ev["source"]["profile"] == "default"

        prompt_ev = bridge.build_prompt_response_event(interaction, "p1", "once", profile="sandbox")
        assert prompt_ev["source"]["profile"] == "sandbox"

        untagged_slash = bridge.build_interaction_command_event(interaction, "/status")
        assert "profile" not in untagged_slash["source"]
