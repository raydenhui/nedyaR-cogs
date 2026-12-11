"""Hermes Relay v1 wire protocol helpers, capability descriptor, and Discord formatting."""

from __future__ import annotations

import json
import mimetypes
import re
from typing import Any, Optional

CONTRACT_VERSION = 1
DISCORD_MAX_MESSAGE_LENGTH = 2000

SUPPORTED_OPS: tuple[str, ...] = (
    "send",
    "edit",
    "delete",
    "typing",
    "follow_up",
    "send_media",
    "prompt",
    "react",
    "thread_create",
    "thread_rename",
    "get_chat_info",
)

_PROMPT_PART_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_TYPED_COMMAND_RE = re.compile(r"^/([A-Za-z][A-Za-z0-9_-]*)(?:\s+(.*))?$", re.DOTALL)
_FENCE_OPEN_RE = re.compile(r"^```([^\n`]*)")


def build_discord_descriptor(
    label: str = "Discord (Redbot)",
    *,
    supports_context: bool = True,
) -> dict[str, Any]:
    """Build the Relay v1 CapabilityDescriptor payload for Discord."""
    return {
        "contract_version": CONTRACT_VERSION,
        "platform": "discord",
        "label": label,
        "max_message_length": DISCORD_MAX_MESSAGE_LENGTH,
        "supports_draft_streaming": False,
        "supports_edit": True,
        "supports_threads": True,
        "markdown_dialect": "discord",
        "len_unit": "chars",
        "emoji": "\U0001f47e",
        "platform_hint": "You are on Discord (via Redbot).",
        "pii_safe": False,
        "supports_context": supports_context,
        "supports_inchannel_continuable": False,
        "supports_block_formatting": False,
        "supported_ops": list(SUPPORTED_OPS),
    }


def encode_frame(frame: dict[str, Any]) -> str:
    """Serialize a Relay frame as newline-delimited JSON."""
    return json.dumps(frame, ensure_ascii=False) + "\n"


def parse_ndjson_chunk(buffer: str, chunk: str) -> tuple[list[dict[str, Any]], str]:
    """Append ``chunk`` to ``buffer`` and return ``(parsed_frames, trailing_buffer)``."""
    combined = buffer + chunk
    *lines, remainder = combined.split("\n")
    frames: list[dict[str, Any]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            frames.append(obj)
    return frames, remainder


def encode_prompt_token(prompt_id: str, option_id: str) -> str:
    """Encode an interactive prompt callback token ``hp1:<prompt_id>:<option_id>``."""
    if not _PROMPT_PART_RE.match(prompt_id) or not _PROMPT_PART_RE.match(option_id):
        raise ValueError("prompt_id and option_id must match [A-Za-z0-9_.-]{1,32}")
    token = f"hp1:{prompt_id}:{option_id}"
    if len(token) > 64:
        raise ValueError("Encoded prompt token exceeds 64 characters")
    return token


def decode_prompt_token(custom_id: Optional[str]) -> Optional[tuple[str, str]]:
    """Decode ``hp1:<prompt_id>:<option_id>``, returning ``None`` for foreign IDs."""
    if not custom_id or len(custom_id) > 64:
        return None
    parts = custom_id.split(":")
    if len(parts) != 3 or parts[0] != "hp1":
        return None
    if not _PROMPT_PART_RE.match(parts[1]) or not _PROMPT_PART_RE.match(parts[2]):
        return None
    return parts[1], parts[2]


def classify_attachment_kind(mime: Optional[str], filename: str = "") -> str:
    """Map an attachment MIME type or filename to ``image|audio|video|document``."""
    resolved = (mime or "").split(";", 1)[0].strip().lower()
    if not resolved and filename:
        guessed, _ = mimetypes.guess_type(filename)
        resolved = (guessed or "").lower()
    if resolved.startswith("image/"):
        return "image"
    if resolved.startswith("audio/"):
        return "audio"
    if resolved.startswith("video/"):
        return "video"
    return "document"


def parse_typed_command(text: str) -> Optional[tuple[str, str]]:
    """Extract ``(command_name, args)`` from a leading ``/cmd`` message, or ``None``."""
    stripped = (text or "").strip()
    if not stripped.startswith("/") or stripped.startswith("//"):
        return None
    match = _TYPED_COMMAND_RE.match(stripped)
    if not match:
        return None
    name = match.group(1).lower()
    args = (match.group(2) or "").strip()
    return name, args


def extract_chat_id_from_session_key(session_key: str) -> str:
    """Extract the chat_id discriminator from a Hermes ``agent:<ns>:discord:...`` key."""
    parts = (session_key or "").split(":")
    if len(parts) >= 5 and parts[0] == "agent" and parts[2] == "discord":
        return parts[4]
    if len(parts) >= 5:
        return parts[4]
    return ""


def _update_fence_state(segment: str, open_lang: Optional[str]) -> Optional[str]:
    """Track triple-backtick code fence state across lines in ``segment``."""
    state = open_lang
    for line in segment.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("```"):
            if state is None:
                match = _FENCE_OPEN_RE.match(stripped)
                state = match.group(1).strip() if match else ""
            else:
                state = None
    return state


def split_discord_message(text: str, limit: int = DISCORD_MAX_MESSAGE_LENGTH) -> list[str]:
    """Split text into Discord-sized chunks (<= ``limit``), preserving code fences."""
    if not text:
        return [""]
    if len(text) <= limit:
        return [text]
    if limit < 20:
        return [text[i : i + limit] for i in range(0, len(text), limit)]

    chunks: list[str] = []
    remaining = text
    open_lang: Optional[str] = None

    while remaining:
        prefix = f"```{open_lang}\n" if open_lang is not None else ""
        if len(prefix) + len(remaining) <= limit:
            chunks.append(prefix + remaining)
            break

        # Reserve space for closing ``` if splitting mid-fence.
        fence_close = "\n```" if open_lang is not None else ""
        available = limit - len(prefix) - len(fence_close)
        if available <= 0:
            # Degenerate ultra-long fence language tag; drop reopening tag safely.
            prefix = ""
            fence_close = ""
            open_lang = None
            available = limit

        window = remaining[:available]
        split_at = _find_split_index(window, available)
        piece = remaining[:split_at].rstrip()
        if not piece:
            piece = remaining[:split_at]

        next_open = _update_fence_state(piece, open_lang)
        if next_open is not None:
            # Re-check budget when a fence opened inside this chunk.
            close_suffix = "\n```"
            if len(prefix) + len(piece) + len(close_suffix) > limit:
                trim_limit = max(1, limit - len(prefix) - len(close_suffix))
                split_at = _find_split_index(remaining[:trim_limit], trim_limit)
                piece = remaining[:split_at].rstrip() or remaining[:split_at]
                next_open = _update_fence_state(piece, open_lang)
            if next_open is not None:
                chunk_text = prefix + piece + close_suffix
            else:
                chunk_text = prefix + piece
        else:
            chunk_text = prefix + piece

        chunks.append(chunk_text)
        tail = remaining[split_at:]
        remaining = tail.lstrip("\n") if next_open is not None else tail.lstrip("\n ")
        open_lang = next_open

    return chunks or [""]


def _find_split_index(window: str, fallback: int) -> int:
    """Choose a natural split boundary near the end of ``window``."""
    min_pos = max(1, fallback // 3)
    for sep in ("\n\n", "\n", " "):
        idx = window.rfind(sep)
        if idx >= min_pos:
            return idx + (len(sep) if sep != " " else 1)
    return fallback
