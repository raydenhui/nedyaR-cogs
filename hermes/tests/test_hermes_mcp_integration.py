"""Cross-repo Streamable HTTP MCP wire compatibility test against real hermes-agent."""

import json
import os
import sys
from pathlib import Path

import pytest

HERMES_AGENT_PATH = os.environ.get("HERMES_AGENT_PATH", "").strip()

pytestmark = pytest.mark.skipif(
    not HERMES_AGENT_PATH or not Path(HERMES_AGENT_PATH).is_dir(),
    reason="HERMES_AGENT_PATH not set (pass --hermes-repo to scripts/test.sh to enable)",
)


@pytest.mark.asyncio
async def test_real_hermes_mcp_streamable_http_roundtrip():
    """Connect Hermes Agent's real MCP Streamable HTTP client + preflight to RelayServer /mcp."""
    if HERMES_AGENT_PATH not in sys.path:
        sys.path.insert(0, HERMES_AGENT_PATH)

    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from tools.mcp.connection import sdk_httpx
    from tools.mcp.transport import _build_mcp_http_client, _preflight_content_type_url

    from hermes.mcp_protocol import MCPServerHandler
    from hermes.media_store import MediaStore
    from hermes.relay_server import RelayServer

    executed_calls: list[tuple[str, dict]] = []

    async def execute_tool(name: str, args: dict):
        executed_calls.append((name, args))
        return {"ok": True, "tool": name, "args": args}, False

    mcp_handler = MCPServerHandler(execute_tool)
    secret = "cross-repo-mcp-secret-0123456789"
    server = RelayServer(
        host="127.0.0.1",
        port=0,
        gateway_id="gw-cross-mcp",
        secret=secret,
        bot_id="999999",
        media_store=MediaStore(),
        on_mcp=mcp_handler.handle_payload,
        mcp_enabled=True,
    )
    await server.start()
    mcp_url = f"http://127.0.0.1:{server.bound_port}/mcp"
    headers = {"Authorization": f"Bearer {secret}"}
    httpx_mod = sdk_httpx()
    assert httpx_mod is not None

    try:
        # 1. Exact preflight check Hermes runs before launching the MCP SDK session.
        await _preflight_content_type_url(
            "redbot",
            mcp_url,
            headers=headers,
            timeout=5.0,
        )

        # 2. Exact Streamable HTTP transport + ClientSession Hermes opens.
        async with _build_mcp_http_client(
            httpx_mod,
            mcp_url,
            headers=None,
            timeout=httpx_mod.Timeout(30.0),
            ssl_verify=True,
            client_cert=None,
            configured_header_names={"authorization"},
            server_name="redbot",
        ) as http_client:
            http_client.headers.update(headers)
            async with streamable_http_client(mcp_url, http_client=http_client) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with ClientSession(read_stream, write_stream) as session:
                    init_res = await session.initialize()
                    assert init_res.server_info.name == "redbot-hermes-mcp"

                    tools_res = await session.list_tools()
                    names = [t.name for t in tools_res.tools]
                    assert len(names) == 10
                    assert "redbot_list_cogs" in names
                    assert "redbot_run_command" in names

                    cogs_res = await session.call_tool("redbot_list_cogs", {})
                    assert cogs_res.is_error is False
                    assert json.loads(cogs_res.content[0].text)["tool"] == "redbot_list_cogs"

                    run_res = await session.call_tool(
                        "redbot_run_command",
                        {"command": "play lofi", "guild_id": "144"},
                    )
                    assert run_res.is_error is False
                    assert json.loads(run_res.content[0].text)["args"]["command"] == "play lofi"

        assert executed_calls == [
            ("redbot_list_cogs", {}),
            ("redbot_run_command", {"command": "play lofi", "guild_id": "144"}),
        ]

        # 3. Verify wrong Bearer token fails closed with 401.
        async with _build_mcp_http_client(
            httpx_mod,
            mcp_url,
            headers={"Authorization": "Bearer wrong-secret"},
            timeout=httpx_mod.Timeout(5.0),
            ssl_verify=True,
            client_cert=None,
            server_name="redbot",
        ) as bad_client:
            bad_resp = await bad_client.post(
                mcp_url,
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert bad_resp.status_code == 401
    finally:
        await server.stop()
