"""Pure economy billing policy, usage correlation, and credit calculation helpers."""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

from .policy import normalize_profile_name
from .protocol import parse_typed_command

VALID_NOTIFY_MODES: tuple[str, ...] = ("off", "reply", "reaction", "dm", "button")
PRIVATE_NOTIFY_MODES: frozenset[str] = frozenset({"dm", "button"})
VALID_ROUNDING_MODES: tuple[str, ...] = ("ceil", "round", "floor")
VALID_USAGE_MODES: tuple[str, ...] = ("auto", "webhook_only", "estimate_only")

_RECEIPT_ID_RE = re.compile(r"^[a-f0-9]{16,32}$")
_MAX_STORED_RECEIPTS = 512
_RECEIPT_TTL_SECONDS = 86400.0

FREE_HERMES_COMMANDS: frozenset[str] = frozenset(
    {
        "new",
        "reset",
        "status",
        "usage",
        "stop",
        "help",
        "model",
        "reasoning",
        "personality",
        "title",
        "resume",
        "sethome",
        "approve",
        "deny",
        "undo",
        "thread",
        "branch",
        "insights",
        "skills",
        "voice",
        "footer",
        "yolo",
        "reload",
        "ping",
        "cron",
        "update",
    }
)

BILLABLE_HERMES_COMMANDS: frozenset[str] = frozenset(
    {
        "btw",
        "bg",
        "queue",
        "steer",
        "retry",
        "compress",
    }
)

DEFAULT_CHARS_PER_TOKEN = 4.0
_MAX_TRACKED_TURNS = 256
_MAX_SEEN_DELIVERIES = 2048
_ALLOWED_WEBHOOK_PLATFORMS = frozenset({"", "discord", "relay"})


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_nonneg_int(value: Any, default: int = 0) -> int:
    return max(0, _as_int(value, default))


def _as_nonneg_float(value: Any, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(parsed) or math.isinf(parsed):
        return default
    return max(0.0, parsed)


def _normalize_id_tuple(values: Any) -> tuple[int, ...]:
    if not values:
        return ()
    seen: set[int] = set()
    out: list[int] = []
    for item in values:
        try:
            uid = int(item)
        except (TypeError, ValueError):
            continue
        if uid not in seen:
            seen.add(uid)
            out.append(uid)
    return tuple(out)


@dataclass(frozen=True)
class EconomyPolicy:
    """Per-guild (or DM) usage-based Economy billing policy."""

    enabled: bool = False
    base_cost: int = 0
    credits_per_1k_input: float = 1.0
    credits_per_1k_output: float = 4.0
    credits_per_1k_cache_read: float = 0.1
    min_charge: int = 1
    max_charge: int = 0
    min_balance: int = 1
    exempt_owners: bool = True
    exempt_users: tuple[int, ...] = ()
    exempt_roles: tuple[int, ...] = ()
    charge_free_commands: bool = False
    notify_mode: str = "reply"
    rounding: str = "ceil"
    usage_mode: str = "auto"
    chars_per_token: float = DEFAULT_CHARS_PER_TOKEN

    @classmethod
    def from_mapping(
        cls,
        data: Mapping[str, Any],
        *,
        prefix: str = "economy_",
    ) -> "EconomyPolicy":
        """Build an ``EconomyPolicy`` from a Red Config dict."""

        def get(key: str, default: Any) -> Any:
            full = f"{prefix}{key}"
            if full in data:
                return data[full]
            if key in data:
                return data[key]
            return default

        notify_raw = str(get("notify_mode", "reply") or "reply").strip().lower()
        notify_mode = notify_raw if notify_raw in VALID_NOTIFY_MODES else "reply"

        rounding_raw = str(get("rounding", "ceil") or "ceil").strip().lower()
        rounding = rounding_raw if rounding_raw in VALID_ROUNDING_MODES else "ceil"

        usage_raw = str(get("usage_mode", "auto") or "auto").strip().lower()
        usage_mode = usage_raw if usage_raw in VALID_USAGE_MODES else "auto"

        cpt = _as_nonneg_float(get("chars_per_token", DEFAULT_CHARS_PER_TOKEN), DEFAULT_CHARS_PER_TOKEN)
        cpt = max(0.5, min(20.0, cpt))

        return cls(
            enabled=bool(get("enabled", False)),
            base_cost=_as_nonneg_int(get("base_cost", 0), 0),
            credits_per_1k_input=_as_nonneg_float(get("credits_per_1k_input", 1.0), 1.0),
            credits_per_1k_output=_as_nonneg_float(get("credits_per_1k_output", 4.0), 4.0),
            credits_per_1k_cache_read=_as_nonneg_float(get("credits_per_1k_cache_read", 0.1), 0.1),
            min_charge=_as_nonneg_int(get("min_charge", 1), 1),
            max_charge=_as_nonneg_int(get("max_charge", 0), 0),
            min_balance=_as_nonneg_int(get("min_balance", 1), 1),
            exempt_owners=bool(get("exempt_owners", True)),
            exempt_users=_normalize_id_tuple(get("exempt_users", ())),
            exempt_roles=_normalize_id_tuple(get("exempt_roles", ())),
            charge_free_commands=bool(get("charge_free_commands", False)),
            notify_mode=notify_mode,
            rounding=rounding,
            usage_mode=usage_mode,
            chars_per_token=cpt,
        )

    @classmethod
    def for_dm_mapping(cls, data: Mapping[str, Any]) -> "EconomyPolicy":
        """Build the global DM ``EconomyPolicy`` from global Red Config."""
        return cls.from_mapping(data, prefix="dm_economy_")


@dataclass(frozen=True)
class TokenUsage:
    """Normalized token usage snapshot for a single Hermes turn or API call."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    api_calls: int = 0
    model: str = ""
    provider: str = ""
    source: str = "exact"  # exact | estimate

    @property
    def prompt_tokens(self) -> int:
        return max(0, self.input_tokens) + max(0, self.cache_read_tokens) + max(0, self.cache_write_tokens)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + max(0, self.output_tokens)


@dataclass(frozen=True)
class CostCalculation:
    """Calculated Economy charge in credits."""

    credits: int
    raw_credits: float
    usage: TokenUsage


@dataclass
class TrackedTurn:
    """Mutable correlation state for an active Discord -> Hermes turn."""

    local_turn_id: str
    message_id: str
    user_id: str
    guild_id: Optional[int]
    channel_id: str
    profile: str
    prompt_text: str
    input_chars: int
    policy: EconomyPolicy
    created_at: float
    last_activity_at: float
    session_key: str = ""
    session_id: str = ""
    hermes_turn_id: str = ""
    api_request_ids: set[str] = field(default_factory=set)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    api_calls: int = 0
    model: str = ""
    provider: str = ""
    received_exact_usage: bool = False
    webhook_correlated: bool = False
    post_llm_received: bool = False
    processing_started: bool = False
    relay_completed: bool = False
    sent_message_lengths: dict[str, int] = field(default_factory=dict)
    settled: bool = False

    @property
    def output_chars(self) -> int:
        return sum(self.sent_message_lengths.values())

    def exact_usage(self) -> TokenUsage:
        return TokenUsage(
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cache_read_tokens=self.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens,
            reasoning_tokens=self.reasoning_tokens,
            api_calls=self.api_calls,
            model=self.model,
            provider=self.provider,
            source="exact",
        )


def is_billable_command(command_text: str, *, charge_free_commands: bool = False) -> bool:
    """Return True if a slash/typed command invokes LLM work or billing is forced."""
    parsed = parse_typed_command(command_text or "")
    if parsed is None:
        return True
    name, _args = parsed
    if name in BILLABLE_HERMES_COMMANDS:
        return True
    if name in FREE_HERMES_COMMANDS:
        return bool(charge_free_commands)
    return True


def is_user_exempt(
    user_id: int,
    role_ids: Iterable[int],
    *,
    is_owner: bool,
    policy: EconomyPolicy,
) -> bool:
    """Return True if ``user_id`` should not be billed under ``policy``."""
    if is_owner and policy.exempt_owners:
        return True
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        uid = -1
    if uid in policy.exempt_users:
        return True
    if policy.exempt_roles:
        if set(role_ids).intersection(policy.exempt_roles):
            return True
    return False


def required_balance_for_turn(policy: EconomyPolicy) -> int:
    """Return minimum required credits before sending a turn to Hermes."""
    if not policy.enabled:
        return 0
    return max(max(0, policy.min_balance), max(0, policy.base_cost))


def estimate_tokens_from_chars(
    chars: int,
    chars_per_token: float = DEFAULT_CHARS_PER_TOKEN,
) -> int:
    """Estimate token count from character length when exact telemetry is unavailable."""
    if chars <= 0:
        return 0
    cpt = max(0.5, float(chars_per_token or DEFAULT_CHARS_PER_TOKEN))
    return max(1, int(math.ceil(round(chars / cpt, 9))))


def calculate_usage_cost(usage: TokenUsage, policy: EconomyPolicy) -> CostCalculation:
    """Compute credits to withdraw for ``usage`` under ``policy``.

    ``usage.output_tokens`` in Hermes ``CanonicalUsage`` already includes
    ``reasoning_tokens``; ``cache_write_tokens`` are uncached input-tier tokens.
    """
    if usage.total_tokens <= 0 and usage.api_calls <= 0 and policy.base_cost <= 0:
        return CostCalculation(credits=0, raw_credits=0.0, usage=usage)

    billable_input = max(0, usage.input_tokens) + max(0, usage.cache_write_tokens)
    billable_output = max(0, usage.output_tokens)
    billable_cache_read = max(0, usage.cache_read_tokens)

    variable = (
        (billable_input * policy.credits_per_1k_input) / 1000.0
        + (billable_output * policy.credits_per_1k_output) / 1000.0
        + (billable_cache_read * policy.credits_per_1k_cache_read) / 1000.0
    )
    raw = round(float(policy.base_cost) + variable, 9)

    if policy.rounding == "floor":
        credits = int(math.floor(raw))
    elif policy.rounding == "round":
        credits = int(round(raw))
    else:
        credits = int(math.ceil(raw))

    if policy.min_charge > 0:
        credits = max(credits, policy.min_charge)
    if policy.max_charge > 0:
        credits = min(credits, policy.max_charge)
    credits = max(0, credits)
    return CostCalculation(credits=credits, raw_credits=raw, usage=usage)


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: Optional[str],
    secrets: Iterable[Optional[str]],
) -> bool:
    """Verify Hermes ``X-Hermes-Signature-256: sha256=<hex>`` HMAC over ``raw_body``."""
    if not signature_header:
        return False
    scheme, sep, provided = signature_header.strip().partition("=")
    if not sep or scheme.lower() != "sha256" or not provided:
        return False
    provided_norm = provided.strip().lower()
    for secret in secrets:
        if not secret:
            continue
        expected = hmac.new(str(secret).encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(provided_norm, expected):
            return True
    return False


def _find_usage_mapping(payload: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    extra = payload.get("extra")
    if isinstance(extra, Mapping):
        if isinstance(extra.get("usage"), Mapping) and extra["usage"]:
            return extra["usage"]
        resp = extra.get("response")
        if isinstance(resp, Mapping) and isinstance(resp.get("usage"), Mapping) and resp["usage"]:
            return resp["usage"]
    if isinstance(payload.get("usage"), Mapping) and payload["usage"]:
        return payload["usage"]
    return None


def extract_webhook_usage(payload: Mapping[str, Any]) -> Optional[TokenUsage]:
    """Extract normalized ``TokenUsage`` from a ``post_api_request`` webhook payload."""
    usage_map = _find_usage_mapping(payload)
    if usage_map is None:
        return None

    extra = payload.get("extra") if isinstance(payload.get("extra"), Mapping) else {}
    cache_read = _as_nonneg_int(usage_map.get("cache_read_tokens"), 0)
    if cache_read == 0 and isinstance(usage_map.get("prompt_tokens_details"), Mapping):
        cache_read = _as_nonneg_int(usage_map["prompt_tokens_details"].get("cached_tokens"), 0)
    cache_write = _as_nonneg_int(usage_map.get("cache_write_tokens"), 0)

    if "input_tokens" in usage_map and usage_map.get("input_tokens") is not None:
        input_tokens = _as_nonneg_int(usage_map.get("input_tokens"), 0)
    else:
        prompt_total = _as_nonneg_int(usage_map.get("prompt_tokens"), 0)
        input_tokens = max(0, prompt_total - cache_read - cache_write)

    if "output_tokens" in usage_map and usage_map.get("output_tokens") is not None:
        output_tokens = _as_nonneg_int(usage_map.get("output_tokens"), 0)
    else:
        output_tokens = _as_nonneg_int(usage_map.get("completion_tokens"), 0)

    reasoning_tokens = _as_nonneg_int(usage_map.get("reasoning_tokens"), 0)
    if reasoning_tokens == 0:
        for details_key in ("output_tokens_details", "completion_tokens_details"):
            details = usage_map.get(details_key)
            if isinstance(details, Mapping):
                reasoning_tokens = _as_nonneg_int(
                    details.get("reasoning_tokens", details.get("thinking_tokens", 0)),
                    0,
                )
                if reasoning_tokens:
                    break

    resp = extra.get("response") if isinstance(extra.get("response"), Mapping) else {}
    model = str(
        extra.get("response_model")
        or resp.get("model")
        or extra.get("model")
        or payload.get("model")
        or ""
    ).strip()
    provider = str(extra.get("provider") or payload.get("provider") or "").strip()

    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        reasoning_tokens=reasoning_tokens,
        api_calls=1,
        model=model,
        provider=provider,
        source="exact",
    )


def is_private_notify_mode(notify_mode: str) -> bool:
    """Return True when ``notify_mode`` keeps charge receipts and balances private."""
    return str(notify_mode or "").strip().lower() in PRIVATE_NOTIFY_MODES


def encode_receipt_token(receipt_id: str) -> str:
    """Encode a private Economy receipt button token ``he1:<receipt_id>``."""
    rid = str(receipt_id or "").strip().lower()
    if not _RECEIPT_ID_RE.match(rid):
        raise ValueError("receipt_id must match [a-f0-9]{16,32}")
    return f"he1:{rid}"


def decode_receipt_token(custom_id: Optional[str]) -> Optional[str]:
    """Decode ``he1:<receipt_id>``, returning ``None`` for foreign or invalid IDs."""
    if not custom_id or len(custom_id) > 40:
        return None
    prefix, sep, rid = custom_id.partition(":")
    if not sep or prefix != "he1" or not _RECEIPT_ID_RE.match(rid):
        return None
    return rid


@dataclass(frozen=True)
class EconomyReceipt:
    """Stored private Economy charge receipt served via ephemeral button interaction."""

    receipt_id: str
    user_id: int
    guild_id: Optional[int]
    channel_id: int
    notice_text: str
    created_at: float


class ReceiptStore:
    """Bounded FIFO + TTL in-memory store for private Economy receipt button clicks."""

    def __init__(
        self,
        *,
        max_items: int = _MAX_STORED_RECEIPTS,
        ttl_seconds: float = _RECEIPT_TTL_SECONDS,
    ) -> None:
        self._max_items = max(1, int(max_items))
        self._ttl_seconds = max(0.0, float(ttl_seconds))
        self._items: OrderedDict[str, EconomyReceipt] = OrderedDict()

    def __len__(self) -> int:
        return len(self._items)

    def _sweep_expired(self, now: float) -> None:
        if self._ttl_seconds <= 0:
            return
        expired = [
            rid
            for rid, item in self._items.items()
            if (now - item.created_at) >= self._ttl_seconds
        ]
        for rid in expired:
            self._items.pop(rid, None)

    def put(self, receipt: EconomyReceipt, *, now: Optional[float] = None) -> None:
        """Store ``receipt``, pruning expired entries and evicting oldest above capacity."""
        ts = time.monotonic() if now is None else float(now)
        self._sweep_expired(ts)
        self._items[receipt.receipt_id] = receipt
        self._items.move_to_end(receipt.receipt_id)
        while len(self._items) > self._max_items:
            self._items.popitem(last=False)

    def get(self, receipt_id: str, *, now: Optional[float] = None) -> Optional[EconomyReceipt]:
        """Return ``receipt_id`` if present and unexpired, otherwise ``None``."""
        ts = time.monotonic() if now is None else float(now)
        item = self._items.get(receipt_id)
        if item is None:
            return None
        if self._ttl_seconds > 0 and (ts - item.created_at) >= self._ttl_seconds:
            self._items.pop(receipt_id, None)
            return None
        return item

    def clear(self) -> None:
        """Remove all stored receipts."""
        self._items.clear()


def format_charge_notice(
    *,
    charged: int,
    expected: int,
    balance: int,
    currency: str,
    usage: TokenUsage,
    subtext: bool = True,
    context_label: str = "",
    context_url: str = "",
) -> str:
    """Format a compact Discord receipt line for a settled turn."""
    curr = currency or "credits"
    if usage.source == "estimate":
        token_part = f"est ~{usage.input_tokens:,} in / {usage.output_tokens:,} out tokens"
    else:
        cache_part = f" / {usage.cache_read_tokens:,} cached" if usage.cache_read_tokens > 0 else ""
        token_part = f"{usage.input_tokens:,} in / {usage.output_tokens:,} out{cache_part} tokens"

    if charged < expected:
        charge_part = f"Charged **{charged:,} {curr}** (capped from {expected:,} at balance)"
    else:
        charge_part = f"Charged **{charged:,} {curr}**"

    prefix = "-# " if subtext else ""
    base = f"{prefix}\U0001fa99 {charge_part} ({token_part}) \u2022 Balance: **{balance:,} {curr}**"
    if context_label and context_url:
        return f"{base}\n-# {context_label} \u2022 [Jump to message]({context_url})"
    if context_label:
        return f"{base}\n-# {context_label}"
    if context_url:
        return f"{base}\n-# [Jump to message]({context_url})"
    return base


def format_insufficient_balance_notice(
    *,
    required: int,
    currency: str,
    balance: Optional[int] = None,
) -> str:
    """Format an insufficient-balance refusal, optionally hiding current balance."""
    curr = currency or "credits"
    if balance is not None:
        return (
            f"Insufficient balance to talk to Hermes. "
            f"You need at least **{required:,} {curr}** "
            f"(current balance: **{balance:,} {curr}**)."
        )
    return (
        f"Insufficient balance to talk to Hermes. "
        f"You need at least **{required:,} {curr}** "
        f"(check your balance privately with your server's bank command or `[p]hermes economy usage`)."
    )


class TurnUsageCorrelator:
    """Bounded in-memory correlator linking Discord turns with Relay & Hermes webhook telemetry."""

    def __init__(
        self,
        *,
        max_turns: int = _MAX_TRACKED_TURNS,
        max_seen_deliveries: int = _MAX_SEEN_DELIVERIES,
    ) -> None:
        self._max_turns = max(16, int(max_turns))
        self._max_seen_deliveries = max(64, int(max_seen_deliveries))
        self._turns: OrderedDict[str, TrackedTurn] = OrderedDict()
        self._by_message_id: dict[str, str] = {}
        self._by_hermes_turn: dict[tuple[str, str], str] = {}
        self._by_session_id: dict[str, str] = {}
        self._seen_deliveries: OrderedDict[str, None] = OrderedDict()

    def _drop_turn(self, local_turn_id: str) -> Optional[TrackedTurn]:
        turn = self._turns.pop(local_turn_id, None)
        if turn is None:
            return None
        if self._by_message_id.get(turn.message_id) == local_turn_id:
            self._by_message_id.pop(turn.message_id, None)
        if turn.session_id and self._by_session_id.get(turn.session_id) == local_turn_id:
            self._by_session_id.pop(turn.session_id, None)
        if turn.session_id and turn.hermes_turn_id:
            key = (turn.session_id, turn.hermes_turn_id)
            if self._by_hermes_turn.get(key) == local_turn_id:
                self._by_hermes_turn.pop(key, None)
        return turn

    def register_turn(
        self,
        *,
        message_id: str,
        user_id: str,
        guild_id: Optional[int],
        channel_id: str,
        profile: Optional[str],
        prompt_text: str,
        input_chars: int,
        policy: EconomyPolicy,
        now: Optional[float] = None,
    ) -> TrackedTurn:
        """Register an inbound Discord turn that passed economy admission."""
        ts = time.monotonic() if now is None else float(now)
        turn_id = uuid.uuid4().hex
        norm_profile = normalize_profile_name(profile) or "default"
        turn = TrackedTurn(
            local_turn_id=turn_id,
            message_id=str(message_id),
            user_id=str(user_id),
            guild_id=int(guild_id) if guild_id is not None else None,
            channel_id=str(channel_id),
            profile=norm_profile,
            prompt_text=(prompt_text or "").strip(),
            input_chars=max(0, int(input_chars)),
            policy=policy,
            created_at=ts,
            last_activity_at=ts,
        )
        self._turns[turn_id] = turn
        self._turns.move_to_end(turn_id)
        if turn.message_id:
            self._by_message_id[turn.message_id] = turn_id
        while len(self._turns) > self._max_turns:
            oldest_id = next(iter(self._turns))
            self._drop_turn(oldest_id)
        return turn

    def get_turn(self, local_turn_id: str) -> Optional[TrackedTurn]:
        return self._turns.get(local_turn_id)

    def mark_settled(self, local_turn_id: str) -> Optional[TrackedTurn]:
        turn = self._turns.get(local_turn_id)
        if turn is None:
            return None
        turn.settled = True
        return turn

    def _find_outbound_turn(
        self,
        chat_id: str,
        metadata: Mapping[str, Any],
    ) -> Optional[TrackedTurn]:
        reply_to = str(metadata.get("reply_to_message_id") or metadata.get("reply_to") or "").strip()
        if reply_to:
            tid = self._by_message_id.get(reply_to)
            if tid and (turn := self._turns.get(tid)) is not None and not turn.settled:
                return turn

        hint_user = str(metadata.get("user_id") or "").strip()
        fallback: Optional[TrackedTurn] = None
        for turn in reversed(self._turns.values()):
            if turn.settled or turn.channel_id != str(chat_id):
                continue
            if hint_user and turn.user_id == hint_user:
                return turn
            if fallback is None:
                fallback = turn
        return fallback

    def record_outbound(
        self,
        chat_id: str,
        op: str,
        content: str,
        metadata: Mapping[str, Any],
        result: Mapping[str, Any],
        *,
        now: Optional[float] = None,
    ) -> Optional[TrackedTurn]:
        """Track outbound Discord deliveries, typing keepalives, and ack reactions."""
        if not result.get("success"):
            return None
        ts = time.monotonic() if now is None else float(now)

        if op == "react":
            mid = str(metadata.get("message_id") or "").strip()
            if mid and (tracked_id := self._by_message_id.get(mid)):
                turn = self._turns.get(tracked_id)
            else:
                turn = self._find_outbound_turn(chat_id, metadata)
            if turn is None or turn.settled:
                return None
            emoji = str(metadata.get("emoji") or content or "").strip()
            remove = bool(metadata.get("remove", False))
            if emoji == "\U0001f440" and not remove:
                turn.processing_started = True
            elif (emoji == "\U0001f440" and remove) or (emoji in ("\u2705", "\u274c") and not remove):
                turn.relay_completed = True
            turn.last_activity_at = ts
            return turn

        if op == "typing":
            turn = self._find_outbound_turn(chat_id, metadata)
            if turn is None or turn.settled:
                return None
            turn.last_activity_at = ts
            return turn

        if op not in ("send", "edit", "send_media"):
            return None
        turn = self._find_outbound_turn(chat_id, metadata)
        if turn is None:
            return None
        msg_id = str(result.get("message_id") or metadata.get("message_id") or f"op:{op}:{len(turn.sent_message_lengths)}")
        turn.sent_message_lengths[msg_id] = len(content or "")
        turn.last_activity_at = ts
        return turn

    def _remember_delivery(self, delivery_id: Optional[str]) -> bool:
        if not delivery_id:
            return False
        key = str(delivery_id)
        if key in self._seen_deliveries:
            return True
        self._seen_deliveries[key] = None
        while len(self._seen_deliveries) > self._max_seen_deliveries:
            self._seen_deliveries.popitem(last=False)
        return False

    def _bind_session(self, turn: TrackedTurn, session_id: str, hermes_turn_id: str) -> None:
        if session_id:
            turn.session_id = session_id
            self._by_session_id[session_id] = turn.local_turn_id
        if hermes_turn_id:
            turn.hermes_turn_id = hermes_turn_id
            if turn.session_id:
                self._by_hermes_turn[(turn.session_id, hermes_turn_id)] = turn.local_turn_id

    def _match_pre_llm_turn(
        self,
        *,
        profile: str,
        sender_id: str,
        user_message: str,
        session_id: str,
    ) -> Optional[TrackedTurn]:
        candidates = [
            t
            for t in reversed(self._turns.values())
            if not t.settled and not t.post_llm_received and t.profile == profile
        ]
        if not candidates:
            if session_id:
                existing_id = self._by_session_id.get(session_id)
                existing = self._turns.get(existing_id) if existing_id else None
                if (
                    existing
                    and not existing.settled
                    and not existing.post_llm_received
                    and existing.profile == profile
                ):
                    return existing
            return None

        if sender_id:
            by_sender = [t for t in candidates if t.user_id == sender_id]
            unbound_sender = [t for t in by_sender if not t.hermes_turn_id]
            pool = unbound_sender or by_sender
            if user_message:
                for t in pool:
                    if t.prompt_text and t.prompt_text == user_message:
                        return t
                for t in pool:
                    if t.prompt_text and t.prompt_text in user_message:
                        return t
            if pool:
                return pool[0]

        if user_message:
            unbound = [t for t in candidates if not t.hermes_turn_id]
            pool = unbound or candidates
            for t in pool:
                if t.prompt_text and t.prompt_text == user_message:
                    return t
            for t in pool:
                if t.prompt_text and t.prompt_text in user_message:
                    return t

        if session_id:
            existing_id = self._by_session_id.get(session_id)
            existing = self._turns.get(existing_id) if existing_id else None
            if (
                existing
                and not existing.settled
                and not existing.post_llm_received
                and existing.profile == profile
            ):
                return existing
        return None

    def _lookup_turn_by_ids(self, session_id: str, hermes_turn_id: str) -> Optional[TrackedTurn]:
        if session_id and hermes_turn_id:
            tid = self._by_hermes_turn.get((session_id, hermes_turn_id))
            if tid and (turn := self._turns.get(tid)) is not None:
                return turn
        if session_id:
            tid = self._by_session_id.get(session_id)
            if tid and (turn := self._turns.get(tid)) is not None:
                if hermes_turn_id and turn.hermes_turn_id and hermes_turn_id != turn.hermes_turn_id:
                    return None
                return turn
        return None

    def ingest_webhook(
        self,
        payload: Mapping[str, Any],
        *,
        now: Optional[float] = None,
    ) -> tuple[str, Optional[TrackedTurn]]:
        """Correlate a Hermes outbound webhook event and accumulate exact usage."""
        if not isinstance(payload, Mapping):
            return "ignored", None
        delivery_id = str(payload.get("delivery_id") or "").strip()
        if self._remember_delivery(delivery_id):
            return "duplicate_delivery", None

        event = str(payload.get("hook_event_name") or "").strip()
        extra = payload.get("extra") if isinstance(payload.get("extra"), Mapping) else {}
        ts = time.monotonic() if now is None else float(now)

        platform = str(extra.get("platform") or "").strip().lower()
        if not platform and isinstance(extra.get("source"), Mapping):
            platform = str(extra["source"].get("platform") or "").strip().lower()
        if platform not in _ALLOWED_WEBHOOK_PLATFORMS:
            return "ignored", None

        origin = str(extra.get("origin") or payload.get("origin") or "").strip().lower()
        if origin == "background_review":
            return "ignored", None

        if event == "post_gateway_admission":
            msg_id = str(extra.get("message_id") or "").strip()
            turn = self._turns.get(self._by_message_id.get(msg_id, "")) if msg_id else None
            if turn is None and isinstance(extra.get("source"), Mapping):
                src = extra["source"]
                profile = normalize_profile_name(payload.get("profile")) or "default"
                uid = str(src.get("user_id") or "").strip()
                cid = str(src.get("chat_id") or "").strip()
                for cand in reversed(self._turns.values()):
                    if (
                        not cand.settled
                        and not cand.post_llm_received
                        and cand.profile == profile
                        and cand.user_id == uid
                        and cand.channel_id == cid
                    ):
                        turn = cand
                        break
            if turn is None or turn.settled or turn.post_llm_received:
                return "unmatched", None
            skey = str(extra.get("session_key") or "").strip()
            if skey:
                turn.session_key = skey
            turn.webhook_correlated = True
            turn.last_activity_at = ts
            return "correlated", turn

        if event == "pre_llm_call":
            profile = normalize_profile_name(payload.get("profile")) or "default"
            sender_id = str(extra.get("sender_id") or "").strip()
            user_msg = str(extra.get("user_message") or "").strip()
            session_id = str(payload.get("session_id") or "").strip()
            hermes_turn_id = str(extra.get("turn_id") or "").strip()
            turn = self._match_pre_llm_turn(
                profile=profile,
                sender_id=sender_id,
                user_message=user_msg,
                session_id=session_id,
            )
            if turn is None or turn.settled or turn.post_llm_received:
                return "unmatched", None
            self._bind_session(turn, session_id, hermes_turn_id)
            turn.webhook_correlated = True
            turn.last_activity_at = ts
            return "correlated", turn

        if event == "post_api_request":
            session_id = str(payload.get("session_id") or "").strip()
            hermes_turn_id = str(extra.get("turn_id") or "").strip()
            turn = self._lookup_turn_by_ids(session_id, hermes_turn_id)
            if turn is None or turn.settled or turn.post_llm_received:
                return "unmatched", None
            turn.webhook_correlated = True
            req_id = str(extra.get("api_request_id") or "").strip()
            if req_id:
                if req_id in turn.api_request_ids:
                    return "duplicate_request", turn
                turn.api_request_ids.add(req_id)
            usage = extract_webhook_usage(payload)
            if usage is None:
                return "no_usage", turn
            turn.input_tokens += usage.input_tokens
            turn.output_tokens += usage.output_tokens
            turn.cache_read_tokens += usage.cache_read_tokens
            turn.cache_write_tokens += usage.cache_write_tokens
            turn.reasoning_tokens += usage.reasoning_tokens
            turn.api_calls += usage.api_calls
            if usage.model:
                turn.model = usage.model
            if usage.provider:
                turn.provider = usage.provider
            turn.received_exact_usage = True
            turn.last_activity_at = ts
            return "usage_recorded", turn

        if event == "post_llm_call":
            session_id = str(payload.get("session_id") or "").strip()
            hermes_turn_id = str(extra.get("turn_id") or "").strip()
            turn = self._lookup_turn_by_ids(session_id, hermes_turn_id)
            if turn is None or turn.settled or turn.post_llm_received:
                return "unmatched", None
            model = str(extra.get("model") or "").strip()
            if model and not turn.model:
                turn.model = model
            turn.post_llm_received = True
            turn.last_activity_at = ts
            return "settle_now", turn

        return "ignored", None

    def prune_expired(
        self,
        max_age_seconds: float = 300.0,
        *,
        now: Optional[float] = None,
    ) -> list[TrackedTurn]:
        """Remove turns older than ``max_age_seconds`` and return any removed entries."""
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - max(1.0, float(max_age_seconds))
        expired_ids = [
            tid for tid, turn in self._turns.items() if turn.last_activity_at < cutoff
        ]
        removed: list[TrackedTurn] = []
        for tid in expired_ids:
            turn = self._drop_turn(tid)
            if turn is not None:
                removed.append(turn)
        return removed
