"""Async tests for EconomyBridge billing, balance gates, and fallback metering."""

import asyncio
import types

import discord
import pytest

from hermes.economy import EconomyPolicy
from hermes.economy_bridge import EconomyBridge
from hermes.listener import HermesListener


class _FakeBank:
    def __init__(self, *, global_bank: bool = False, balances=None, currency: str = "credits"):
        self.global_bank = global_bank
        self.balances = dict(balances or {})
        self.currency = currency
        self.withdrawals = []

    async def is_global(self) -> bool:
        return self.global_bank

    async def get_currency_name(self, _guild=None) -> str:
        return self.currency

    def _key(self, target):
        guild = getattr(target, "guild", None)
        gid = None if self.global_bank or guild is None else guild.id
        return (gid, target.id)

    async def get_balance(self, target) -> int:
        if not self.global_bank and getattr(target, "guild", None) is None:
            raise RuntimeError("Local bank requires Member")
        return int(self.balances.get(self._key(target), 0))

    async def withdraw_credits(self, target, amount: int) -> int:
        bal = await self.get_balance(target)
        if amount < 0:
            raise ValueError("Negative withdrawal")
        if amount > bal:
            raise ValueError("Insufficient funds")
        new_bal = bal - amount
        self.balances[self._key(target)] = new_bal
        self.withdrawals.append((self._key(target), amount, new_bal))
        return new_bal


class _FakeConfValue:
    def __init__(self, initial=0):
        self._val = initial

    async def __call__(self):
        return self._val

    async def set(self, val):
        self._val = val


class _FakeStatsGroup:
    def __init__(self, defaults):
        for k, v in defaults.items():
            setattr(self, k, _FakeConfValue(v))


class _FakeConfig:
    def __init__(self):
        self._guilds = {}
        self._members = {}
        self._users = {}

    def guild_from_id(self, guild_id: int):
        return self._guilds.setdefault(
            int(guild_id),
            _FakeStatsGroup(
                {
                    "economy_total_turns": 0,
                    "economy_total_credits": 0,
                    "economy_total_input_tokens": 0,
                    "economy_total_output_tokens": 0,
                    "economy_total_cache_read_tokens": 0,
                    "economy_total_api_calls": 0,
                }
            ),
        )

    def member_from_ids(self, guild_id: int, user_id: int):
        return self._members.setdefault(
            (int(guild_id), int(user_id)),
            _FakeStatsGroup(
                {
                    "turns": 0,
                    "credits_spent": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cache_read_tokens": 0,
                    "api_calls": 0,
                    "last_charged_at": 0,
                }
            ),
        )

    def user_from_id(self, user_id: int):
        return self._users.setdefault(
            int(user_id),
            _FakeStatsGroup(
                {
                    "dm_turns": 0,
                    "dm_credits_spent": 0,
                    "dm_input_tokens": 0,
                    "dm_output_tokens": 0,
                    "dm_cache_read_tokens": 0,
                    "dm_api_calls": 0,
                    "dm_last_charged_at": 0,
                }
            ),
        )


class _FakeChannel:
    def __init__(self, cid: int, guild=None, name: str = "general"):
        self.id = cid
        self.guild = guild
        self.name = name
        self.parent_id = None
        self.sent = []
        self.threads_created = 0

    async def send(self, content=None, **kwargs):
        self.sent.append({"content": content, **kwargs})
        return types.SimpleNamespace(id=len(self.sent) + 900)


class _FakeMessage:
    def __init__(self, mid: int, author, channel, content: str, jump_url: str = ""):
        self.id = mid
        self.author = author
        self.channel = channel
        self.guild = channel.guild
        self.content = content
        self.jump_url = jump_url or f"https://discord.com/channels/{getattr(channel.guild, 'id', '@me')}/{channel.id}/{mid}"
        self.attachments = []
        self.mentions = []
        self.role_mentions = []
        self.mention_everyone = False
        self.reference = None
        self.type = discord.MessageType.default
        self.replies = []
        self.reactions = []

    async def reply(self, content=None, **kwargs):
        self.replies.append({"content": content, **kwargs})
        return types.SimpleNamespace(id=self.id + 1000)

    async def add_reaction(self, emoji: str):
        self.reactions.append(emoji)

    async def create_thread(self, name: str):
        self.channel.threads_created += 1
        return types.SimpleNamespace(id=8888, name=name)


class _FakeMember:
    def __init__(self, uid: int, guild=None, role_ids=(7,)):
        self.id = uid
        self.bot = False
        self.display_name = "Alice"
        self.name = "alice"
        self.guild = guild
        self.roles = [types.SimpleNamespace(id=rid) for rid in role_ids]
        self.dm_sent = []
        self.dm_error = None

    async def send(self, content=None, **kwargs):
        if self.dm_error is not None:
            raise self.dm_error
        self.dm_sent.append({"content": content, **kwargs})
        return types.SimpleNamespace(id=7000 + len(self.dm_sent))


def _make_world(
    policy: EconomyPolicy,
    *,
    global_bank: bool = False,
    balance: int = 100,
    dm_policy=None,
    post_llm_grace_seconds: float | None = None,
):
    guild = types.SimpleNamespace(id=1, name="Test Guild")
    channel = _FakeChannel(100, guild=guild)
    member = _FakeMember(42, guild=guild)
    guild.get_member = lambda uid: member if uid == 42 else None
    bot = types.SimpleNamespace(
        user=types.SimpleNamespace(id=999),
        get_guild=lambda gid: guild if gid == 1 else None,
        get_channel=lambda cid: channel if cid == 100 else None,
        get_user=lambda uid: member if uid == 42 else None,
        is_owner=lambda _u: asyncio.sleep(0, result=False),
    )
    bank = _FakeBank(
        global_bank=global_bank,
        balances={(None if global_bank else 1, 42): balance},
    )
    config = _FakeConfig()
    webhook_counter = {"count": 0}
    kwargs = {}
    if post_llm_grace_seconds is not None:
        kwargs["post_llm_grace_seconds"] = post_llm_grace_seconds
    bridge = EconomyBridge(
        bot=bot,
        config=config,
        get_guild_economy_policy=lambda _gid: policy,
        get_dm_economy_policy=lambda: dm_policy or EconomyPolicy(),
        get_webhook_event_count=lambda: webhook_counter["count"],
        bank_module=bank,
        **kwargs,
    )
    return bot, guild, channel, member, bank, config, webhook_counter, bridge


class TestEconomyBridge:
    @pytest.mark.asyncio
    async def test_precheck_blocks_insufficient_balance_before_auto_thread(self):
        policy = EconomyPolicy(enabled=True, min_balance=20, base_cost=5)
        bot, guild, channel, member, _bank, _cfg, _wc, econ_bridge = _make_world(policy, balance=10)

        class _DummyCog(HermesListener):
            def __init__(self):
                self.bot = bot
                self.economy_bridge = econ_bridge
                self.relay_server = types.SimpleNamespace(is_connected=True, buffered_only=False)

            async def refresh_guild_policy(self, _gid):
                from hermes.policy import GuildPolicy

                return GuildPolicy(enabled=True, allow_all_users=True, require_mention=False, auto_thread=True)

            async def resolve_profile_for_scope(self, **_kw):
                return None

        cog = _DummyCog()
        msg = _FakeMessage(55, member, channel, "hello hermes")
        await cog._handle_guild_message(msg)

        assert channel.threads_created == 0
        assert len(msg.replies) == 1
        assert "Insufficient balance" in msg.replies[0]["content"]
        assert "20 credits" in msg.replies[0]["content"]
        await econ_bridge.close()

    @pytest.mark.asyncio
    async def test_exemptions_and_free_commands(self):
        policy = EconomyPolicy(enabled=True, min_balance=50, exempt_owners=True, exempt_roles=(7,))
        _bot, guild, _channel, member, _bank, _cfg, _wc, bridge = _make_world(policy, balance=0)

        # Exempt via role 7
        ok, refusal, tracked = await bridge.precheck_turn(
            user=member, guild=guild, is_owner=False, role_ids=[7], is_command=False, command_text="hi"
        )
        assert ok is True and refusal is None and tracked is None

        # Non-exempt user blocked on normal chat, allowed free on /status, billed on /btw
        ok2, refusal2, _ = await bridge.precheck_turn(
            user=member, guild=guild, is_owner=False, role_ids=[99], is_command=False, command_text="hi"
        )
        assert ok2 is False and "50 credits" in refusal2

        ok3, refusal3, tracked3 = await bridge.precheck_turn(
            user=member, guild=guild, is_owner=False, role_ids=[99], is_command=True, command_text="/status"
        )
        assert ok3 is True and refusal3 is None and tracked3 is None

        ok4, refusal4, _ = await bridge.precheck_turn(
            user=member, guild=guild, is_owner=False, role_ids=[99], is_command=True, command_text="/btw hi"
        )
        assert ok4 is False and refusal4 is not None
        await bridge.close()

    @pytest.mark.asyncio
    async def test_exact_webhook_settlement_updates_stats_and_notifies(self):
        policy = EconomyPolicy(
            enabled=True,
            base_cost=1,
            credits_per_1k_input=2.0,
            credits_per_1k_output=5.0,
            credits_per_1k_cache_read=0.1,
            notify_mode="reply",
        )
        _bot, guild, channel, member, bank, config, wc, bridge = _make_world(policy, balance=100)
        wc["count"] = 1

        turn = bridge.register_turn(
            message_id=501,
            user_id=42,
            guild_id=1,
            channel_id=100,
            profile="default",
            prompt_text="write tests",
            input_chars=11,
            policy=policy,
            message_obj=_FakeMessage(501, member, channel, "write tests"),
            user_obj=member,
        )
        await bridge.handle_usage_webhook(
            {
                "hook_event_name": "pre_llm_call",
                "delivery_id": "d1",
                "profile": "default",
                "session_id": "s1",
                "extra": {"platform": "relay", "sender_id": "42", "turn_id": "ht1", "user_message": "write tests"},
            }
        )
        await bridge.handle_usage_webhook(
            {
                "hook_event_name": "post_api_request",
                "delivery_id": "d2",
                "profile": "default",
                "session_id": "s1",
                "extra": {
                    "platform": "relay",
                    "turn_id": "ht1",
                    "api_request_id": "req1",
                    "usage": {"input_tokens": 1000, "output_tokens": 400, "cache_read_tokens": 1000},
                },
            }
        )
        # Cost = base 1 + 1000*2/1000 + 400*5/1000 + 1000*0.1/1000 = 1 + 2 + 2 + 0.1 = 5.1 -> ceil = 6
        await bridge.handle_usage_webhook(
            {
                "hook_event_name": "post_llm_call",
                "delivery_id": "d3",
                "profile": "default",
                "session_id": "s1",
                "extra": {"platform": "relay", "turn_id": "ht1"},
            }
        )
        await asyncio.sleep(0.05)

        assert turn.settled is True
        assert await bank.get_balance(member) == 94
        assert len(channel.sent) == 1
        assert "Charged **6 credits**" in channel.sent[0]["content"]
        assert "Balance: **94 credits**" in channel.sent[0]["content"]

        # Subsequent outbound notification must NOT double-charge
        bridge.on_outbound_sent("100", "send", "final answer", {"reply_to_message_id": "501"}, {"success": True, "message_id": "900"})
        await asyncio.sleep(0.05)
        assert await bank.get_balance(member) == 94

        mconf = config.member_from_ids(1, 42)
        assert await mconf.turns() == 1
        assert await mconf.credits_spent() == 6
        assert await mconf.input_tokens() == 1000
        assert await mconf.output_tokens() == 400
        assert await config.guild_from_id(1).economy_total_credits() == 6
        await bridge.close()

    @pytest.mark.asyncio
    async def test_balance_clamping_reaction_mode_and_fallback_estimate(self):
        policy = EconomyPolicy(
            enabled=True,
            credits_per_1k_input=10.0,
            credits_per_1k_output=10.0,
            min_charge=5,
            notify_mode="reaction",
            usage_mode="estimate_only",
        )
        _bot, _guild, channel, member, bank, _cfg, _wc, bridge = _make_world(policy, balance=3)
        msg = _FakeMessage(601, member, channel, "abcd" * 200)  # 800 chars -> 200 tokens

        turn = bridge.register_turn(
            message_id=601,
            user_id=42,
            guild_id=1,
            channel_id=100,
            profile="default",
            prompt_text=msg.content,
            input_chars=len(msg.content),
            policy=policy,
            message_obj=msg,
            user_obj=member,
        )
        # Streaming send + edit replaces output_chars rather than adding
        bridge.correlator.record_outbound("100", "send", "draft", {"reply_to_message_id": "601"}, {"success": True, "message_id": "b1"})
        bridge.correlator.record_outbound("100", "edit", "abcd" * 100, {}, {"success": True, "message_id": "b1"})
        res = await bridge.settle_turn(turn.local_turn_id)

        assert res["expected"] == 5
        assert res["charged"] == 3
        assert res["source"] == "estimate"
        assert await bank.get_balance(member) == 0
        assert msg.reactions == ["\U0001fa99"]
        await bridge.close()

    @pytest.mark.asyncio
    async def test_dm_local_vs_global_bank_and_concurrent_lock(self):
        dm_policy = EconomyPolicy(
            enabled=True,
            min_charge=3,
            base_cost=3,
            credits_per_1k_input=0.0,
            credits_per_1k_output=0.0,
            notify_mode="off",
        )
        # Local bank skips DM billing safely
        _bot, _g, _c, _m, local_bank, _cfg, _wc, local_bridge = _make_world(
            EconomyPolicy(), global_bank=False, balance=10, dm_policy=dm_policy
        )
        dm_user = types.SimpleNamespace(id=42, display_name="Alice")
        ok, refusal, tracked = await local_bridge.precheck_turn(
            user=dm_user, guild=None, is_owner=False, role_ids=(), is_command=False, command_text="hi"
        )
        assert ok is True and refusal is None and tracked is None
        await local_bridge.close()

        # Global bank bills DMs and serializes concurrent turns under account lock
        _bot2, _g2, _c2, _m2, global_bank, cfg2, _wc2, global_bridge = _make_world(
            EconomyPolicy(), global_bank=True, balance=5, dm_policy=dm_policy
        )
        t1 = global_bridge.register_turn(
            message_id=701,
            user_id=42,
            guild_id=None,
            channel_id=9001,
            profile="default",
            prompt_text="p1",
            input_chars=2,
            policy=dm_policy,
            user_obj=dm_user,
        )
        t2 = global_bridge.register_turn(
            message_id=702,
            user_id=42,
            guild_id=None,
            channel_id=9001,
            profile="default",
            prompt_text="p2",
            input_chars=2,
            policy=dm_policy,
            user_obj=dm_user,
        )
        r1, r2 = await asyncio.gather(
            global_bridge.settle_turn(t1.local_turn_id),
            global_bridge.settle_turn(t2.local_turn_id),
        )
        assert sorted([r1["charged"], r2["charged"]]) == [2, 3]
        assert await global_bank.get_balance(dm_user) == 0
        assert await cfg2.user_from_id(42).dm_credits_spent() == 5
        await global_bridge.close()

    @pytest.mark.asyncio
    async def test_webhook_only_and_estimate_only_modes(self):
        # webhook_only skips settlement when no exact usage arrived
        wh_only = EconomyPolicy(enabled=True, base_cost=5, usage_mode="webhook_only", notify_mode="off")
        _bot, _g, _c, member, bank, _cfg, _wc, wh_bridge = _make_world(wh_only, balance=50)
        t_wh = wh_bridge.register_turn(
            message_id=801,
            user_id=42,
            guild_id=1,
            channel_id=100,
            profile="default",
            prompt_text="hi",
            input_chars=2,
            policy=wh_only,
            user_obj=member,
        )
        wh_bridge.on_outbound_sent("100", "send", "hello there", {"reply_to_message_id": "801"}, {"success": True, "message_id": "b801"})
        assert "801" not in wh_bridge._settle_tasks
        assert await wh_bridge.settle_turn(t_wh.local_turn_id) is None
        assert await bank.get_balance(member) == 50
        await wh_bridge.close()

        # estimate_only uses char estimates even if exact webhook usage arrived
        est_only = EconomyPolicy(
            enabled=True,
            credits_per_1k_input=1000.0,
            credits_per_1k_output=1000.0,
            usage_mode="estimate_only",
            notify_mode="off",
        )
        _bot2, _g2, _c2, member2, bank2, _cfg2, _wc2, est_bridge = _make_world(est_only, balance=100)
        t_est = est_bridge.register_turn(
            message_id=802,
            user_id=42,
            guild_id=1,
            channel_id=100,
            profile="default",
            prompt_text="abcd",  # 4 chars -> 1 token
            input_chars=4,
            policy=est_only,
            user_obj=member2,
        )
        await est_bridge.handle_usage_webhook(
            {
                "hook_event_name": "pre_llm_call",
                "delivery_id": "ew-1",
                "profile": "default",
                "session_id": "se-1",
                "extra": {"platform": "relay", "sender_id": "42", "turn_id": "hte-1", "user_message": "abcd"},
            }
        )
        await est_bridge.handle_usage_webhook(
            {
                "hook_event_name": "post_api_request",
                "delivery_id": "ew-2",
                "profile": "default",
                "session_id": "se-1",
                "extra": {
                    "platform": "relay",
                    "turn_id": "hte-1",
                    "api_request_id": "req-e1",
                    "usage": {"input_tokens": 50000, "output_tokens": 50000},
                },
            }
        )
        est_bridge.correlator.record_outbound(
            "100", "send", "efghijkl", {"reply_to_message_id": "802"}, {"success": True, "message_id": "b802"}  # 8 chars -> 2 tokens
        )
        res = await est_bridge.settle_turn(t_est.local_turn_id)
        assert res["source"] == "estimate"
        assert res["charged"] == 3  # 1 in + 2 out tokens @ 1 credit/tok
        assert await bank2.get_balance(member2) == 97
        await est_bridge.close()

    @pytest.mark.asyncio
    async def test_dm_notify_mode_sends_dm_and_falls_back_to_reaction(self):
        policy = EconomyPolicy(
            enabled=True,
            base_cost=6,
            credits_per_1k_input=0.0,
            credits_per_1k_output=0.0,
            notify_mode="dm",
            usage_mode="estimate_only",
        )
        _bot, _guild, channel, member, bank, _cfg, _wc, bridge = _make_world(policy, balance=100)
        msg1 = _FakeMessage(901, member, channel, "hello")
        t1 = bridge.register_turn(
            message_id=901,
            user_id=42,
            guild_id=1,
            channel_id=100,
            profile="default",
            prompt_text="hello",
            input_chars=5,
            policy=policy,
            message_obj=msg1,
            user_obj=member,
        )
        bridge.correlator.record_outbound("100", "send", "world", {"reply_to_message_id": "901"}, {"success": True, "message_id": "b901"})
        await bridge.settle_turn(t1.local_turn_id)

        assert await bank.get_balance(member) == 94
        assert channel.sent == []
        assert len(member.dm_sent) == 1
        assert "Charged **6 credits**" in member.dm_sent[0]["content"]
        assert "Balance: **94 credits**" in member.dm_sent[0]["content"]
        assert "#general (Test Guild)" in member.dm_sent[0]["content"]
        assert msg1.jump_url in member.dm_sent[0]["content"]

        # When DMs are disabled (403 Forbidden), fall back to coin reaction without leaking to channel
        member.dm_error = discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "DMs disabled")
        msg2 = _FakeMessage(902, member, channel, "hello again")
        t2 = bridge.register_turn(
            message_id=902,
            user_id=42,
            guild_id=1,
            channel_id=100,
            profile="default",
            prompt_text="hello again",
            input_chars=11,
            policy=policy,
            message_obj=msg2,
            user_obj=member,
        )
        bridge.correlator.record_outbound("100", "send", "ok", {"reply_to_message_id": "902"}, {"success": True, "message_id": "b902"})
        await bridge.settle_turn(t2.local_turn_id)

        assert channel.sent == []
        assert msg2.reactions == ["\U0001fa99"]
        await bridge.close()

    @pytest.mark.asyncio
    async def test_button_notify_mode_renders_ephemeral_receipt_locked_to_user(self):
        policy = EconomyPolicy(
            enabled=True,
            base_cost=6,
            credits_per_1k_input=0.0,
            credits_per_1k_output=0.0,
            notify_mode="button",
            usage_mode="estimate_only",
        )
        bot, _guild, channel, member, _bank, _cfg, _wc, bridge = _make_world(policy, balance=100)
        msg = _FakeMessage(910, member, channel, "check")
        turn = bridge.register_turn(
            message_id=910,
            user_id=42,
            guild_id=1,
            channel_id=100,
            profile="default",
            prompt_text="check",
            input_chars=5,
            policy=policy,
            message_obj=msg,
            user_obj=member,
        )
        bridge.correlator.record_outbound("100", "send", "done", {"reply_to_message_id": "910"}, {"success": True, "message_id": "b910"})
        await bridge.settle_turn(turn.local_turn_id)

        assert len(channel.sent) == 1
        posted = channel.sent[0]
        assert "Private receipt for <@42>" in posted["content"]
        assert "credits" not in posted["content"]
        assert "94" not in posted["content"]
        view = posted["view"]
        assert isinstance(view, discord.ui.View)
        assert len(view.children) == 1
        custom_id = view.children[0].custom_id
        assert custom_id == f"he1:{turn.local_turn_id}"

        class _FakeResponse:
            def __init__(self):
                self.messages = []

            async def send_message(self, content=None, **kwargs):
                self.messages.append({"content": content, **kwargs})

        class _DummyCog(HermesListener):
            def __init__(self):
                self.bot = bot
                self.economy_bridge = bridge

        cog = _DummyCog()

        # Charged user sees full ephemeral receipt
        owner_inter = types.SimpleNamespace(
            type=discord.InteractionType.component,
            user=types.SimpleNamespace(id=42),
            data={"custom_id": custom_id},
            response=_FakeResponse(),
        )
        await cog.on_interaction(owner_inter)
        assert len(owner_inter.response.messages) == 1
        assert owner_inter.response.messages[0]["ephemeral"] is True
        assert "Charged **6 credits**" in owner_inter.response.messages[0]["content"]
        assert "Balance: **94 credits**" in owner_inter.response.messages[0]["content"]

        # Another user cannot inspect the receipt
        other_inter = types.SimpleNamespace(
            type=discord.InteractionType.component,
            user=types.SimpleNamespace(id=99),
            data={"custom_id": custom_id},
            response=_FakeResponse(),
        )
        await cog.on_interaction(other_inter)
        assert other_inter.response.messages[0]["ephemeral"] is True
        assert "Only the user who was charged" in other_inter.response.messages[0]["content"]

        # Expired or unknown receipt ID responds gracefully ephemerally
        expired_inter = types.SimpleNamespace(
            type=discord.InteractionType.component,
            user=types.SimpleNamespace(id=42),
            data={"custom_id": "he1:0123456789abcdef"},
            response=_FakeResponse(),
        )
        await cog.on_interaction(expired_inter)
        assert expired_inter.response.messages[0]["ephemeral"] is True
        assert "expired or is no longer available" in expired_inter.response.messages[0]["content"]
        await bridge.close()

    @pytest.mark.asyncio
    async def test_private_modes_in_direct_dm_send_directly_without_button(self):
        for mode in ("dm", "button"):
            dm_policy = EconomyPolicy(
                enabled=True,
                base_cost=4,
                credits_per_1k_input=0.0,
                credits_per_1k_output=0.0,
                notify_mode=mode,
                usage_mode="estimate_only",
            )
            bot, _g, _c, _m, bank, _cfg, _wc, bridge = _make_world(
                EconomyPolicy(), global_bank=True, balance=20, dm_policy=dm_policy
            )
            dm_chan = _FakeChannel(9001, guild=None, name="DM")
            bot.get_channel = lambda cid, dc=dm_chan: dc if cid == 9001 else None
            dm_user = _FakeMember(42, guild=None)

            turn = bridge.register_turn(
                message_id=920,
                user_id=42,
                guild_id=None,
                channel_id=9001,
                profile="default",
                prompt_text="hi",
                input_chars=2,
                policy=dm_policy,
                user_obj=dm_user,
            )
            bridge.correlator.record_outbound("9001", "send", "hello", {"reply_to_message_id": "920"}, {"success": True, "message_id": "d920"})
            await bridge.settle_turn(turn.local_turn_id)

            assert await bank.get_balance(dm_user) == 16
            assert len(dm_chan.sent) == 1
            assert "view" not in dm_chan.sent[0]
            assert "Charged **4 credits**" in dm_chan.sent[0]["content"]
            assert "Balance: **16 credits**" in dm_chan.sent[0]["content"]
            await bridge.close()

    @pytest.mark.asyncio
    async def test_private_insufficient_balance_refusal_hides_balance_in_guild(self):
        for mode in ("dm", "button"):
            policy = EconomyPolicy(enabled=True, min_balance=20, base_cost=5, notify_mode=mode)
            bot, _guild, channel, member, _bank, _cfg, _wc, econ_bridge = _make_world(policy, balance=10)

            class _DummyCog(HermesListener):
                def __init__(self):
                    self.bot = bot
                    self.economy_bridge = econ_bridge
                    self.relay_server = types.SimpleNamespace(is_connected=True, buffered_only=False)

                async def refresh_guild_policy(self, _gid):
                    from hermes.policy import GuildPolicy

                    return GuildPolicy(enabled=True, allow_all_users=True, require_mention=False, auto_thread=True)

                async def resolve_profile_for_scope(self, **_kw):
                    return None

            cog = _DummyCog()
            msg1 = _FakeMessage(930, member, channel, "hello hermes")
            await cog._handle_guild_message(msg1)

            # Successful DM keeps public channel clean while telling user their balance privately
            assert msg1.replies == []
            assert channel.sent == []
            assert len(member.dm_sent) == 1
            assert "20 credits" in member.dm_sent[0]["content"]
            assert "10 credits" in member.dm_sent[0]["content"]
            assert msg1.jump_url in member.dm_sent[0]["content"]

            # When DMs are closed, public reply omits the user's current balance
            member.dm_error = discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "DMs disabled")
            msg2 = _FakeMessage(931, member, channel, "hello again")
            await cog._handle_guild_message(msg2)

            assert len(msg2.replies) == 1
            assert "20 credits" in msg2.replies[0]["content"]
            assert "current balance" not in msg2.replies[0]["content"]
            assert "10 credits" not in msg2.replies[0]["content"]
            await econ_bridge.close()

    @pytest.mark.asyncio
    async def test_multi_step_agent_turn_accumulates_all_api_calls_and_waits_for_completion(self):
        policy = EconomyPolicy(
            enabled=True,
            base_cost=0,
            credits_per_1k_input=10.0,
            credits_per_1k_output=10.0,
            credits_per_1k_cache_read=0.0,
            min_charge=1,
            notify_mode="button",
            usage_mode="auto",
        )
        _bot, _guild, channel, member, bank, config, wc, bridge = _make_world(
            policy,
            balance=1000,
            post_llm_grace_seconds=0.5,
        )
        wc["count"] = 1
        msg = _FakeMessage(950, member, channel, "run multi-step research")
        turn = bridge.register_turn(
            message_id=950,
            user_id=42,
            guild_id=1,
            channel_id=100,
            profile="discord",
            prompt_text="run multi-step research",
            input_chars=23,
            policy=policy,
            message_obj=msg,
            user_obj=member,
        )

        # 👀 in-progress reaction starts the Relay turn
        bridge.on_outbound_sent(
            "100",
            "react",
            "\U0001f440",
            {"message_id": "950", "emoji": "\U0001f440", "remove": False},
            {"success": True},
        )
        await bridge.handle_usage_webhook(
            {
                "hook_event_name": "pre_llm_call",
                "delivery_id": "ms-1",
                "profile": "discord",
                "session_id": "sess-ms",
                "extra": {
                    "platform": "relay",
                    "sender_id": "42",
                    "turn_id": "ht-ms",
                    "user_message": "run multi-step research",
                },
            }
        )
        # First API call (tool selection)
        await bridge.handle_usage_webhook(
            {
                "hook_event_name": "post_api_request",
                "delivery_id": "ms-2",
                "profile": "discord",
                "session_id": "sess-ms",
                "extra": {
                    "platform": "relay",
                    "turn_id": "ht-ms",
                    "api_request_id": "req-1",
                    "usage": {"input_tokens": 1000, "output_tokens": 200},
                },
            }
        )
        # Mid-turn typing and progress updates must not settle early
        bridge.on_outbound_sent("100", "typing", "", {}, {"success": True})
        bridge.on_outbound_sent(
            "100",
            "send",
            "Searching web...",
            {"reply_to_message_id": "950"},
            {"success": True, "message_id": "bot-prog"},
        )
        await asyncio.sleep(0.05)
        assert turn.settled is False
        assert channel.sent == []

        # Second and third API calls
        await bridge.handle_usage_webhook(
            {
                "hook_event_name": "post_api_request",
                "delivery_id": "ms-3",
                "profile": "discord",
                "session_id": "sess-ms",
                "extra": {
                    "platform": "relay",
                    "turn_id": "ht-ms",
                    "api_request_id": "req-2",
                    "usage": {"input_tokens": 1500, "output_tokens": 300},
                },
            }
        )
        await bridge.handle_usage_webhook(
            {
                "hook_event_name": "post_api_request",
                "delivery_id": "ms-4",
                "profile": "discord",
                "session_id": "sess-ms",
                "extra": {
                    "platform": "relay",
                    "turn_id": "ht-ms",
                    "api_request_id": "req-3",
                    "usage": {"input_tokens": 2000, "output_tokens": 1000},
                },
            }
        )
        assert turn.settled is False

        # post_llm_call arrives slightly before Discord finishes delivering final reply + ✅
        await bridge.handle_usage_webhook(
            {
                "hook_event_name": "post_llm_call",
                "delivery_id": "ms-5",
                "profile": "discord",
                "session_id": "sess-ms",
                "extra": {"platform": "relay", "turn_id": "ht-ms"},
            }
        )
        await asyncio.sleep(0.05)
        assert turn.settled is False
        assert channel.sent == []

        # Background review spawned right after post_llm_call on same session must be ignored
        bg_res = await bridge.handle_usage_webhook(
            {
                "hook_event_name": "post_api_request",
                "delivery_id": "ms-bg",
                "profile": "discord",
                "session_id": "sess-ms",
                "extra": {
                    "platform": "relay",
                    "origin": "background_review",
                    "turn_id": "ht-bg",
                    "api_request_id": "req-bg",
                    "usage": {"input_tokens": 50000, "output_tokens": 5000},
                },
            }
        )
        assert bg_res["action"] == "ignored"

        # Final answer chunks delivered, followed by ✅ completion reaction -> immediate settle
        bridge.on_outbound_sent(
            "100",
            "send",
            "Final multi-part synthesis",
            {"reply_to_message_id": "950"},
            {"success": True, "message_id": "bot-final"},
        )
        bridge.on_outbound_sent(
            "100",
            "react",
            "\u2705",
            {"message_id": "950", "emoji": "\u2705", "remove": False},
            {"success": True},
        )
        await asyncio.sleep(0.05)

        # Total across 3 API calls: in=4500, out=1500 -> (4500+1500)*10/1000 = 60 credits
        assert turn.settled is True
        assert await bank.get_balance(member) == 940
        assert len(channel.sent) == 1
        assert "Private receipt for <@42>" in channel.sent[0]["content"]
        receipt = bridge.receipt_store.get(turn.local_turn_id)
        assert receipt is not None
        assert "Charged **60 credits**" in receipt.notice_text
        assert "4,500 in / 1,500 out tokens" in receipt.notice_text
        assert await config.member_from_ids(1, 42).api_calls() == 3
        await bridge.close()

    @pytest.mark.asyncio
    async def test_estimate_only_waits_for_completion_reaction_during_multi_step_turn(self):
        policy = EconomyPolicy(
            enabled=True,
            credits_per_1k_input=1000.0,
            credits_per_1k_output=1000.0,
            usage_mode="estimate_only",
            notify_mode="reply",
        )
        _bot, _guild, channel, member, bank, _cfg, _wc, bridge = _make_world(policy, balance=100)
        msg = _FakeMessage(960, member, channel, "abcd")  # 4 chars -> 1 input token
        turn = bridge.register_turn(
            message_id=960,
            user_id=42,
            guild_id=1,
            channel_id=100,
            profile="default",
            prompt_text="abcd",
            input_chars=4,
            policy=policy,
            message_obj=msg,
            user_obj=member,
        )

        # 👀 start + mid-turn send uses long safety timeout rather than settling immediately
        bridge.on_outbound_sent(
            "100",
            "react",
            "\U0001f440",
            {"message_id": "960", "emoji": "\U0001f440", "remove": False},
            {"success": True},
        )
        bridge.on_outbound_sent(
            "100",
            "send",
            "step1",
            {"reply_to_message_id": "960"},
            {"success": True, "message_id": "m1"},
        )
        await asyncio.sleep(0.05)
        assert turn.settled is False

        # Final output + ✅ triggers fast completion settlement (0.5s)
        bridge.on_outbound_sent(
            "100",
            "send",
            "efghijkl",
            {"reply_to_message_id": "960"},
            {"success": True, "message_id": "m2"},
        )
        bridge.on_outbound_sent(
            "100",
            "react",
            "\u2705",
            {"message_id": "960", "emoji": "\u2705", "remove": False},
            {"success": True},
        )
        await asyncio.sleep(0.65)

        assert turn.settled is True
        # input: 4 chars -> 1 tok; output: "step1" (5 -> 2 tok? wait 5+8 chars per msg: 13 chars -> 4 tok)
        assert await bank.get_balance(member) < 100
        assert len(channel.sent) == 1
        await bridge.close()
