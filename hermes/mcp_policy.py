"""Pure fail-closed access policy and secret-scrubbing helpers for Redbot MCP."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional

VALID_COMMAND_MODES: tuple[str, ...] = ("disabled", "allowlist", "all_safe")

HARD_BLOCKED_COMMANDS: frozenset[str] = frozenset(
    {
        "eval",
        "debug",
        "py",
        "repl",
        "mock",
        "mockmsg",
        "su",
        "sudo",
        "shutdown",
        "restart",
        "set token",
        "set api",
        "set owner",
        "set addowner",
        "set removeowner",
        "hermes relay secret",
        "hermes relay env",
        "hermes mcp",
        "hermes profile",
        "hermes economy",
    }
)


def normalize_command_name(text: str) -> str:
    """Normalize a Discord/Redbot command or cog name for policy comparisons."""
    return " ".join(str(text or "").split()).lower()


def _normalize_tuple(values: Any) -> tuple[str, ...]:
    if not values:
        return ()
    seen: set[str] = set()
    out: list[str] = []
    for item in values:
        norm = normalize_command_name(str(item))
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return tuple(out)


def _normalize_int_tuple(values: Any) -> tuple[int, ...]:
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


def _clamp_timeout(value: Any, *, default: float = 15.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return max(1.0, min(60.0, parsed))


def _pick(data: Mapping[str, Any], key: str, default: Any) -> Any:
    if key in data:
        return data[key]
    prefixed = f"mcp_{key}"
    if prefixed in data:
        return data[prefixed]
    return default


@dataclass(frozen=True)
class MCPPolicy:
    """Global fail-closed policy governing Redbot MCP inspection and cog control."""

    enabled: bool = True
    command_mode: str = "allowlist"
    allowed_cogs: tuple[str, ...] = ()
    denied_cogs: tuple[str, ...] = ()
    allowed_commands: tuple[str, ...] = ()
    denied_commands: tuple[str, ...] = ()
    allow_discord_writes: bool = False
    default_deliver_to_channel: bool = False
    allowed_actors: tuple[int, ...] = ()
    command_timeout: float = 15.0

    @classmethod
    def _from_mapping_with_default_enabled(
        cls,
        data: Mapping[str, Any],
        *,
        default_enabled: bool,
    ) -> MCPPolicy:
        raw_mode = str(_pick(data, "command_mode", "allowlist") or "allowlist").strip().lower()
        mode = raw_mode if raw_mode in VALID_COMMAND_MODES else "allowlist"
        return cls(
            enabled=bool(_pick(data, "enabled", default_enabled)),
            command_mode=mode,
            allowed_cogs=_normalize_tuple(_pick(data, "allowed_cogs", ())),
            denied_cogs=_normalize_tuple(_pick(data, "denied_cogs", ())),
            allowed_commands=_normalize_tuple(_pick(data, "allowed_commands", ())),
            denied_commands=_normalize_tuple(_pick(data, "denied_commands", ())),
            allow_discord_writes=bool(_pick(data, "allow_discord_writes", False)),
            default_deliver_to_channel=bool(_pick(data, "default_deliver_to_channel", False)),
            allowed_actors=_normalize_int_tuple(_pick(data, "allowed_actors", ())),
            command_timeout=_clamp_timeout(_pick(data, "command_timeout", 15.0)),
        )

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> MCPPolicy:
        """Build a normalized global ``MCPPolicy`` (endpoint defaults enabled)."""
        return cls._from_mapping_with_default_enabled(data, default_enabled=True)

    @classmethod
    def for_guild_mapping(cls, data: Mapping[str, Any]) -> MCPPolicy:
        """Build a normalized per-guild ``MCPPolicy`` (fail-closed disabled by default)."""
        return cls._from_mapping_with_default_enabled(data, default_enabled=False)


def resolve_effective_mcp_policy(
    global_policy: MCPPolicy,
    guild_policy: Optional[MCPPolicy] = None,
) -> MCPPolicy:
    """Resolve effective MCP policy for global/DM calls or a specific guild."""
    if not global_policy.enabled:
        return MCPPolicy(enabled=False, command_mode="disabled")
    if guild_policy is None:
        return global_policy
    return guild_policy


@dataclass(frozen=True)
class CommandPolicyDecision:
    """Decision from evaluating whether a Redbot command may run via MCP."""

    allowed: bool
    reason: str


def _matches_command_pattern(normalized_cmd: str, patterns: Iterable[str]) -> bool:
    for raw_pattern in patterns:
        pattern = normalize_command_name(raw_pattern)
        if not pattern:
            continue
        if normalized_cmd == pattern or normalized_cmd.startswith(pattern + " "):
            return True
    return False


def evaluate_mcp_command(
    qualified_name: str,
    cog_name: Optional[str],
    policy: MCPPolicy,
) -> CommandPolicyDecision:
    """Evaluate fail-closed whether ``qualified_name`` in ``cog_name`` may run under ``policy``."""
    if not policy.enabled:
        return CommandPolicyDecision(False, "mcp_disabled")
    if policy.command_mode == "disabled":
        return CommandPolicyDecision(False, "command_execution_disabled")

    qname = normalize_command_name(qualified_name)
    if not qname:
        return CommandPolicyDecision(False, "invalid_command")

    if _matches_command_pattern(qname, HARD_BLOCKED_COMMANDS):
        return CommandPolicyDecision(False, "hard_blocked_command")

    cname = normalize_command_name(cog_name or "")
    if cname and cname in policy.denied_cogs:
        return CommandPolicyDecision(False, "denied_by_policy")
    if _matches_command_pattern(qname, policy.denied_commands):
        return CommandPolicyDecision(False, "denied_by_policy")

    if policy.command_mode == "all_safe":
        return CommandPolicyDecision(True, "all_safe")

    # Fail-closed "allowlist" mode (also fallback for any invalid mode string).
    if cname and cname in policy.allowed_cogs:
        return CommandPolicyDecision(True, "allowed_cog")
    if _matches_command_pattern(qname, policy.allowed_commands):
        return CommandPolicyDecision(True, "allowed_command")
    return CommandPolicyDecision(False, "not_in_allowlist")


def is_mcp_actor_allowed(
    actor_user_id: int,
    *,
    is_owner: bool,
    policy: MCPPolicy,
) -> bool:
    """Return True if ``actor_user_id`` may act as the Redbot command invoker."""
    if is_owner:
        return True
    try:
        uid = int(actor_user_id)
    except (TypeError, ValueError):
        return False
    return uid in policy.allowed_actors


def _collect_redaction_values(secrets: Iterable[Optional[str]]) -> list[str]:
    unique = {str(item) for item in secrets if item and len(str(item)) >= 8}
    # Redact longest matches first so substring overlaps do not leave partial fragments.
    return sorted(unique, key=len, reverse=True)


def scrub_secrets(text: str, secrets: Iterable[Optional[str]]) -> str:
    """Replace any configured secret value (length >= 8) inside ``text`` with ``[REDACTED]``."""
    if not text:
        return text
    cleaned = text
    for secret in _collect_redaction_values(secrets):
        if secret in cleaned:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def scrub_obj(obj: Any, secrets: Iterable[Optional[str]]) -> Any:
    """Recursively scrub secrets from strings within nested dicts, lists, and tuples."""
    values = _collect_redaction_values(secrets)
    if not values:
        return obj

    def _walk(item: Any) -> Any:
        if isinstance(item, str):
            out = item
            for secret in values:
                if secret in out:
                    out = out.replace(secret, "[REDACTED]")
            return out
        if isinstance(item, dict):
            return {k: _walk(v) for k, v in item.items()}
        if isinstance(item, list):
            return [_walk(v) for v in item]
        if isinstance(item, tuple):
            return [_walk(v) for v in item]
        return item

    return _walk(obj)
