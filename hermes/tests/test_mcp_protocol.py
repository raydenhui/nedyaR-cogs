"""Unit tests for pure Streamable HTTP MCP JSON-RPC protocol handling."""

import json

import pytest

from hermes.mcp_protocol import (
    DEFAULT_PROTOCOL_VERSION,
    MCP_TOOLS,
    SUPPORTED_PROTOCOL_VERSIONS,
    MCPServerHandler,
    negotiate_protocol_version,
)


class TestMCPProtocolHelpers:
    def test_version_negotiation(self):
        for ver in SUPPORTED_PROTOCOL_VERSIONS:
            assert negotiate_protocol_version(ver) == ver
        assert negotiate_protocol_version("1999-01-01") == DEFAULT_PROTOCOL_VERSION
        assert negotiate_protocol_version(None) == DEFAULT_PROTOCOL_VERSION

    def test_tool_definitions_have_valid_schemas_and_annotations(self):
        assert len(MCP_TOOLS) == 10
        names = [tool["name"] for tool in MCP_TOOLS]
        assert len(set(names)) == 10
        for tool in MCP_TOOLS:
            schema = tool["inputSchema"]
            assert schema["type"] == "object"
            assert schema["additionalProperties"] is False
            assert isinstance(schema["required"], list)
            ann = tool["annotations"]
            assert isinstance(ann["readOnlyHint"], bool)
            assert isinstance(ann["destructiveHint"], bool)
            assert isinstance(ann["openWorldHint"], bool)


class TestMCPServerHandler:
    @pytest.mark.asyncio
    async def test_initialize_ping_list_and_notifications(self):
        async def executor(name, args):
            return {"tool": name, "args": args}, False

        handler = MCPServerHandler(executor)

        init_resp = await handler.handle_payload(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}
        )
        assert init_resp["id"] == 1
        assert init_resp["result"]["protocolVersion"] == "2025-11-25"
        assert init_resp["result"]["capabilities"]["tools"]["listChanged"] is False
        assert "instructions" in init_resp["result"]

        # Notifications omit "id" and return None (HTTP 202 Accepted)
        assert await handler.handle_payload({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
        assert await handler.handle_payload({"jsonrpc": "2.0", "method": "notifications/cancelled"}) is None

        ping_resp = await handler.handle_payload({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

        list_resp = await handler.handle_payload({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        assert len(list_resp["result"]["tools"]) == 10

    @pytest.mark.asyncio
    async def test_tools_call_and_jsonrpc_error_paths(self):
        async def executor(name, args):
            if args.get("boom"):
                return {"ok": False, "error": "boom"}, True
            return {"ok": True, "called": name}, False

        handler = MCPServerHandler(executor)

        ok_resp = await handler.handle_payload(
            {
                "jsonrpc": "2.0",
                "id": "call-1",
                "method": "tools/call",
                "params": {"name": "redbot_list_cogs", "arguments": {}},
            }
        )
        assert ok_resp["result"]["isError"] is False
        assert json.loads(ok_resp["result"]["content"][0]["text"]) == {"ok": True, "called": "redbot_list_cogs"}

        err_resp = await handler.handle_payload(
            {
                "jsonrpc": "2.0",
                "id": "call-2",
                "method": "tools/call",
                "params": {"name": "redbot_list_cogs", "arguments": {"boom": True}},
            }
        )
        assert err_resp["result"]["isError"] is True

        unknown_tool = await handler.handle_payload(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nonexistent"}}
        )
        assert unknown_tool["error"]["code"] == -32602

        unknown_method = await handler.handle_payload(
            {"jsonrpc": "2.0", "id": 5, "method": "server/discover"}
        )
        assert unknown_method["error"]["code"] == -32601

        bad_envelope = await handler.handle_payload(["not", "an", "object"])
        assert bad_envelope["error"]["code"] == -32600

        bad_args = await handler.handle_payload(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "redbot_list_cogs", "arguments": "not-dict"},
            }
        )
        assert bad_args["error"]["code"] == -32602
