"""Cross-repo Relay wire compatibility test against a real hermes-agent checkout."""

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERMES_AGENT_PATH = os.environ.get("HERMES_AGENT_PATH", "").strip()

pytestmark = pytest.mark.skipif(
    not HERMES_AGENT_PATH or not Path(HERMES_AGENT_PATH).is_dir(),
    reason="HERMES_AGENT_PATH not set (pass --hermes-repo to scripts/test.sh to enable)",
)


def _import_hermes_relay():
    if HERMES_AGENT_PATH not in sys.path:
        sys.path.insert(0, HERMES_AGENT_PATH)
    from gateway.config import Platform, PlatformConfig
    from gateway.platforms.event import ProcessingOutcome
    from gateway.relay.adapter import RelayAdapter
    from gateway.relay.media import RelayMediaClient
    from gateway.relay.ws_transport import WebSocketRelayTransport

    return Platform, PlatformConfig, ProcessingOutcome, RelayAdapter, RelayMediaClient, WebSocketRelayTransport


@pytest.mark.asyncio
async def test_real_hermes_relay_transport_and_adapter_roundtrip(tmp_path):
    """Connect Hermes's real WebSocketRelayTransport + RelayAdapter to our RelayServer."""
    from hermes.media_store import MediaStore
    from hermes.relay_server import RelayServer

    Platform, PlatformConfig, ProcessingOutcome, RelayAdapter, RelayMediaClient, WebSocketRelayTransport = (
        _import_hermes_relay()
    )

    outbound_log: list[dict] = []

    async def handle_outbound(action: dict) -> dict:
        outbound_log.append(action)
        op = action.get("op")
        if op == "send":
            return {"success": True, "message_id": "msg-101"}
        if op == "edit":
            return {"success": True, "message_id": action.get("message_id")}
        if op == "thread_create":
            return {"success": True, "thread_id": "th-202", "message_id": "th-202"}
        if op == "get_chat_info":
            return {"success": True, "chat_info": {"name": "Guild / #test", "type": "group"}}
        return {"success": True, "message_id": "msg-generic"}

    secret = "cross-repo-secret-0123456789abcdef"
    gateway_id = "gw-cross-repo"
    server = RelayServer(
        host="127.0.0.1",
        port=0,
        gateway_id=gateway_id,
        secret=secret,
        bot_id="999999",
        media_store=MediaStore(),
        on_outbound=handle_outbound,
    )
    await server.start()

    try:
        dial_url = f"ws://127.0.0.1:{server.bound_port}/relay"
        transport = WebSocketRelayTransport(
            dial_url,
            "discord",
            "999999",
            identities=[("discord", "999999")],
            gateway_id=gateway_id,
            upgrade_secret=secret,
        )
        # Placeholder descriptor mirrors register_relay_adapter before handshake overwrites it.
        from gateway.relay.descriptor import CONTRACT_VERSION, CapabilityDescriptor

        placeholder = CapabilityDescriptor(
            contract_version=CONTRACT_VERSION,
            platform="discord",
            label="Placeholder",
            max_message_length=4096,
            supports_draft_streaming=False,
            supports_edit=True,
            supports_threads=False,
            markdown_dialect="plain",
            len_unit="chars",
        )
        adapter = RelayAdapter(PlatformConfig(), placeholder, transport=transport)
        adapter._media_client = RelayMediaClient(
            f"http://127.0.0.1:{server.bound_port}", gateway_id, secret
        )

        inbound_seen = []

        async def capture_handle_message(event):
            inbound_seen.append(event)

        adapter.handle_message = capture_handle_message  # type: ignore[method-assign]

        connected = await adapter.connect()
        assert connected is True
        assert adapter.descriptor.platform == "discord"
        assert adapter.MAX_MESSAGE_LENGTH == 2000
        assert adapter.descriptor.supports_op("prompt") is True
        assert adapter.descriptor.supports_op("send_media") is True
        assert server.is_connected is True
        assert len(server.command_manifest) > 10

        # Inbound delivery from Redbot -> Hermes RelayAdapter
        status = await server.push_inbound(
            {
                "text": "hello from discord",
                "message_type": "text",
                "message_id": "m-1",
                "source": {
                    "platform": "discord",
                    "chat_id": "chan-1",
                    "chat_type": "group",
                    "chat_name": "Guild / #test",
                    "user_id": "user-1",
                    "user_name": "Ray",
                    "user_display_name": "Ray",
                    "thread_id": None,
                    "chat_topic": None,
                    "scope_id": "guild-1",
                    "message_id": "m-1",
                },
            }
        )
        assert status == "delivered"
        await asyncio.sleep(0.05)
        assert len(inbound_seen) == 1
        ev = inbound_seen[0]
        assert ev.text == "hello from discord"
        assert ev.source.platform == Platform.DISCORD
        assert ev.source.scope_id == "guild-1"

        # Reactions, typing, send, edit, delete, get_chat_info, thread lifecycle
        await adapter.on_processing_start(ev)
        await adapter.send_typing("chan-1")
        send_res = await adapter.send("chan-1", "reply text", reply_to="m-1")
        assert send_res.success is True
        assert send_res.message_id == "msg-101"

        edit_res = await adapter.edit_message("chan-1", "msg-101", "edited reply")
        assert edit_res.success is True
        assert await adapter.delete_message("chan-1", "msg-101") is True
        await adapter.on_processing_complete(ev, ProcessingOutcome.SUCCESS)

        info = await adapter.get_chat_info("chan-1")
        assert info == {"name": "Guild / #test", "type": "group"}

        thread_id = await adapter.create_handoff_thread("chan-1", "Handoff")
        assert thread_id == "th-202"
        assert await adapter.rename_thread("th-202", "Renamed", parent_chat_id="chan-1") is True

        # Media upload -> /relay/media -> send_media
        img = tmp_path / "sample.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n")
        media_res = await adapter.send_image_file("chan-1", str(img), caption="image cap")
        assert media_res.success is True

        # Prompt + hp1 response consumption
        clarify_res = await adapter.send_clarify(
            "chan-1", "Pick one", ["Alpha", "Beta"], "cl-1", "sess:1"
        )
        assert clarify_res.success is True
        prompt_action = outbound_log[-1]
        assert prompt_action["op"] == "prompt"
        prompt_id = prompt_action["prompt_id"]

        resolved: list[tuple[str, str]] = []
        import approval.clarify_gateway as clarify_mod

        orig_resolve = clarify_mod.resolve_gateway_clarify
        clarify_mod.resolve_gateway_clarify = lambda cid, ans: resolved.append((cid, ans)) or True
        try:
            await server.push_inbound(
                {
                    "text": "/c1",
                    "message_type": "command",
                    "message_id": "m-btn-1",
                    "source": {
                        "platform": "discord",
                        "chat_id": "chan-1",
                        "chat_type": "group",
                        "user_id": "user-1",
                        "user_name": "Ray",
                        "scope_id": "guild-1",
                        "message_id": "m-btn-1",
                    },
                    "prompt_response": {
                        "prompt_id": prompt_id,
                        "option_id": "c1",
                        "prompt_message_id": "msg-generic",
                    },
                }
            )
            await asyncio.sleep(0.05)
        finally:
            clarify_mod.resolve_gateway_clarify = orig_resolve
        assert resolved == [("cl-1", "Beta")]

        # Policy declaration HTTP POST
        from gateway.relay import _post_policy
        from gateway.relay.auth import make_upgrade_token

        policy_status = await asyncio.to_thread(
            _post_policy,
            policy_url=f"http://127.0.0.1:{server.bound_port}/relay/policy",
            token=make_upgrade_token(gateway_id, secret),
            policy={"platform": "discord", "requireAddress": False, "freeResponseScopes": ["chan-1"]},
        )
        assert policy_status == 200
        assert server.last_policy["freeResponseScopes"] == ["chan-1"]

        # Going-idle buffered flip
        assert await transport.go_idle(timeout_s=2.0) is True
        assert server.buffered_only is True

        ops = [a["op"] for a in outbound_log]
        for expected in ("react", "typing", "send", "edit", "delete", "get_chat_info", "thread_create", "thread_rename", "send_media", "prompt"):
            assert expected in ops

        await adapter.disconnect()
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_real_hermes_relay_multi_profile_routing():
    """Verify source['profile'] flows through Hermes WebSocketRelayTransport & RelayAdapter."""
    from hermes.media_store import MediaStore
    from hermes.relay_server import RelayServer

    Platform, PlatformConfig, _ProcessingOutcome, RelayAdapter, RelayMediaClient, WebSocketRelayTransport = (
        _import_hermes_relay()
    )
    from gateway.relay.descriptor import CONTRACT_VERSION, CapabilityDescriptor
    from gateway.session import _session_key_namespace

    outbound_log: list[dict] = []

    async def handle_outbound(action: dict) -> dict:
        outbound_log.append(action)
        return {"success": True, "message_id": f"msg-{len(outbound_log)}"}

    secret = "cross-repo-profile-secret-0123456789"
    gateway_id = "gw-cross-repo-profile"
    server = RelayServer(
        host="127.0.0.1",
        port=0,
        gateway_id=gateway_id,
        secret=secret,
        bot_id="999999",
        media_store=MediaStore(),
        on_outbound=handle_outbound,
    )
    await server.start()

    try:
        transport = WebSocketRelayTransport(
            f"ws://127.0.0.1:{server.bound_port}/relay",
            "discord",
            "999999",
            identities=[("discord", "999999")],
            gateway_id=gateway_id,
            upgrade_secret=secret,
        )
        placeholder = CapabilityDescriptor(
            contract_version=CONTRACT_VERSION,
            platform="discord",
            label="Placeholder",
            max_message_length=2000,
            supports_draft_streaming=False,
            supports_edit=True,
            supports_threads=True,
            markdown_dialect="discord",
            len_unit="chars",
        )
        adapter = RelayAdapter(PlatformConfig(), placeholder, transport=transport)
        adapter._media_client = RelayMediaClient(
            f"http://127.0.0.1:{server.bound_port}", gateway_id, secret
        )

        inbound_seen = []

        async def capture_handle_message(event):
            inbound_seen.append(event)

        adapter.handle_message = capture_handle_message  # type: ignore[method-assign]
        assert await adapter.connect() is True

        await server.push_inbound(
            {
                "text": "owner dm",
                "message_type": "text",
                "message_id": "m-dm",
                "source": {
                    "platform": "discord",
                    "chat_id": "dm-owner",
                    "chat_type": "dm",
                    "user_id": "1",
                    "user_name": "Owner",
                    "message_id": "m-dm",
                    "profile": "default",
                },
            }
        )
        await server.push_inbound(
            {
                "text": "guild msg",
                "message_type": "text",
                "message_id": "m-guild",
                "source": {
                    "platform": "discord",
                    "chat_id": "chan-sandbox",
                    "chat_type": "group",
                    "user_id": "2",
                    "user_name": "Guest",
                    "scope_id": "guild-1",
                    "message_id": "m-guild",
                    "profile": "sandbox",
                },
            }
        )
        await asyncio.sleep(0.05)

        assert len(inbound_seen) == 2
        ev_dm, ev_guild = inbound_seen
        assert ev_dm.source.platform == Platform.DISCORD
        assert ev_dm.source.profile == "default"
        assert ev_guild.source.profile == "sandbox"
        assert adapter._profile_by_chat["dm-owner"] == "default"
        assert adapter._profile_by_chat["chan-sandbox"] == "sandbox"

        res_dm = await adapter.send("dm-owner", "hi owner")
        res_guild = await adapter.send("chan-sandbox", "hi guild")
        assert res_dm.success is True
        assert res_guild.success is True
        assert outbound_log[-2]["metadata"]["profile"] == "default"
        assert outbound_log[-1]["metadata"]["profile"] == "sandbox"
        assert _session_key_namespace("default") == "agent:main"
        assert _session_key_namespace("sandbox") == "agent:sandbox"

        await adapter.disconnect()
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_real_hermes_outbound_webhook_usage_roundtrip():
    """Verify Hermes outbound_webhooks signing + normalize_usage wire format against /relay/usage."""
    if HERMES_AGENT_PATH not in sys.path:
        sys.path.insert(0, HERMES_AGENT_PATH)
    from dataclasses import asdict

    import aiohttp

    from agent.outbound_webhooks import WebhookTarget, _build_delivery, _serialize_payload
    from agent.usage_pricing import normalize_usage
    from hermes.economy import EconomyPolicy, TurnUsageCorrelator, calculate_usage_cost
    from hermes.relay_server import RelayServer

    correlator = TurnUsageCorrelator()
    policy = EconomyPolicy(
        enabled=True,
        credits_per_1k_input=2.0,
        credits_per_1k_output=4.0,
        credits_per_1k_cache_read=0.2,
    )
    turn = correlator.register_turn(
        message_id="msg-wire-1",
        user_id="42",
        guild_id=10,
        channel_id="20",
        profile="default",
        prompt_text="ping",
        input_chars=4,
        policy=policy,
    )

    events_seen: list[str] = []

    async def on_usage(payload: dict) -> dict:
        action, _matched = correlator.ingest_webhook(payload)
        events_seen.append(action)
        return {"ok": True, "action": action}

    secret = "cross-repo-webhook-secret-123456"
    server = RelayServer(
        host="127.0.0.1",
        port=0,
        gateway_id="gw-webhook",
        secret=secret,
        on_usage_webhook=on_usage,
    )
    await server.start()

    try:
        url = f"http://127.0.0.1:{server.bound_port}/relay/usage"
        target = WebhookTarget(
            url=url,
            events=["pre_llm_call", "post_api_request", "post_llm_call"],
            name="redbot-economy",
            secret=secret,
        )

        cu = normalize_usage(
            {
                "prompt_tokens": 1500,
                "completion_tokens": 500,
                "prompt_tokens_details": {"cached_tokens": 500},
                "completion_tokens_details": {"reasoning_tokens": 200},
            },
            provider="openai",
            api_mode="chat_completions",
        )
        usage_dict = asdict(cu)
        usage_dict.pop("raw_usage", None)
        usage_dict["prompt_tokens"] = cu.prompt_tokens
        usage_dict["total_tokens"] = cu.total_tokens

        deliveries = [
            _build_delivery(
                "pre_llm_call",
                target,
                _serialize_payload(
                    "pre_llm_call",
                    {
                        "session_id": "sess-real-1",
                        "turn_id": "turn-real-1",
                        "platform": "relay",
                        "sender_id": "42",
                        "user_message": "ping",
                    },
                    "deliv-1",
                ),
                "deliv-1",
            ),
            _build_delivery(
                "post_api_request",
                target,
                _serialize_payload(
                    "post_api_request",
                    {
                        "session_id": "sess-real-1",
                        "turn_id": "turn-real-1",
                        "api_request_id": "req-real-1",
                        "platform": "relay",
                        "model": "gpt-4o",
                        "provider": "openai",
                        "usage": usage_dict,
                    },
                    "deliv-2",
                ),
                "deliv-2",
            ),
            _build_delivery(
                "post_llm_call",
                target,
                _serialize_payload(
                    "post_llm_call",
                    {
                        "session_id": "sess-real-1",
                        "turn_id": "turn-real-1",
                        "platform": "relay",
                        "model": "gpt-4o",
                    },
                    "deliv-3",
                ),
                "deliv-3",
            ),
        ]

        async with aiohttp.ClientSession() as session:
            for item in deliveries:
                async with session.post(url, data=item["body"], headers=item["headers"]) as resp:
                    assert resp.status == 200

        assert events_seen == ["correlated", "usage_recorded", "settle_now"]
        assert turn.received_exact_usage is True
        assert turn.input_tokens == 1000
        assert turn.cache_read_tokens == 500
        assert turn.output_tokens == 500
        assert turn.reasoning_tokens == 200
        # 1000*2/1000 + 500*4/1000 + 500*0.2/1000 = 2.0 + 2.0 + 0.1 = 4.1 -> ceil 5
        assert calculate_usage_cost(turn.exact_usage(), policy).credits == 5
    finally:
        await server.stop()
