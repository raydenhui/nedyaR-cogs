"""Integration tests for RelayServer over real localhost WebSocket and HTTP."""

import asyncio
import hashlib
import hmac
import json
from contextlib import asynccontextmanager
from typing import Optional

import aiohttp
import pytest

from hermes.auth import make_upgrade_token
from hermes.mcp_protocol import MCPServerHandler
from hermes.media_store import MediaStore
from hermes.protocol import encode_frame, parse_ndjson_chunk
from hermes.relay_server import RelayServer


@asynccontextmanager
async def _running_relay(*, mcp_enabled: bool = True, mcp_secret: Optional[str] = None):
    received_actions: list[dict] = []
    usage_events: list[dict] = []

    async def on_outbound(action: dict) -> dict:
        received_actions.append(action)
        op = action.get("op")
        if op == "send":
            await asyncio.sleep(0.01)
            return {"success": True, "message_id": f"m-{len(received_actions)}"}
        if op == "get_chat_info":
            return {"success": True, "chat_info": {"name": "general", "type": "group"}}
        return {"success": True}

    async def on_mcp_tool(name: str, args: dict):
        return {"ok": True, "tool": name, "args": args}, False

    async def on_usage_webhook(payload: dict) -> dict:
        usage_events.append(payload)
        return {"ok": True, "seen": len(usage_events)}

    mcp_handler = MCPServerHandler(on_mcp_tool)
    secret = "test-relay-secret-1234567890"
    server = RelayServer(
        host="127.0.0.1",
        port=0,
        gateway_id="gw-test",
        secret=secret,
        bot_id="999",
        media_store=MediaStore(max_bytes=1024),
        on_outbound=on_outbound,
        on_mcp=mcp_handler.handle_payload,
        on_usage_webhook=on_usage_webhook,
        mcp_enabled=mcp_enabled,
        mcp_secret=mcp_secret,
    )
    await server.start()
    base_url = f"http://127.0.0.1:{server.bound_port}"
    try:
        yield server, base_url, secret, received_actions, usage_events
    finally:
        await server.stop()


class TestRelayServerAuth:
    @pytest.mark.asyncio
    async def test_ws_rejects_bad_and_expired_tokens_with_4401(self):
        async with _running_relay() as (server, base_url, secret, _, _u):
            async with aiohttp.ClientSession() as session:
                # Missing auth -> 4401 unauthorized
                ws = await session.ws_connect(f"{base_url}/relay")
                msg = await ws.receive()
                assert msg.type == aiohttp.WSMsgType.CLOSE
                assert msg.data == 4401
                assert msg.extra == "unauthorized"

                # Expired token with valid HMAC -> 4401 expired
                expired = make_upgrade_token("gw-test", secret, ttl_seconds=10, now=100)
                ws2 = await session.ws_connect(
                    f"{base_url}/relay",
                    headers={"Authorization": f"Bearer {expired}"},
                )
                msg2 = await ws2.receive()
                assert msg2.type == aiohttp.WSMsgType.CLOSE
                assert msg2.data == 4401
                assert msg2.extra == "expired"

    @pytest.mark.asyncio
    async def test_http_routes_require_valid_bearer(self):
        async with _running_relay() as (_server, base_url, _secret, _, _u):
            async with aiohttp.ClientSession() as session:
                r1 = await session.post(f"{base_url}/relay/policy", json={"platform": "discord"})
                assert r1.status == 401
                r2 = await session.post(f"{base_url}/relay/media", data=b"abc")
                assert r2.status == 401
                r3 = await session.get(f"{base_url}/relay/media/missing123")
                assert r3.status == 401
                r4 = await session.get(f"{base_url}/health")
                assert r4.status == 200
                health = await r4.json()
                assert health["ok"] is True
                assert health["connected"] is False


class TestRelayServerWireFlow:
    @pytest.mark.asyncio
    async def test_handshake_outbound_interrupt_and_inbound(self):
        async with _running_relay() as (server, base_url, secret, actions, _u):
            token = make_upgrade_token("gw-test", secret, ttl_seconds=300)
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(
                    f"{base_url}/relay",
                    headers={"Authorization": f"Bearer {token}"},
                ) as ws:
                    await ws.send_str(
                        encode_frame(
                            {
                                "type": "hello",
                                "platform": "discord",
                                "botId": "999",
                                "command_manifest": [{"name": "status", "description": "Status"}],
                            }
                        )
                    )
                    raw = await ws.receive_str()
                    frames, _ = parse_ndjson_chunk("", raw)
                    assert len(frames) == 1
                    assert frames[0]["type"] == "descriptor"
                    assert frames[0]["descriptor"]["platform"] == "discord"
                    assert server.is_connected is True
                    assert len(server.command_manifest) == 1

                    # Push inbound event from Redbot to Hermes
                    status = await server.push_inbound({"text": "hi", "source": {"chat_id": "100"}})
                    assert status == "delivered"
                    inbound_frames, _ = parse_ndjson_chunk("", await ws.receive_str())
                    assert inbound_frames[0]["type"] == "inbound"
                    assert inbound_frames[0]["event"]["text"] == "hi"

                    # Send concurrent outbound requests and verify both resolve
                    await ws.send_str(
                        encode_frame(
                            {"type": "outbound", "requestId": "r1", "action": {"op": "send", "chat_id": "100", "content": "one"}}
                        )
                        + encode_frame({"type": "outbound", "requestId": "r2", "action": {"op": "get_chat_info", "chat_id": "100"}})
                    )
                    results = {}
                    for _ in range(2):
                        parsed, _ = parse_ndjson_chunk("", await ws.receive_str())
                        for f in parsed:
                            if f.get("type") == "outbound_result":
                                results[f["requestId"]] = f["result"]
                    assert results["r1"]["success"] is True
                    assert results["r2"]["chat_info"]["name"] == "general"
                    assert len(actions) == 2

                    # Interrupt echo
                    await ws.send_str(
                        encode_frame({"type": "interrupt", "session_key": "agent:main:discord:group:100:55"})
                    )
                    intr, _ = parse_ndjson_chunk("", await ws.receive_str())
                    assert intr[0] == {
                        "type": "interrupt_inbound",
                        "session_key": "agent:main:discord:group:100:55",
                        "chat_id": "100",
                    }

    @pytest.mark.asyncio
    async def test_going_idle_buffers_and_replays_on_reconnect(self):
        async with _running_relay() as (server, base_url, secret, _, _u):
            token = make_upgrade_token("gw-test", secret, ttl_seconds=300)
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(
                    f"{base_url}/relay",
                    headers={"Authorization": f"Bearer {token}"},
                ) as ws1:
                    await ws1.send_str(encode_frame({"type": "hello", "platform": "discord", "botId": "999"}))
                    await ws1.receive_str()
                    await ws1.send_str(encode_frame({"type": "going_idle"}))
                    ack, _ = parse_ndjson_chunk("", await ws1.receive_str())
                    assert ack[0]["type"] == "going_idle_ack"

                assert await server.push_inbound({"text": "missed while idle"}) == "buffered"
                assert server.buffered_count == 1

                async with session.ws_connect(
                    f"{base_url}/relay",
                    headers={"Authorization": f"Bearer {token}"},
                ) as ws2:
                    await ws2.send_str(encode_frame({"type": "hello", "platform": "discord", "botId": "999"}))
                    desc_frames, _ = parse_ndjson_chunk("", await ws2.receive_str())
                    assert desc_frames[0]["type"] == "descriptor"
                    replay_frames, _ = parse_ndjson_chunk("", await ws2.receive_str())
                    assert replay_frames[0]["type"] == "inbound"
                    assert replay_frames[0]["event"]["text"] == "missed while idle"
                    buf_id = replay_frames[0]["bufferId"]
                    await ws2.send_str(encode_frame({"type": "inbound_ack", "bufferId": buf_id}))
                    await asyncio.sleep(0.05)
                    assert server.buffered_count == 0

    @pytest.mark.asyncio
    async def test_media_upload_download_and_policy(self):
        async with _running_relay() as (server, base_url, secret, _, _u):
            token = make_upgrade_token("gw-test", secret, ttl_seconds=300)
            headers = {"Authorization": f"Bearer {token}"}
            async with aiohttp.ClientSession() as session:
                up = await session.post(
                    f"{base_url}/relay/media",
                    headers={**headers, "Content-Type": "image/png", "X-Media-Filename": "pic.png"},
                    data=b"PNGDATA",
                )
                assert up.status == 201
                body = await up.json()
                assert body["size"] == 7

                dl = await session.get(f"{base_url}/relay/media/{body['id']}", headers=headers)
                assert dl.status == 200
                assert await dl.read() == b"PNGDATA"
                assert "pic.png" in dl.headers.get("Content-Disposition", "")

                too_big = await session.post(
                    f"{base_url}/relay/media",
                    headers={**headers, "Content-Type": "application/octet-stream"},
                    data=b"x" * 2048,
                )
                assert too_big.status == 413

                pol = await session.post(
                    f"{base_url}/relay/policy",
                    headers=headers,
                    json={"platform": "discord", "requireAddress": True},
                )
                assert pol.status == 200
                assert server.last_policy == {"platform": "discord", "requireAddress": True}


class TestRelayServerMCPHttp:
    @pytest.mark.asyncio
    async def test_mcp_streamable_http_auth_and_jsonrpc(self):
        async with _running_relay() as (server, base_url, secret, _, _u):
            async with aiohttp.ClientSession() as session:
                health = await session.get(f"{base_url}/health")
                assert (await health.json())["mcp_enabled"] is True

                # HEAD / GET return 405 with Allow header for Streamable HTTP preflight.
                head = await session.head(f"{base_url}/mcp")
                assert head.status == 405
                assert "POST" in head.headers.get("Allow", "")

                # POST without / with bad Bearer token returns 401.
                unauth = await session.post(f"{base_url}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
                assert unauth.status == 401
                bad = await session.post(
                    f"{base_url}/mcp",
                    headers={"Authorization": "Bearer wrong"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                )
                assert bad.status == 401

                # Static shared secret and signed HMAC bearer tokens both work.
                static_hdrs = {"Authorization": f"Bearer {secret}"}
                init_resp = await session.post(
                    f"{base_url}/mcp",
                    headers=static_hdrs,
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                )
                assert init_resp.status == 200
                assert (await init_resp.json())["result"]["protocolVersion"] == "2025-06-18"

                notif_resp = await session.post(
                    f"{base_url}/mcp",
                    headers=static_hdrs,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                )
                assert notif_resp.status == 202

                hmac_tok = make_upgrade_token("gw-test", secret, ttl_seconds=300)
                call_resp = await session.post(
                    f"{base_url}/mcp",
                    headers={"Authorization": f"Bearer {hmac_tok}"},
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "redbot_list_cogs"}},
                )
                assert call_resp.status == 200
                assert (await call_resp.json())["result"]["isError"] is False

                delete_resp = await session.delete(f"{base_url}/mcp", headers=static_hdrs)
                assert delete_resp.status == 200

    @pytest.mark.asyncio
    async def test_mcp_disabled_returns_404(self):
        async with _running_relay(mcp_enabled=False) as (server, base_url, secret, _, _u):
            async with aiohttp.ClientSession() as session:
                health = await session.get(f"{base_url}/health")
                assert (await health.json())["mcp_enabled"] is False
                resp = await session.post(
                    f"{base_url}/mcp",
                    headers={"Authorization": f"Bearer {secret}"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                )
                assert resp.status == 404


class TestRelayServerUsageWebhook:
    @pytest.mark.asyncio
    async def test_usage_webhook_hmac_bearer_and_validation(self):
        async with _running_relay(mcp_secret="mcp-secondary-secret-abcdef") as (
            server,
            base_url,
            secret,
            _actions,
            usage_events,
        ):
            payload = {"hook_event_name": "post_api_request", "extra": {"usage": {"input_tokens": 10}}}
            raw = json.dumps(payload).encode("utf-8")

            async with aiohttp.ClientSession() as session:
                unauth = await session.post(f"{base_url}/relay/usage", data=raw)
                assert unauth.status == 401

                bad_sig = await session.post(
                    f"{base_url}/relay/usage",
                    data=raw,
                    headers={"X-Hermes-Signature-256": "sha256=deadbeef"},
                )
                assert bad_sig.status == 401

                # Primary secret HMAC succeeds
                sig_primary = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
                ok1 = await session.post(
                    f"{base_url}/relay/usage",
                    data=raw,
                    headers={"X-Hermes-Signature-256": sig_primary, "Content-Type": "application/json"},
                )
                assert ok1.status == 200
                assert (await ok1.json())["seen"] == 1

                # Secondary mcp_secret HMAC also succeeds (multi-profile gateway setup)
                sig_mcp = (
                    "sha256="
                    + hmac.new(b"mcp-secondary-secret-abcdef", raw, hashlib.sha256).hexdigest()
                )
                ok2 = await session.post(
                    f"{base_url}/relay/usage",
                    data=raw,
                    headers={"X-Hermes-Signature-256": sig_mcp},
                )
                assert ok2.status == 200
                assert (await ok2.json())["seen"] == 2

                # Static bearer and signed upgrade token fallback also accepted
                tok = make_upgrade_token("gw-test", secret, ttl_seconds=300)
                ok3 = await session.post(
                    f"{base_url}/relay/usage",
                    data=raw,
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert ok3.status == 200

                # Invalid JSON or non-object returns 400
                bad_json = await session.post(
                    f"{base_url}/relay/usage",
                    data=b"not-json",
                    headers={"Authorization": f"Bearer {secret}"},
                )
                assert bad_json.status == 400

                bad_type = await session.post(
                    f"{base_url}/relay/usage",
                    data=b"[1, 2]",
                    headers={"Authorization": f"Bearer {secret}"},
                )
                assert bad_type.status == 400

                health = await (await session.get(f"{base_url}/health")).json()
                assert health["usage_webhook_events"] == 3
                assert len(usage_events) == 3
