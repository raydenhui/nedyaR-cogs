"""Unit tests for pure Economy billing policy, usage correlation, and cost math."""

import hashlib
import hmac

from hermes.economy import (
    EconomyPolicy,
    EconomyReceipt,
    ReceiptStore,
    TokenUsage,
    TurnUsageCorrelator,
    calculate_usage_cost,
    decode_receipt_token,
    encode_receipt_token,
    estimate_tokens_from_chars,
    extract_webhook_usage,
    format_charge_notice,
    format_insufficient_balance_notice,
    is_billable_command,
    is_private_notify_mode,
    is_user_exempt,
    required_balance_for_turn,
    verify_webhook_signature,
)


class TestEconomyPolicyAndExemptions:
    def test_defaults_and_clamping(self):
        default = EconomyPolicy.from_mapping({})
        assert default.enabled is False
        assert default.credits_per_1k_input == 1.0
        assert default.credits_per_1k_output == 4.0
        assert default.credits_per_1k_cache_read == 0.1
        assert default.min_charge == 1
        assert default.max_charge == 0
        assert default.min_balance == 1
        assert default.exempt_owners is True
        assert default.notify_mode == "reply"
        assert default.rounding == "ceil"
        assert default.usage_mode == "auto"
        assert default.chars_per_token == 4.0

        custom = EconomyPolicy.from_mapping(
            {
                "economy_enabled": True,
                "economy_base_cost": -5,
                "economy_credits_per_1k_input": -1.0,
                "economy_credits_per_1k_output": 8.5,
                "economy_notify_mode": "INVALID",
                "economy_rounding": "FLOOR",
                "economy_usage_mode": "WEBHOOK_ONLY",
                "economy_chars_per_token": 0.01,
                "economy_exempt_users": ["123", "bad", 456],
            }
        )
        assert custom.enabled is True
        assert custom.base_cost == 0
        assert custom.credits_per_1k_input == 0.0
        assert custom.credits_per_1k_output == 8.5
        assert custom.notify_mode == "reply"
        assert custom.rounding == "floor"
        assert custom.usage_mode == "webhook_only"
        assert custom.chars_per_token == 0.5
        assert custom.exempt_users == (123, 456)

    def test_for_dm_mapping(self):
        dm_policy = EconomyPolicy.for_dm_mapping(
            {
                "dm_economy_enabled": True,
                "dm_economy_min_balance": 10,
                "dm_economy_notify_mode": "reaction",
            }
        )
        assert dm_policy.enabled is True
        assert dm_policy.min_balance == 10
        assert dm_policy.notify_mode == "reaction"

    def test_is_billable_command(self):
        for free_cmd in ("/new", "/reset", "/status", "/usage", "/stop", "/help", "/model sonnet"):
            assert is_billable_command(free_cmd) is False
            assert is_billable_command(free_cmd, charge_free_commands=True) is True

        for paid_cmd in ("/btw quick question", "/bg long task", "/queue next", "/steer fix", "/retry", "/compress"):
            assert is_billable_command(paid_cmd) is True

        assert is_billable_command("regular prompt") is True
        assert is_billable_command("/custom_quick_cmd") is True

    def test_exemptions_and_required_balance(self):
        policy = EconomyPolicy(
            enabled=True,
            base_cost=10,
            min_balance=5,
            exempt_owners=True,
            exempt_users=(100,),
            exempt_roles=(200,),
        )
        assert is_user_exempt(1, (), is_owner=True, policy=policy) is True
        assert is_user_exempt(100, (), is_owner=False, policy=policy) is True
        assert is_user_exempt(500, (200, 300), is_owner=False, policy=policy) is True
        assert is_user_exempt(500, (300,), is_owner=False, policy=policy) is False

        no_owner_exempt = EconomyPolicy(enabled=True, exempt_owners=False)
        assert is_user_exempt(1, (), is_owner=True, policy=no_owner_exempt) is False

        assert required_balance_for_turn(policy) == 10
        assert required_balance_for_turn(EconomyPolicy(enabled=False, min_balance=50)) == 0

    def test_private_notify_modes_and_receipt_tokens(self):
        dm_policy = EconomyPolicy.from_mapping({"economy_notify_mode": "DM"})
        btn_policy = EconomyPolicy.from_mapping({"economy_notify_mode": "Button"})
        assert dm_policy.notify_mode == "dm"
        assert btn_policy.notify_mode == "button"
        assert is_private_notify_mode("dm") is True
        assert is_private_notify_mode("button") is True
        assert is_private_notify_mode("reply") is False
        assert is_private_notify_mode("reaction") is False
        assert is_private_notify_mode("off") is False

        tok32 = encode_receipt_token("0123456789abcdef0123456789abcdef")
        tok16 = encode_receipt_token("ABCDEF0123456789")
        assert tok32 == "he1:0123456789abcdef0123456789abcdef"
        assert decode_receipt_token(tok32) == "0123456789abcdef0123456789abcdef"
        assert decode_receipt_token(tok16) == "abcdef0123456789"
        assert decode_receipt_token("hp1:prompt1:opt1") is None
        assert decode_receipt_token("he1:short") is None
        assert decode_receipt_token(None) is None

    def test_receipt_store_ttl_and_eviction(self):
        store = ReceiptStore(max_items=2, ttl_seconds=60.0)
        r1 = EconomyReceipt("0123456789abcdef", 1, 10, 20, "r1", created_at=100.0)
        r2 = EconomyReceipt("1123456789abcdef", 1, 10, 20, "r2", created_at=110.0)
        r3 = EconomyReceipt("2123456789abcdef", 1, 10, 20, "r3", created_at=120.0)

        store.put(r1, now=100.0)
        store.put(r2, now=110.0)
        store.put(r3, now=120.0)
        assert len(store) == 2
        assert store.get(r1.receipt_id, now=120.0) is None
        assert store.get(r2.receipt_id, now=169.0) is r2
        # Expired at created_at + ttl (110 + 60 = 170)
        assert store.get(r2.receipt_id, now=170.0) is None
        assert store.get(r3.receipt_id, now=170.0) is r3


class TestCostCalculationAndFormatting:
    def test_exact_cost_without_double_charging_reasoning(self):
        policy = EconomyPolicy(
            enabled=True,
            base_cost=0,
            credits_per_1k_input=1.0,
            credits_per_1k_output=4.0,
            credits_per_1k_cache_read=0.1,
            min_charge=1,
            rounding="ceil",
        )
        # output_tokens=500 already includes reasoning_tokens=300; must NOT add 300 again.
        # cache_write_tokens=200 billed at input rate.
        # (800+200)*1/1000 + 500*4/1000 + 1000*0.1/1000 = 1.0 + 2.0 + 0.1 = 3.1 -> ceil = 4
        usage = TokenUsage(
            input_tokens=800,
            cache_write_tokens=200,
            cache_read_tokens=1000,
            output_tokens=500,
            reasoning_tokens=300,
            api_calls=1,
        )
        calc = calculate_usage_cost(usage, policy)
        assert calc.raw_credits == 3.1
        assert calc.credits == 4

    def test_float_exact_integer_boundary_not_inflated_by_ceil(self):
        # 1000 * 0.3 / 1000 == 0.30000000000000004 without rounding, or 3 * (0.1*1000/1000) == 0.300...
        # Test exact integer product e.g. 1000 * 0.1 / 1000 + 9000 * 0.1 / 1000 = 1.0 cleanly.
        policy = EconomyPolicy(
            enabled=True,
            credits_per_1k_input=0.3,
            credits_per_1k_output=0.7,
            credits_per_1k_cache_read=0.1,
            rounding="ceil",
        )
        usage = TokenUsage(input_tokens=1000, output_tokens=1000, api_calls=1)
        calc = calculate_usage_cost(usage, policy)
        assert calc.raw_credits == 1.0
        assert calc.credits == 1

    def test_rounding_bounds_and_zero_usage(self):
        base = EconomyPolicy(
            enabled=True,
            base_cost=0,
            credits_per_1k_input=1.0,
            credits_per_1k_output=2.0,
            min_charge=2,
            max_charge=10,
        )
        small = TokenUsage(input_tokens=100, output_tokens=100, api_calls=1)  # 0.3 -> min_charge 2
        assert calculate_usage_cost(small, base).credits == 2

        huge = TokenUsage(input_tokens=50000, output_tokens=50000, api_calls=1)  # 150 -> max_charge 10
        assert calculate_usage_cost(huge, base).credits == 10

        zero = TokenUsage()
        assert calculate_usage_cost(zero, base).credits == 0

        mid = TokenUsage(input_tokens=1400, output_tokens=0, api_calls=1)  # 1.4
        assert calculate_usage_cost(mid, EconomyPolicy(min_charge=0, rounding="floor")).credits == 1
        assert calculate_usage_cost(mid, EconomyPolicy(min_charge=0, rounding="round")).credits == 1
        assert calculate_usage_cost(mid, EconomyPolicy(min_charge=0, rounding="ceil")).credits == 2

    def test_estimate_tokens_and_notice_format(self):
        assert estimate_tokens_from_chars(0) == 0
        assert estimate_tokens_from_chars(1) == 1
        assert estimate_tokens_from_chars(8) == 2

        notice = format_charge_notice(
            charged=5,
            expected=5,
            balance=95,
            currency="Gil",
            usage=TokenUsage(input_tokens=1000, output_tokens=500, cache_read_tokens=200, api_calls=1),
        )
        assert notice.startswith("-# ")
        assert "5 Gil" in notice
        assert "1,000 in / 500 out / 200 cached" in notice
        assert "95 Gil" in notice

        capped = format_charge_notice(
            charged=3,
            expected=10,
            balance=0,
            currency="credits",
            usage=TokenUsage(input_tokens=400, output_tokens=800, api_calls=1, source="estimate"),
        )
        assert "capped from 10" in capped
        assert "est ~400 in / 800 out" in capped

        dm_notice = format_charge_notice(
            charged=5,
            expected=5,
            balance=95,
            currency="Gil",
            usage=TokenUsage(input_tokens=100, output_tokens=200, api_calls=1),
            subtext=False,
            context_label="#hermes (Test Guild)",
            context_url="https://discord.com/channels/1/2/3",
        )
        assert dm_notice.startswith("\U0001fa99 Charged **5 Gil**")
        assert "-# #hermes (Test Guild) \u2022 [Jump to message](https://discord.com/channels/1/2/3)" in dm_notice

        with_bal = format_insufficient_balance_notice(required=20, currency="Gil", balance=10)
        assert "20 Gil" in with_bal and "10 Gil" in with_bal
        hidden_bal = format_insufficient_balance_notice(required=20, currency="Gil", balance=None)
        assert "20 Gil" in hidden_bal
        assert "current balance" not in hidden_bal
        assert "10" not in hidden_bal


class TestWebhookAuthAndCorrelation:
    def test_verify_webhook_signature_and_extract_usage(self):
        body = b'{"hook_event_name":"post_api_request"}'
        sig = "sha256=" + hmac.new(b"primary-secret", body, hashlib.sha256).hexdigest()
        assert verify_webhook_signature(body, sig, ("primary-secret", "mcp-secret")) is True
        assert verify_webhook_signature(body, sig, ("wrong",)) is False
        assert verify_webhook_signature(body, "sha1=abc", ("primary-secret",)) is False
        assert verify_webhook_signature(body, None, ("primary-secret",)) is False

        hermes_payload = {
            "hook_event_name": "post_api_request",
            "profile": "discord",
            "session_id": "sess-1",
            "extra": {
                "platform": "relay",
                "model": "google/gemini-3-flash",
                "provider": "vertex",
                "turn_id": "t-1",
                "api_request_id": "req-1",
                "usage": {
                    "input_tokens": 1200,
                    "output_tokens": 350,
                    "cache_read_tokens": 4000,
                    "cache_write_tokens": 100,
                    "reasoning_tokens": 90,
                    "prompt_tokens": 5300,
                    "total_tokens": 5650,
                },
            },
        }
        u = extract_webhook_usage(hermes_payload)
        assert u is not None
        assert u.input_tokens == 1200
        assert u.output_tokens == 350
        assert u.cache_read_tokens == 4000
        assert u.cache_write_tokens == 100
        assert u.reasoning_tokens == 90
        assert u.model == "google/gemini-3-flash"
        assert u.provider == "vertex"

        openai_fallback = {
            "hook_event_name": "post_api_request",
            "extra": {
                "response": {
                    "model": "gpt-4.1",
                    "usage": {
                        "prompt_tokens": 500,
                        "completion_tokens": 120,
                        "prompt_tokens_details": {"cached_tokens": 200},
                        "completion_tokens_details": {"reasoning_tokens": 40},
                    },
                }
            },
        }
        u2 = extract_webhook_usage(openai_fallback)
        assert u2 is not None
        assert u2.input_tokens == 300
        assert u2.cache_read_tokens == 200
        assert u2.output_tokens == 120
        assert u2.reasoning_tokens == 40
        assert u2.model == "gpt-4.1"

    def test_correlator_full_turn_dedupe_and_streaming_edits(self):
        correlator = TurnUsageCorrelator()
        policy = EconomyPolicy(enabled=True)

        turn = correlator.register_turn(
            message_id="msg-1",
            user_id="42",
            guild_id=10,
            channel_id="20",
            profile="discord",
            prompt_text="explain closures",
            input_chars=16,
            policy=policy,
            now=100.0,
        )

        # CLI turn on same profile/user must be ignored
        assert (
            correlator.ingest_webhook(
                {
                    "hook_event_name": "pre_llm_call",
                    "delivery_id": "d-cli",
                    "profile": "discord",
                    "session_id": "cli-sess",
                    "extra": {"platform": "cli", "sender_id": "42", "turn_id": "t-cli", "user_message": "explain closures"},
                }
            )[0]
            == "ignored"
        )

        act1, t1 = correlator.ingest_webhook(
            {
                "hook_event_name": "post_gateway_admission",
                "delivery_id": "d-1",
                "profile": "discord",
                "extra": {"platform": "relay", "message_id": "msg-1", "session_key": "agent:discord:group:20"},
            },
            now=101.0,
        )
        assert act1 == "correlated" and t1 is turn
        assert turn.session_key == "agent:discord:group:20"

        act2, t2 = correlator.ingest_webhook(
            {
                "hook_event_name": "pre_llm_call",
                "delivery_id": "d-2",
                "profile": "discord",
                "session_id": "sess-1",
                "extra": {
                    "platform": "relay",
                    "sender_id": "42",
                    "turn_id": "hturn-1",
                    "user_message": "[Ray]: explain closures",
                },
            },
            now=102.0,
        )
        assert act2 == "correlated" and t2 is turn

        api_evt = {
            "hook_event_name": "post_api_request",
            "delivery_id": "d-3",
            "profile": "discord",
            "session_id": "sess-1",
            "extra": {
                "platform": "relay",
                "turn_id": "hturn-1",
                "api_request_id": "req-a",
                "model": "gemini-3-flash",
                "usage": {"input_tokens": 100, "output_tokens": 50},
            },
        }
        assert correlator.ingest_webhook(api_evt, now=103.0)[0] == "usage_recorded"
        # Same delivery_id retried -> deduped
        assert correlator.ingest_webhook(api_evt, now=103.1)[0] == "duplicate_delivery"
        # Different delivery_id but same api_request_id -> deduped
        assert correlator.ingest_webhook({**api_evt, "delivery_id": "d-3b"}, now=103.2)[0] == "duplicate_request"
        # Second tool-loop API call accumulates
        assert (
            correlator.ingest_webhook(
                {
                    **api_evt,
                    "delivery_id": "d-4",
                    "extra": {
                        "platform": "relay",
                        "turn_id": "hturn-1",
                        "api_request_id": "req-b",
                        "usage": {"input_tokens": 200, "output_tokens": 80, "cache_read_tokens": 500},
                    },
                },
                now=104.0,
            )[0]
            == "usage_recorded"
        )
        assert turn.input_tokens == 300
        assert turn.output_tokens == 130
        assert turn.cache_read_tokens == 500
        assert turn.api_calls == 2

        # Streaming send + edits reuse the same message_id so length is replaced, not summed.
        correlator.record_outbound(
            "20", "send", "hello", {"reply_to_message_id": "msg-1"}, {"success": True, "message_id": "bot-9"}, now=104.1
        )
        correlator.record_outbound(
            "20", "edit", "hello world!", {}, {"success": True, "message_id": "bot-9"}, now=104.2
        )
        assert turn.output_chars == len("hello world!")

        act5, t5 = correlator.ingest_webhook(
            {
                "hook_event_name": "post_llm_call",
                "delivery_id": "d-5",
                "profile": "discord",
                "session_id": "sess-1",
                "extra": {"platform": "relay", "turn_id": "hturn-1"},
            },
            now=105.0,
        )
        assert act5 == "settle_now" and t5 is turn
        assert turn.post_llm_received is True

        # Webhooks arriving after post_llm_call must not re-attach to the finished turn
        late_act, _ = correlator.ingest_webhook(
            {
                "hook_event_name": "post_api_request",
                "delivery_id": "d-late",
                "profile": "discord",
                "session_id": "sess-1",
                "extra": {
                    "platform": "relay",
                    "turn_id": "hturn-1",
                    "api_request_id": "req-late",
                    "usage": {"input_tokens": 999, "output_tokens": 999},
                },
            },
            now=105.1,
        )
        assert late_act == "unmatched"
        assert turn.api_calls == 2

    def test_lifecycle_reactions_typing_and_background_review_isolation(self):
        correlator = TurnUsageCorrelator()
        policy = EconomyPolicy(enabled=True)
        turn = correlator.register_turn(
            message_id="msg-50",
            user_id="42",
            guild_id=10,
            channel_id="20",
            profile="discord",
            prompt_text="research topic",
            input_chars=14,
            policy=policy,
            now=200.0,
        )

        # 👀 sets processing_started without affecting output_chars; typing updates activity
        assert (
            correlator.record_outbound(
                "20",
                "react",
                "\U0001f440",
                {"message_id": "msg-50", "emoji": "\U0001f440", "remove": False},
                {"success": True},
                now=201.0,
            )
            is turn
        )
        assert turn.processing_started is True
        assert turn.relay_completed is False
        assert correlator.record_outbound("20", "typing", "", {}, {"success": True}, now=202.0) is turn
        assert turn.output_chars == 0

        assert (
            correlator.ingest_webhook(
                {
                    "hook_event_name": "pre_llm_call",
                    "delivery_id": "d-pre",
                    "profile": "discord",
                    "session_id": "sess-bg",
                    "extra": {
                        "platform": "relay",
                        "sender_id": "42",
                        "turn_id": "main-turn",
                        "user_message": "research topic",
                    },
                },
                now=203.0,
            )[0]
            == "correlated"
        )

        # background_review webhooks sharing session_id must be ignored
        bg_evt = {
            "hook_event_name": "post_api_request",
            "delivery_id": "d-bg",
            "profile": "discord",
            "session_id": "sess-bg",
            "extra": {
                "platform": "relay",
                "origin": "background_review",
                "turn_id": "bg-turn",
                "api_request_id": "req-bg",
                "usage": {"input_tokens": 5000, "output_tokens": 500},
            },
        }
        assert correlator.ingest_webhook(bg_evt, now=204.0)[0] == "ignored"

        # Mismatched turn_id on same session_id must not attach to main turn even without origin
        other_turn = {
            "hook_event_name": "post_api_request",
            "delivery_id": "d-other-turn",
            "profile": "discord",
            "session_id": "sess-bg",
            "extra": {
                "platform": "relay",
                "turn_id": "different-turn",
                "api_request_id": "req-other",
                "usage": {"input_tokens": 5000, "output_tokens": 500},
            },
        }
        assert correlator.ingest_webhook(other_turn, now=204.5)[0] == "unmatched"
        assert turn.api_calls == 0

        # ✅ completion reaction marks relay_completed
        assert (
            correlator.record_outbound(
                "20",
                "react",
                "\u2705",
                {"message_id": "msg-50", "emoji": "\u2705", "remove": False},
                {"success": True},
                now=205.0,
            )
            is turn
        )
        assert turn.relay_completed is True
