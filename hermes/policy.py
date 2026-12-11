"""Pure Discord admission, mention, threading, backfill, and DM access policies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional

from .protocol import parse_typed_command


@dataclass(frozen=True)
class GuildPolicy:
    """Per-guild native Discord routing and safety settings."""

    enabled: bool = False
    require_mention: bool = True
    thread_require_mention: bool = False
    ignore_other_mentions: bool = True
    allowed_channels: tuple[int, ...] = ()
    free_response_channels: tuple[int, ...] = ()
    ignored_channels: tuple[int, ...] = ()
    auto_thread: bool = True
    free_response_auto_thread: bool = False
    no_thread_channels: tuple[int, ...] = ()
    history_backfill: bool = True
    history_backfill_limit: int = 20
    reactions: bool = True
    reply_to_mode: str = "first"
    allow_bots: str = "none"
    allow_all_users: bool = False
    allowed_users: tuple[int, ...] = ()
    allowed_roles: tuple[int, ...] = ()
    allow_mention_everyone: bool = False
    allow_mention_roles: bool = False
    allow_mention_users: bool = True
    allow_mention_replied_user: bool = True
    ignore_command_prefix: bool = True

    @classmethod
    def from_mapping(cls, data: dict) -> "GuildPolicy":
        """Build a ``GuildPolicy`` from a Red Config dict."""
        return cls(
            enabled=bool(data.get("enabled", False)),
            require_mention=bool(data.get("require_mention", True)),
            thread_require_mention=bool(data.get("thread_require_mention", False)),
            ignore_other_mentions=bool(data.get("ignore_other_mentions", True)),
            allowed_channels=tuple(int(x) for x in data.get("allowed_channels", []) or ()),
            free_response_channels=tuple(int(x) for x in data.get("free_response_channels", []) or ()),
            ignored_channels=tuple(int(x) for x in data.get("ignored_channels", []) or ()),
            auto_thread=bool(data.get("auto_thread", True)),
            free_response_auto_thread=bool(data.get("free_response_auto_thread", False)),
            no_thread_channels=tuple(int(x) for x in data.get("no_thread_channels", []) or ()),
            history_backfill=bool(data.get("history_backfill", True)),
            history_backfill_limit=max(1, min(50, int(data.get("history_backfill_limit", 20)))),
            reactions=bool(data.get("reactions", True)),
            reply_to_mode=str(data.get("reply_to_mode", "first") or "first").lower(),
            allow_bots=str(data.get("allow_bots", "none") or "none").lower(),
            allow_all_users=bool(data.get("allow_all_users", False)),
            allowed_users=tuple(int(x) for x in data.get("allowed_users", []) or ()),
            allowed_roles=tuple(int(x) for x in data.get("allowed_roles", []) or ()),
            allow_mention_everyone=bool(data.get("allow_mention_everyone", False)),
            allow_mention_roles=bool(data.get("allow_mention_roles", False)),
            allow_mention_users=bool(data.get("allow_mention_users", True)),
            allow_mention_replied_user=bool(data.get("allow_mention_replied_user", True)),
            ignore_command_prefix=bool(data.get("ignore_command_prefix", True)),
        )


@dataclass(frozen=True)
class DMPolicy:
    """Global DM access settings."""

    mode: str = "allowlist"  # allowlist | optin | all | disabled
    allowed_users: tuple[int, ...] = ()
    allowed_roles: tuple[int, ...] = ()
    ignore_command_prefix: bool = True

    @classmethod
    def from_mapping(cls, data: dict) -> "DMPolicy":
        """Build a ``DMPolicy`` from Red global Config values."""
        return cls(
            mode=str(data.get("dm_policy", "allowlist") or "allowlist").lower(),
            allowed_users=tuple(int(x) for x in data.get("dm_allowed_users", []) or ()),
            allowed_roles=tuple(int(x) for x in data.get("dm_allowed_roles", []) or ()),
            ignore_command_prefix=bool(data.get("dm_ignore_command_prefix", True)),
        )


@dataclass(frozen=True)
class GuildDecision:
    """Decision for an incoming guild message."""

    admit: bool
    reason: str
    should_auto_thread: bool = False
    should_backfill: bool = False
    is_free_response: bool = False
    cleaned_text: str = ""
    is_command: bool = False


@dataclass(frozen=True)
class DMDecision:
    """Decision for an incoming DM message."""

    admit: bool
    reason: str
    cleaned_text: str = ""
    is_command: bool = False


def clean_bot_mentions(content: str, bot_id: int) -> str:
    """Strip both ``<@id>`` and ``<@!id>`` mentions of the bot from ``content``."""
    cleaned = content or ""
    for mention in (f"<@{bot_id}>", f"<@!{bot_id}>"):
        cleaned = cleaned.replace(mention, "")
    return cleaned.strip()


def has_inline_bot_mention(content: str, bot_id: int) -> bool:
    """Return True if ``content`` literally contains ``<@bot_id>`` or ``<@!bot_id>``."""
    text = content or ""
    return f"<@{bot_id}>" in text or f"<@!{bot_id}>" in text


def starts_with_command_prefix(
    content: str,
    prefixes: Iterable[str],
    *,
    bot_id: Optional[int] = None,
) -> bool:
    """Return True if ``content`` begins with a non-mention Redbot command prefix."""
    if not content:
        return False
    mention_tokens = {f"<@{bot_id}>", f"<@!{bot_id}>"} if bot_id is not None else set()
    for prefix in prefixes or ():
        if not prefix:
            continue
        if mention_tokens and prefix.strip() in mention_tokens:
            continue
        if content.startswith(prefix):
            return True
    return False


def is_user_authorized_guild(
    user_id: int,
    role_ids: Iterable[int],
    *,
    is_owner: bool,
    policy: GuildPolicy,
) -> bool:
    """Fail-closed guild user authorization check (bot owners are always authorized)."""
    if is_owner or policy.allow_all_users:
        return True
    if user_id in policy.allowed_users:
        return True
    user_roles = set(role_ids)
    return bool(user_roles.intersection(policy.allowed_roles))


def is_user_authorized_dm(
    user_id: int,
    mutual_role_ids: Iterable[int],
    *,
    is_owner: bool,
    user_opted_in: bool,
    policy: DMPolicy,
) -> bool:
    """Fail-closed DM authorization check across allowlist, optin, all, and disabled modes."""
    if is_owner:
        return True
    mode = policy.mode
    if mode == "disabled":
        return False
    if mode == "all":
        return True
    if mode == "optin":
        return bool(user_opted_in)
    # Default: "allowlist" (fail-closed)
    if user_id in policy.allowed_users:
        return True
    return bool(set(mutual_role_ids).intersection(policy.allowed_roles))


def _channel_matches(channel_id: int, parent_channel_id: Optional[int], configured: tuple[int, ...]) -> bool:
    """Match either the channel itself or a thread's parent channel."""
    if channel_id in configured:
        return True
    return parent_channel_id is not None and parent_channel_id in configured


def evaluate_guild_message(
    *,
    author_id: int,
    author_is_bot: bool,
    author_role_ids: Iterable[int],
    is_owner: bool,
    bot_id: int,
    channel_id: int,
    parent_channel_id: Optional[int],
    is_thread: bool,
    bot_participated_in_thread: bool,
    content: str,
    mention_user_ids: Iterable[int],
    mention_role_ids: Iterable[int],
    mention_everyone: bool,
    is_reply_to_bot: bool,
    is_reply_message: bool,
    has_attachments: bool,
    policy: GuildPolicy,
    command_prefixes: Iterable[str] = (),
) -> GuildDecision:
    """Evaluate all native Hermes Discord admission, mention, thread, and backfill rules."""
    if author_id == bot_id:
        return GuildDecision(admit=False, reason="self")
    if not policy.enabled:
        return GuildDecision(admit=False, reason="guild_disabled")

    if _channel_matches(channel_id, parent_channel_id, policy.ignored_channels):
        return GuildDecision(admit=False, reason="ignored_channel")

    if policy.allowed_channels and not _channel_matches(
        channel_id, parent_channel_id, policy.allowed_channels
    ):
        return GuildDecision(admit=False, reason="channel_not_allowed")

    if policy.ignore_command_prefix and starts_with_command_prefix(
        content, command_prefixes, bot_id=bot_id
    ):
        return GuildDecision(admit=False, reason="command_prefix")

    if author_is_bot:
        if policy.allow_bots == "none" or policy.allow_bots not in ("mentions", "all"):
            return GuildDecision(admit=False, reason="bot_ignored")
        # Require literal inline <@bot_id> token in `mentions` mode to prevent reply loops.
        if policy.allow_bots == "mentions" and not has_inline_bot_mention(content, bot_id):
            return GuildDecision(admit=False, reason="bot_missing_inline_mention")

    if not author_is_bot and not is_user_authorized_guild(
        author_id, author_role_ids, is_owner=is_owner, policy=policy
    ):
        return GuildDecision(admit=False, reason="user_unauthorized")

    mentioned_bot = bot_id in set(mention_user_ids) or has_inline_bot_mention(content, bot_id)
    other_user_mentions = [uid for uid in mention_user_ids if uid != bot_id]
    has_other_mentions = bool(other_user_mentions or list(mention_role_ids) or mention_everyone)

    if policy.ignore_other_mentions and has_other_mentions and not mentioned_bot and not is_reply_to_bot:
        return GuildDecision(admit=False, reason="mentions_others")

    is_free_response = _channel_matches(channel_id, parent_channel_id, policy.free_response_channels)
    addressed = mentioned_bot or is_reply_to_bot

    if is_thread:
        if policy.thread_require_mention:
            thread_allowed = addressed
        else:
            thread_allowed = addressed or bot_participated_in_thread or is_free_response
        if not thread_allowed:
            return GuildDecision(admit=False, reason="thread_mention_required")
    else:
        if policy.require_mention and not is_free_response and not addressed:
            return GuildDecision(admit=False, reason="mention_required")

    cleaned_text = clean_bot_mentions(content, bot_id)
    if not cleaned_text and not has_attachments:
        return GuildDecision(admit=False, reason="empty")

    is_command = parse_typed_command(cleaned_text) is not None

    skip_thread = _channel_matches(channel_id, parent_channel_id, policy.no_thread_channels) or (
        is_free_response and not policy.free_response_auto_thread
    )
    should_auto_thread = (
        not is_thread
        and policy.auto_thread
        and not skip_thread
        and not is_reply_message
        and not is_command
        and (addressed or (is_free_response and policy.free_response_auto_thread))
    )

    should_backfill = policy.history_backfill and not is_free_response and not is_command

    return GuildDecision(
        admit=True,
        reason="ok",
        should_auto_thread=should_auto_thread,
        should_backfill=should_backfill,
        is_free_response=is_free_response,
        cleaned_text=cleaned_text,
        is_command=is_command,
    )


def evaluate_dm_message(
    *,
    author_id: int,
    author_is_bot: bool,
    mutual_role_ids: Iterable[int],
    is_owner: bool,
    user_opted_in: bool,
    bot_id: int,
    content: str,
    has_attachments: bool,
    policy: DMPolicy,
    command_prefixes: Iterable[str] = (),
) -> DMDecision:
    """Evaluate all DM admission rules."""
    if author_is_bot or author_id == bot_id:
        return DMDecision(admit=False, reason="bot_ignored")

    if not is_user_authorized_dm(
        author_id,
        mutual_role_ids,
        is_owner=is_owner,
        user_opted_in=user_opted_in,
        policy=policy,
    ):
        return DMDecision(admit=False, reason="dm_unauthorized")

    if policy.ignore_command_prefix and starts_with_command_prefix(
        content, command_prefixes, bot_id=bot_id
    ):
        return DMDecision(admit=False, reason="command_prefix")

    cleaned_text = clean_bot_mentions(content, bot_id)
    if not cleaned_text and not has_attachments:
        return DMDecision(admit=False, reason="empty")

    is_command = parse_typed_command(cleaned_text) is not None
    return DMDecision(
        admit=True,
        reason="ok",
        cleaned_text=cleaned_text,
        is_command=is_command,
    )


PROFILE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def normalize_profile_name(value: Optional[str]) -> Optional[str]:
    """Normalize a Hermes profile name, returning ``None`` when blank."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().lower()
    return text or None


def is_valid_profile_name(name: Optional[str]) -> bool:
    """Return True if ``name`` is a valid Hermes Agent profile identifier."""
    norm = normalize_profile_name(name)
    return bool(norm and PROFILE_NAME_RE.match(norm))


def _valid_profile_or_none(value: Any) -> Optional[str]:
    if value is None or isinstance(value, bool):
        return None
    norm = normalize_profile_name(str(value))
    return norm if norm and PROFILE_NAME_RE.match(norm) else None


def _parse_id_profile_map(raw: Any) -> tuple[tuple[int, str], ...]:
    if not isinstance(raw, Mapping):
        return ()
    cleaned: dict[int, str] = {}
    for raw_id, raw_profile in raw.items():
        if raw_id is None or isinstance(raw_id, bool):
            continue
        try:
            key_id = int(str(raw_id).strip())
        except (TypeError, ValueError):
            continue
        profile = _valid_profile_or_none(raw_profile)
        if profile is None:
            continue
        cleaned[key_id] = profile
    return tuple(sorted(cleaned.items()))


@dataclass(frozen=True)
class ProfileRoutingPolicy:
    """Owner-controlled multi-profile routing rules across DMs, guilds, and channels."""

    dm_owner_profile: Optional[str] = None
    dm_default_profile: Optional[str] = None
    dm_user_profiles: tuple[tuple[int, str], ...] = ()
    guild_default_profile: Optional[str] = None
    guild_profiles: tuple[tuple[int, str], ...] = ()
    channel_profiles: tuple[tuple[int, str], ...] = ()

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "ProfileRoutingPolicy":
        """Build a ``ProfileRoutingPolicy`` from Red global Config values."""
        mapping = data if isinstance(data, Mapping) else {}
        return cls(
            dm_owner_profile=_valid_profile_or_none(mapping.get("profile_dm_owner")),
            dm_default_profile=_valid_profile_or_none(mapping.get("profile_dm_default")),
            dm_user_profiles=_parse_id_profile_map(mapping.get("profile_dm_users")),
            guild_default_profile=_valid_profile_or_none(mapping.get("profile_guild_default")),
            guild_profiles=_parse_id_profile_map(mapping.get("profile_guilds")),
            channel_profiles=_parse_id_profile_map(mapping.get("profile_channels")),
        )

    @property
    def rule_count(self) -> int:
        """Total number of active profile routing rules."""
        return (
            int(self.dm_owner_profile is not None)
            + int(self.dm_default_profile is not None)
            + len(self.dm_user_profiles)
            + int(self.guild_default_profile is not None)
            + len(self.guild_profiles)
            + len(self.channel_profiles)
        )

    def dm_user_map(self) -> dict[int, str]:
        return dict(self.dm_user_profiles)

    def guild_map(self) -> dict[int, str]:
        return dict(self.guild_profiles)

    def channel_map(self) -> dict[int, str]:
        return dict(self.channel_profiles)


def resolve_target_profile(
    policy: ProfileRoutingPolicy,
    *,
    user_id: int,
    is_owner: bool,
    guild_id: Optional[int] = None,
    channel_id: Optional[int] = None,
    parent_channel_id: Optional[int] = None,
) -> Optional[str]:
    """Resolve the target Hermes profile for a Discord DM or guild interaction/message."""
    if guild_id is None:
        dm_users = policy.dm_user_map()
        uid = int(user_id)
        if uid in dm_users:
            return dm_users[uid]
        if is_owner and policy.dm_owner_profile:
            return policy.dm_owner_profile
        return policy.dm_default_profile

    channels = policy.channel_map()
    if channel_id is not None and int(channel_id) in channels:
        return channels[int(channel_id)]
    if parent_channel_id is not None and int(parent_channel_id) in channels:
        return channels[int(parent_channel_id)]
    guilds = policy.guild_map()
    gid = int(guild_id)
    if gid in guilds:
        return guilds[gid]
    return policy.guild_default_profile
