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
    def __init__(self, cid: int, guild=None):
        self.id = cid
        self.guild = guild
        self.parent_id = None
        self.sent = []
        self.threads_created = 0

    async def send(self, content=None, **kwargs):
        self.sent.append({"content": content, **kwargs})
        return types.SimpleNamespace(id=len(self.sent) + 900)


class _FakeMessage:
    def __init__(self, mid: int, author, channel, content: str):
        self.id = mid
        self.author = author
        self.channel = channel
        self.guild = channel.guild
        self.content = content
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


def _make_world(policy: EconomyPolicy, *, global_bank: bool = False, balance: int = 100, dm_policy=None):
    guild = types.SimpleNamespace(id=1, name="Test Guild")
    channel = _FakeChannel(100, guild=guild)
    member = types.SimpleNamespace(
        id=42,
        bot=False,
        display_name="Alice",
        name="alice",
        guild=guild,
        roles=[types.SimpleNamespace(id=7)],
    )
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
    bridge = EconomyBridge(
        bot=bot,
        config=config,
        get_guild_economy_policy=lambda _gid: policy,
        get_dm_economy_policy=lambda: dm_policy or EconomyPolicy(),
        get_webhook_event_count=lambda: webhook_counter["count"],
        bank_module=bank,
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
