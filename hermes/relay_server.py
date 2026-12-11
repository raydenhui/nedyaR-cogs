"""Embedded aiohttp WebSocket + HTTP server implementing the Hermes Relay connector."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import uuid
from collections import OrderedDict
from typing import Any, Awaitable, Callable, Optional

from aiohttp import WSMsgType, web

from .auth import verify_bearer
from .economy import verify_webhook_signature
from .media_store import MediaError, MediaStore, MediaTooLargeError
from .protocol import (
    SUPPORTED_OPS,
    build_discord_descriptor,
    encode_frame,
    extract_chat_id_from_session_key,
    parse_ndjson_chunk,
)

log = logging.getLogger("red.nedyar.hermes.relay")

MAX_REQUEST_BYTES = 26 * 1024 * 1024  # > 25 MiB so /relay/media uploads succeed
MAX_BUFFERED_EVENTS = 100

OutboundCallback = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
MCPCallback = Callable[[Any], Awaitable[Optional[dict[str, Any]]]]
UsageWebhookCallback = Callable[[dict[str, Any]], Awaitable[Optional[dict[str, Any]]]]


class RelayServer:
    """Local HTTP + WebSocket Relay endpoint dialed by Hermes Gateway."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 42356,
        gateway_id: Optional[str] = None,
        secret: Optional[str] = None,
        bot_id: str = "",
        media_store: Optional[MediaStore] = None,
        on_outbound: Optional[OutboundCallback] = None,
        on_mcp: Optional[MCPCallback] = None,
        on_usage_webhook: Optional[UsageWebhookCallback] = None,
        mcp_enabled: bool = True,
        mcp_secret: Optional[str] = None,
        label: str = "Discord (Redbot)",
    ) -> None:
        self.host = host
        self.port = int(port)
        self.gateway_id = gateway_id
        self.secret = secret
        self.bot_id = str(bot_id or "")
        self.media_store = media_store if media_store is not None else MediaStore()
        self._on_outbound = on_outbound
        self._on_mcp = on_mcp
        self._on_usage_webhook = on_usage_webhook
        self.mcp_enabled = bool(mcp_enabled)
        self.mcp_secret = mcp_secret
        self.label = label

        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self._ws: Optional[web.WebSocketResponse] = None
        self._send_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()

        self._handshake_complete = False
        self._connected_gateway_id: Optional[str] = None
        self._buffered_only = False
        self._buffer: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._command_manifest: list[dict[str, Any]] = []
        self._last_policy: Optional[dict[str, Any]] = None
        self._usage_webhook_count: int = 0

    @property
    def is_listening(self) -> bool:
        return self._runner is not None and self._site is not None

    @property
    def is_connected(self) -> bool:
        return self._ws is not None and not self._ws.closed and self._handshake_complete

    @property
    def bound_port(self) -> int:
        if self._site and self._site._server and self._site._server.sockets:
            return int(self._site._server.sockets[0].getsockname()[1])
        return self.port

    @property
    def connected_gateway_id(self) -> Optional[str]:
        return self._connected_gateway_id if self.is_connected else None

    @property
    def buffered_only(self) -> bool:
        return self._buffered_only

    @property
    def buffered_count(self) -> int:
        return len(self._buffer)

    @property
    def command_manifest(self) -> list[dict[str, Any]]:
        return list(self._command_manifest)

    @property
    def last_policy(self) -> Optional[dict[str, Any]]:
        return dict(self._last_policy) if self._last_policy is not None else None

    @property
    def usage_webhook_count(self) -> int:
        return self._usage_webhook_count

    def update_credentials(
        self,
        *,
        gateway_id: Optional[str] = None,
        secret: Optional[str] = None,
        bot_id: Optional[str] = None,
    ) -> None:
        if gateway_id is not None:
            self.gateway_id = gateway_id
        if secret is not None:
            self.secret = secret
        if bot_id is not None:
            self.bot_id = str(bot_id)

    def set_outbound_handler(self, handler: OutboundCallback) -> None:
        self._on_outbound = handler

    def set_mcp_handler(self, handler: Optional[MCPCallback]) -> None:
        self._on_mcp = handler

    def set_usage_webhook_handler(self, handler: Optional[UsageWebhookCallback]) -> None:
        self._on_usage_webhook = handler

    def update_mcp(
        self,
        *,
        enabled: Optional[bool] = None,
        secret: Optional[str] = None,
    ) -> None:
        if enabled is not None:
            self.mcp_enabled = bool(enabled)
        if secret is not None:
            self.mcp_secret = secret

    async def start(self) -> None:
        """Bind and start the HTTP/WebSocket server."""
        if self.is_listening:
            return
        app = web.Application(client_max_size=MAX_REQUEST_BYTES)
        app.router.add_get("/relay", self._handle_ws)
        app.router.add_post("/relay/media", self._handle_media_upload)
        app.router.add_get("/relay/media/{media_id}", self._handle_media_download)
        app.router.add_post("/relay/policy", self._handle_policy)
        app.router.add_post("/relay/usage", self._handle_usage_webhook)
        app.router.add_post("/mcp", self._handle_mcp_post)
        app.router.add_get("/mcp", self._handle_mcp_method_not_allowed)
        app.router.add_delete("/mcp", self._handle_mcp_delete)
        app.router.add_get("/health", self._handle_health)

        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, host=self.host, port=self.port)
        try:
            await site.start()
        except Exception:
            await runner.cleanup()
            raise
        self._runner = runner
        self._site = site
        log.info("Hermes Relay listening on %s:%s", self.host, self.bound_port)

    async def stop(self) -> None:
        """Cancel active outbound tasks, close the WS, and stop the server."""
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

        if self._ws is not None and not self._ws.closed:
            with contextlib.suppress(Exception):
                await self._ws.close(code=1001, message=b"server stopping")
        self._ws = None
        self._handshake_complete = False
        self._connected_gateway_id = None

        if self._runner is not None:
            with contextlib.suppress(Exception):
                await self._runner.cleanup()
        self._runner = None
        self._site = None

    async def push_inbound(self, event: dict[str, Any]) -> str:
        """Push an inbound ``MessageEvent`` to Hermes or buffer during going-idle.

        Returns ``"delivered"``, ``"buffered"``, or ``"disconnected"``.
        """
        ws = self._ws
        if ws is not None and not ws.closed and self._handshake_complete and not self._buffered_only:
            try:
                await self._send_frame(ws, {"type": "inbound", "event": event})
                return "delivered"
            except Exception:
                log.debug("Failed sending inbound frame over Relay WS", exc_info=True)
                return "disconnected"

        if self._buffered_only:
            buffer_id = uuid.uuid4().hex
            while len(self._buffer) >= MAX_BUFFERED_EVENTS:
                self._buffer.popitem(last=False)
            self._buffer[buffer_id] = event
            return "buffered"

        return "disconnected"

    async def _send_frame(self, ws: web.WebSocketResponse, frame: dict[str, Any]) -> None:
        payload = encode_frame(frame)
        async with self._send_lock:
            if ws.closed:
                raise RuntimeError("WebSocket closed")
            await ws.send_str(payload)

    async def _handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        auth_res = verify_bearer(
            request.headers.get("Authorization"),
            self.secret,
            expected_gateway_id=self.gateway_id or None,
        )
        ws = web.WebSocketResponse(heartbeat=30.0)
        await ws.prepare(request)

        if not auth_res.ok:
            log.warning("Rejected Relay WS upgrade: %s", auth_res.reason)
            await ws.close(code=4401, message=auth_res.reason.encode("ascii"))
            return ws

        # Replace any stale prior connection cleanly.
        previous = self._ws
        if previous is not None and previous is not ws and not previous.closed:
            with contextlib.suppress(Exception):
                await previous.close(code=1000, message=b"replaced by newer connection")

        self._ws = ws
        self._handshake_complete = False
        self._connected_gateway_id = auth_res.gateway_id
        self._buffered_only = False
        ndjson_buf = ""

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    chunk = msg.data
                elif msg.type == WSMsgType.BINARY:
                    chunk = msg.data.decode("utf-8", errors="replace")
                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE, WSMsgType.CLOSED):
                    break
                else:
                    continue

                frames, ndjson_buf = parse_ndjson_chunk(ndjson_buf, chunk)
                for frame in frames:
                    await self._dispatch_ws_frame(ws, frame)
        finally:
            if self._ws is ws:
                self._ws = None
                self._handshake_complete = False
                self._connected_gateway_id = None
        return ws

    async def _dispatch_ws_frame(self, ws: web.WebSocketResponse, frame: dict[str, Any]) -> None:
        ftype = frame.get("type")
        if ftype == "hello":
            manifest = frame.get("command_manifest")
            if isinstance(manifest, list):
                self._command_manifest = [m for m in manifest if isinstance(m, dict)]
            self._handshake_complete = True
            self._buffered_only = False
            descriptor = build_discord_descriptor(label=self.label)
            await self._send_frame(ws, {"type": "descriptor", "descriptor": descriptor})
            # Drain any events buffered while the gateway was idle.
            for buffer_id, buffered_event in list(self._buffer.items()):
                await self._send_frame(
                    ws,
                    {"type": "inbound", "event": buffered_event, "bufferId": buffer_id},
                )
        elif ftype == "outbound":
            task = asyncio.create_task(self._run_outbound(ws, frame))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif ftype == "interrupt":
            session_key = str(frame.get("session_key") or "")
            chat_id = extract_chat_id_from_session_key(session_key)
            await self._send_frame(
                ws,
                {
                    "type": "interrupt_inbound",
                    "session_key": session_key,
                    "chat_id": chat_id,
                },
            )
        elif ftype == "going_idle":
            self._buffered_only = True
            await self._send_frame(ws, {"type": "going_idle_ack"})
        elif ftype == "inbound_ack":
            buffer_id = str(frame.get("bufferId") or "")
            if buffer_id:
                self._buffer.pop(buffer_id, None)

    async def _run_outbound(self, ws: web.WebSocketResponse, frame: dict[str, Any]) -> None:
        req_id = str(frame.get("requestId") or "")
        action = frame.get("action")
        if not isinstance(action, dict):
            result: dict[str, Any] = {"success": False, "error": "Invalid outbound action"}
        elif self._on_outbound is None:
            result = {"success": False, "error": "No outbound handler configured"}
        else:
            try:
                result = await self._on_outbound(action)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("Outbound handler raised for op=%s", action.get("op"))
                result = {"success": False, "error": f"Discord bridge error: {exc}"}

        if ws.closed:
            return
        with contextlib.suppress(Exception):
            await self._send_frame(
                ws,
                {"type": "outbound_result", "requestId": req_id, "result": result},
            )

    def _check_http_auth(self, request: web.Request) -> Optional[web.Response]:
        auth_res = verify_bearer(
            request.headers.get("Authorization"),
            self.secret,
            expected_gateway_id=self.gateway_id or None,
        )
        if not auth_res.ok:
            return web.json_response({"error": auth_res.reason}, status=401)
        return None

    async def _handle_media_upload(self, request: web.Request) -> web.Response:
        denied = self._check_http_auth(request)
        if denied is not None:
            return denied

        if request.content_length and request.content_length > self.media_store.max_bytes:
            return web.json_response({"error": "payload too large"}, status=413)

        try:
            data = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return web.json_response({"error": "payload too large"}, status=413)

        content_type = request.headers.get("Content-Type", "application/octet-stream")
        filename = request.headers.get("X-Media-Filename", "")
        try:
            item = self.media_store.put(data, content_type=content_type, filename=filename)
        except MediaTooLargeError as exc:
            return web.json_response({"error": str(exc)}, status=413)
        except MediaError as exc:
            return web.json_response({"error": str(exc)}, status=400)

        return web.json_response({"id": item.id, "size": len(item.data)}, status=201)

    async def _handle_media_download(self, request: web.Request) -> web.Response:
        denied = self._check_http_auth(request)
        if denied is not None:
            return denied

        media_id = request.match_info.get("media_id", "")
        item = self.media_store.get(media_id)
        if item is None:
            return web.json_response({"error": "not found"}, status=404)

        headers = {}
        if item.filename:
            safe_name = item.filename.replace('"', "").replace("\r", "").replace("\n", "")
            headers["Content-Disposition"] = f'inline; filename="{safe_name}"'
        return web.Response(body=item.data, content_type=item.content_type, headers=headers)

    async def _handle_policy(self, request: web.Request) -> web.Response:
        denied = self._check_http_auth(request)
        if denied is not None:
            return denied

        try:
            payload = await request.json()
        except (json.JSONDecodeError, ValueError):
            return web.json_response({"error": "invalid json"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"error": "expected object"}, status=400)

        self._last_policy = payload
        return web.json_response({"ok": True}, status=200)

    def _check_webhook_auth(self, raw_body: bytes, request: web.Request) -> Optional[web.Response]:
        sig = request.headers.get("X-Hermes-Signature-256")
        if verify_webhook_signature(raw_body, sig, (self.secret, self.mcp_secret)):
            return None

        auth_header = request.headers.get("Authorization") or ""
        scheme, _, token = auth_header.partition(" ")
        raw_token = token.strip()
        if scheme.lower() == "bearer" and raw_token:
            for static_secret in (self.secret, self.mcp_secret):
                if static_secret and hmac.compare_digest(raw_token, static_secret):
                    return None
            if verify_bearer(
                auth_header,
                self.secret,
                expected_gateway_id=self.gateway_id or None,
            ).ok:
                return None

        return web.json_response({"error": "unauthorized"}, status=401)

    async def _handle_usage_webhook(self, request: web.Request) -> web.Response:
        try:
            raw_body = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return web.json_response({"error": "payload too large"}, status=413)

        denied = self._check_webhook_auth(raw_body, request)
        if denied is not None:
            return denied

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return web.json_response({"error": "invalid json"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"error": "expected object"}, status=400)

        self._usage_webhook_count += 1
        result: Optional[dict[str, Any]] = None
        if self._on_usage_webhook is not None:
            try:
                result = await self._on_usage_webhook(payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Usage webhook handler failed")
                return web.json_response({"error": "usage handler failed"}, status=500)

        return web.json_response(result if isinstance(result, dict) else {"ok": True}, status=200)

    def _check_mcp_auth(self, request: web.Request) -> Optional[web.Response]:
        if not self.mcp_enabled or self._on_mcp is None:
            return web.json_response({"error": "mcp disabled"}, status=404)
        auth_header = request.headers.get("Authorization") or ""
        scheme, _, token = auth_header.partition(" ")
        raw_token = token.strip()
        if scheme.lower() != "bearer" or not raw_token:
            return web.json_response({"error": "missing bearer token"}, status=401)
        static_secret = self.mcp_secret or self.secret
        if static_secret and hmac.compare_digest(raw_token, static_secret):
            return None
        if verify_bearer(
            auth_header,
            self.secret,
            expected_gateway_id=self.gateway_id or None,
        ).ok:
            return None
        return web.json_response({"error": "unauthorized"}, status=401)

    async def _handle_mcp_method_not_allowed(self, _request: web.Request) -> web.Response:
        if not self.mcp_enabled or self._on_mcp is None:
            return web.json_response({"error": "mcp disabled"}, status=404)
        return web.Response(status=405, headers={"Allow": "POST, DELETE"})

    async def _handle_mcp_delete(self, request: web.Request) -> web.Response:
        denied = self._check_mcp_auth(request)
        if denied is not None:
            return denied
        return web.json_response({"ok": True}, status=200)

    async def _handle_mcp_post(self, request: web.Request) -> web.Response:
        denied = self._check_mcp_auth(request)
        if denied is not None:
            return denied
        try:
            payload = await request.json()
        except (json.JSONDecodeError, ValueError):
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status=400,
            )
        response = await self._on_mcp(payload)
        if response is None:
            return web.Response(status=202)
        return web.json_response(response, status=200)

    async def _handle_health(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "listening": self.is_listening,
                "connected": self.is_connected,
                "platform": "discord",
                "bot_id": self.bot_id,
                "gateway_id": self.connected_gateway_id,
                "buffered_count": self.buffered_count,
                "buffered_only": self._buffered_only,
                "manifest_commands": len(self._command_manifest),
                "advertised_ops": list(SUPPORTED_OPS),
                "mcp_enabled": bool(self.mcp_enabled and self._on_mcp is not None),
                "usage_webhook_events": self._usage_webhook_count,
            }
        )
