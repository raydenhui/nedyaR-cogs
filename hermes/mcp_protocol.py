"""Pure Streamable HTTP JSON-RPC 2.0 protocol helpers for the Redbot MCP server."""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Optional

SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = "2025-06-18"

MCP_SERVER_INFO: dict[str, str] = {
    "name": "redbot-hermes-mcp",
    "version": "1.0.0",
}

MCP_SERVER_INSTRUCTIONS = (
    "Inspect live Discord servers, channels, voice users, and Redbot cogs, and run allowlisted "
    "Redbot cog commands inside Redbot's live runtime. MCP policies are configured per Discord server "
    "(fail-closed by default); pass guild_id to discovery and execution tools to check or act in a "
    "specific server. Use redbot_list_guilds and redbot_get_guild_info to inspect servers, channels, "
    "roles, and voice state; use redbot_list_cogs, redbot_list_commands, and redbot_get_command_help "
    "to discover available commands from any loaded cog; and use redbot_run_command to invoke "
    "allowlisted cog commands."
)

ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[tuple[Any, bool]]]


def _schema(
    properties: dict[str, Any],
    *,
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _annotations(*, read_only: bool, destructive: bool, open_world: bool) -> dict[str, bool]:
    return {
        "readOnlyHint": read_only,
        "destructiveHint": destructive,
        "openWorldHint": open_world,
    }


MCP_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "redbot_list_guilds",
        "description": "List Discord servers visible to Redbot, loaded cogs, and current MCP policy summary.",
        "inputSchema": _schema({}),
        "annotations": _annotations(read_only=True, destructive=False, open_world=False),
    },
    {
        "name": "redbot_get_guild_info",
        "description": "Inspect a Discord server's text/voice channels, threads, active voice members, roles, and optional members.",
        "inputSchema": _schema(
            {
                "guild_id": {"type": "string", "description": "Discord guild/server ID."},
                "include_members": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include cached guild members (filtered optionally by member_query).",
                },
                "member_query": {
                    "type": "string",
                    "description": "Optional case-insensitive substring filter on member username or display name.",
                },
                "member_limit": {
                    "type": "integer",
                    "default": 50,
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max members to return when include_members is true (1-100).",
                },
            },
            required=("guild_id",),
        ),
        "annotations": _annotations(read_only=True, destructive=False, open_world=False),
    },
    {
        "name": "redbot_get_channel_history",
        "description": "Read recent messages from a Discord channel or thread visible to Redbot (oldest to newest).",
        "inputSchema": _schema(
            {
                "channel_id": {"type": "string", "description": "Discord channel or thread ID."},
                "limit": {
                    "type": "integer",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Number of recent messages to fetch (1-100).",
                },
                "before_message_id": {
                    "type": "string",
                    "description": "Optional message ID cursor to fetch earlier history before.",
                },
            },
            required=("channel_id",),
        ),
        "annotations": _annotations(read_only=True, destructive=False, open_world=False),
    },
    {
        "name": "redbot_list_cogs",
        "description": "List all loaded Redbot cogs, their command counts, and whether MCP command policy allows them.",
        "inputSchema": _schema(
            {
                "guild_id": {
                    "type": "string",
                    "description": "Optional Discord guild ID to evaluate that server's MCP policy.",
                }
            }
        ),
        "annotations": _annotations(read_only=True, destructive=False, open_world=False),
    },
    {
        "name": "redbot_list_commands",
        "description": "Discover Redbot commands across loaded cogs with signatures, aliases, and MCP policy allowance.",
        "inputSchema": _schema(
            {
                "guild_id": {
                    "type": "string",
                    "description": "Optional Discord guild ID to evaluate that server's MCP policy.",
                },
                "cog": {"type": "string", "description": "Optional cog name filter (case-insensitive)."},
                "query": {"type": "string", "description": "Optional substring filter on command name, alias, or help."},
                "include_subcommands": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include nested group subcommands.",
                },
                "include_hidden": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include hidden commands.",
                },
            }
        ),
        "annotations": _annotations(read_only=True, destructive=False, open_world=False),
    },
    {
        "name": "redbot_get_command_help",
        "description": "Get full help text, typed parameters, aliases, subcommands, and MCP policy status for a Redbot command.",
        "inputSchema": _schema(
            {
                "command": {"type": "string", "description": "Command path or alias (for example 'play' or 'audioset lyrics')."},
                "guild_id": {
                    "type": "string",
                    "description": "Optional Discord guild ID to evaluate that server's MCP policy.",
                },
            },
            required=("command",),
        ),
        "annotations": _annotations(read_only=True, destructive=False, open_world=False),
    },
    {
        "name": "redbot_run_command",
        "description": "Run an allowlisted Redbot cog command inside Redbot's live runtime and return captured text, embeds, and reactions.",
        "inputSchema": _schema(
            {
                "command": {"type": "string", "description": "Redbot command line without prefix (for example 'play lofi beats' or 'fcf status')."},
                "guild_id": {"type": "string", "description": "Target guild ID (defaults to channel's guild or sole bot guild)."},
                "channel_id": {"type": "string", "description": "Target channel/thread ID inside guild (optional)."},
                "actor_user_id": {"type": "string", "description": "Acting Discord user ID (defaults to bot owner; controls voice/permission context)."},
                "deliver_to_channel": {
                    "type": "boolean",
                    "description": "If true, also send command output to the target Discord channel; defaults to policy setting (false).",
                },
                "timeout": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 60,
                    "description": "Optional execution timeout in seconds (1-60).",
                },
            },
            required=("command",),
        ),
        "annotations": _annotations(read_only=False, destructive=True, open_world=True),
    },
    {
        "name": "redbot_send_message",
        "description": "Send a message directly to a Discord channel or thread (requires allow_discord_writes enabled).",
        "inputSchema": _schema(
            {
                "channel_id": {"type": "string", "description": "Target Discord channel or thread ID."},
                "content": {"type": "string", "description": "Message text to send."},
                "reply_to_message_id": {"type": "string", "description": "Optional message ID to reply to."},
            },
            required=("channel_id", "content"),
        ),
        "annotations": _annotations(read_only=False, destructive=False, open_world=True),
    },
    {
        "name": "redbot_manage_role",
        "description": "Assign, remove, create, or delete Discord roles in a server (requires allow_discord_writes enabled).",
        "inputSchema": _schema(
            {
                "guild_id": {"type": "string", "description": "Target Discord guild ID."},
                "action": {
                    "type": "string",
                    "enum": ["add", "remove", "create", "delete"],
                    "description": "Role management action.",
                },
                "user_id": {"type": "string", "description": "Target member ID (required for add/remove)."},
                "role_id": {"type": "string", "description": "Target role ID (required for add/remove/delete)."},
                "name": {"type": "string", "description": "Role name (for create)."},
                "color": {"type": "string", "description": "Hex RGB color such as '#3498db' (for create)."},
                "hoist": {"type": "boolean", "description": "Display role separately in member list (for create)."},
                "mentionable": {"type": "boolean", "description": "Allow role to be mentioned (for create)."},
                "reason": {"type": "string", "description": "Optional audit log reason."},
            },
            required=("guild_id", "action"),
        ),
        "annotations": _annotations(read_only=False, destructive=True, open_world=True),
    },
    {
        "name": "redbot_manage_channel",
        "description": "Create, edit, delete channels or pin/unpin messages in a server (requires allow_discord_writes enabled).",
        "inputSchema": _schema(
            {
                "guild_id": {"type": "string", "description": "Target Discord guild ID."},
                "action": {
                    "type": "string",
                    "enum": ["create_text", "create_voice", "edit", "delete", "pin", "unpin"],
                    "description": "Channel action.",
                },
                "channel_id": {"type": "string", "description": "Target channel ID (required for edit/delete/pin/unpin)."},
                "name": {"type": "string", "description": "Channel name (for create/edit)."},
                "topic": {"type": "string", "description": "Text channel topic (for create_text/edit)."},
                "category_id": {"type": "string", "description": "Category channel ID (for create/edit)."},
                "slowmode_delay": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 21600,
                    "description": "Slowmode seconds (for text channels).",
                },
                "message_id": {"type": "string", "description": "Message ID (required for pin/unpin)."},
                "reason": {"type": "string", "description": "Optional audit log reason."},
            },
            required=("guild_id", "action"),
        ),
        "annotations": _annotations(read_only=False, destructive=True, open_world=True),
    },
)


def negotiate_protocol_version(requested: Optional[str]) -> str:
    """Return ``requested`` when supported, else ``DEFAULT_PROTOCOL_VERSION``."""
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return DEFAULT_PROTOCOL_VERSION


def build_jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    """Wrap a JSON-RPC 2.0 success response."""
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def build_jsonrpc_error(
    req_id: Any,
    code: int,
    message: str,
    data: Any = None,
) -> dict[str, Any]:
    """Wrap a JSON-RPC 2.0 error response."""
    err: dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def build_tool_call_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    """Format an MCP ``tools/call`` result payload with JSON text content."""
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": bool(is_error),
    }


class MCPServerHandler:
    """Stateless JSON-RPC 2.0 dispatcher for Streamable HTTP MCP requests."""

    def __init__(
        self,
        tool_executor: ToolExecutor,
        *,
        tools: tuple[dict[str, Any], ...] = MCP_TOOLS,
        server_info: Optional[dict[str, str]] = None,
        instructions: str = MCP_SERVER_INSTRUCTIONS,
    ) -> None:
        self._tool_executor = tool_executor
        self._tools = tuple(tools)
        self._tool_names = {tool["name"] for tool in self._tools}
        self._server_info = dict(server_info or MCP_SERVER_INFO)
        self._instructions = instructions

    async def handle_payload(self, payload: Any) -> Optional[dict[str, Any]]:
        """Dispatch one parsed JSON-RPC 2.0 payload; return ``None`` for notifications."""
        if not isinstance(payload, dict):
            return build_jsonrpc_error(None, -32600, "Invalid Request: expected JSON object")

        req_id = payload.get("id")
        is_notification = "id" not in payload
        if payload.get("jsonrpc") != "2.0":
            return build_jsonrpc_error(req_id, -32600, "Invalid Request: missing jsonrpc '2.0'")
        method = payload.get("method")
        if not isinstance(method, str) or not method.strip():
            return build_jsonrpc_error(req_id, -32600, "Invalid Request: missing method")

        if is_notification:
            return None

        params = payload.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            return build_jsonrpc_error(req_id, -32602, "Invalid params: expected object")

        if method == "initialize":
            version = negotiate_protocol_version(params.get("protocolVersion"))
            return build_jsonrpc_result(
                req_id,
                {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": dict(self._server_info),
                    "instructions": self._instructions,
                },
            )

        if method == "ping":
            return build_jsonrpc_result(req_id, {})

        if method == "tools/list":
            return build_jsonrpc_result(req_id, {"tools": [dict(t) for t in self._tools]})

        if method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or tool_name not in self._tool_names:
                return build_jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name}")
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            elif not isinstance(arguments, dict):
                return build_jsonrpc_error(req_id, -32602, "Invalid arguments: expected object")

            try:
                result_payload, is_error = await self._tool_executor(tool_name, arguments)
            except Exception as exc:
                result_payload = {"ok": False, "error": f"Tool execution error: {exc}"}
                is_error = True
            return build_jsonrpc_result(
                req_id,
                build_tool_call_result(result_payload, is_error=is_error),
            )

        return build_jsonrpc_error(req_id, -32601, f"Method not found: {method}")
