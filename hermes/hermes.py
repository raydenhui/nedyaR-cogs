"""Core Hermes cog connecting Red-DiscordBot to Hermes Gateway via Relay."""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Iterable, Optional

import discord
from redbot.core import Config, commands
from redbot.core.bot import Red

from .abc import CompositeMetaClass
from .commands import HermesCommands
from .discord_bridge import DiscordBridge
from .economy import EconomyPolicy
from .economy_bridge import EconomyBridge
from .listener import HermesListener
from .mcp_bridge import RedbotMCPBridge
from .mcp_policy import MCPPolicy
from .mcp_protocol import MCPServerHandler
from .media_store import MediaStore
from .policy import (
    DMPolicy,
    GuildPolicy,
    ProfileRoutingPolicy,
    is_user_authorized_dm,
    is_user_authorized_guild,
    resolve_target_profile,
)
from .relay_server import RelayServer

log = logging.getLogger("red.nedyar.hermes")

DEFAULT_GLOBAL: dict[str, object] = {
    "relay_host": "127.0.0.1",
    "relay_port": 42356,
    "relay_gateway_id": "gw-redbot",
    "relay_secret": None,
    "relay_autostart": True,
    "dm_policy": "allowlist",
    "dm_allowed_users": [],
    "dm_allowed_roles": [],
    "dm_ignore_command_prefix": True,
    "mcp_enabled": True,
    "mcp_command_mode": "allowlist",
    "mcp_allowed_cogs": [],
    "mcp_denied_cogs": [],
    "mcp_allowed_commands": [],
    "mcp_denied_commands": [],
    "mcp_allow_discord_writes": False,
    "mcp_default_deliver_to_channel": False,
    "mcp_allowed_actors": [],
    "mcp_command_timeout": 15.0,
    "profile_dm_owner": None,
    "profile_dm_default": None,
    "profile_dm_users": {},
    "profile_guild_default": None,
    "profile_guilds": {},
    "profile_channels": {},
    "dm_economy_enabled": False,
    "dm_economy_base_cost": 0,
    "dm_economy_credits_per_1k_input": 1.0,
    "dm_economy_credits_per_1k_output": 4.0,
    "dm_economy_credits_per_1k_cache_read": 0.1,
    "dm_economy_min_charge": 1,
    "dm_economy_max_charge": 0,
    "dm_economy_min_balance": 1,
    "dm_economy_exempt_owners": True,
    "dm_economy_exempt_users": [],
    "dm_economy_charge_free_commands": False,
    "dm_economy_notify_mode": "reply",
    "dm_economy_rounding": "ceil",
    "dm_economy_usage_mode": "auto",
    "dm_economy_chars_per_token": 4.0,
}

DEFAULT_GUILD: dict[str, object] = {
    "enabled": False,
    "require_mention": True,
    "thread_require_mention": False,
    "ignore_other_mentions": True,
    "allowed_channels": [],
    "free_response_channels": [],
    "ignored_channels": [],
    "auto_thread": True,
    "free_response_auto_thread": False,
    "no_thread_channels": [],
    "history_backfill": True,
    "history_backfill_limit": 20,
    "reactions": True,
    "reply_to_mode": "first",
    "allow_bots": "none",
    "allow_all_users": False,
    "allowed_users": [],
    "allowed_roles": [],
    "allow_mention_everyone": False,
    "allow_mention_roles": False,
    "allow_mention_users": True,
    "allow_mention_replied_user": True,
    "ignore_command_prefix": True,
    "mcp_enabled": False,
    "mcp_command_mode": "allowlist",
    "mcp_allowed_cogs": [],
    "mcp_denied_cogs": [],
    "mcp_allowed_commands": [],
    "mcp_denied_commands": [],
    "mcp_allow_discord_writes": False,
    "mcp_default_deliver_to_channel": False,
    "mcp_allowed_actors": [],
    "mcp_command_timeout": 15.0,
    "economy_enabled": False,
    "economy_base_cost": 0,
    "economy_credits_per_1k_input": 1.0,
    "economy_credits_per_1k_output": 4.0,
    "economy_credits_per_1k_cache_read": 0.1,
    "economy_min_charge": 1,
    "economy_max_charge": 0,
    "economy_min_balance": 1,
    "economy_exempt_owners": True,
    "economy_exempt_users": [],
    "economy_exempt_roles": [],
    "economy_charge_free_commands": False,
    "economy_notify_mode": "reply",
    "economy_rounding": "ceil",
    "economy_usage_mode": "auto",
    "economy_chars_per_token": 4.0,
    "economy_total_turns": 0,
    "economy_total_credits": 0,
    "economy_total_input_tokens": 0,
    "economy_total_output_tokens": 0,
    "economy_total_cache_read_tokens": 0,
    "economy_total_api_calls": 0,
}

DEFAULT_MEMBER: dict[str, object] = {
    "turns": 0,
    "credits_spent": 0,
    "input_tokens": 0,
    "output_tokens": 0,
    "cache_read_tokens": 0,
    "api_calls": 0,
    "last_charged_at": 0,
}

DEFAULT_USER: dict[str, object] = {
    "dm_enabled": False,
    "dm_turns": 0,
    "dm_credits_spent": 0,
    "dm_input_tokens": 0,
    "dm_output_tokens": 0,
    "dm_cache_read_tokens": 0,
    "dm_api_calls": 0,
    "dm_last_charged_at": 0,
}


class Hermes(
    HermesCommands,
    HermesListener,
    commands.Cog,
    metaclass=CompositeMetaClass,
):
    """Native Hermes Agent Discord connector embedded in Red-DiscordBot."""

    def __init__(self, bot: Red) -> None:
        super().__init__()
        self.bot = bot
        self.config = Config.get_conf(self, identifier=8941276531, force_registration=True)
        self.config.register_global(**DEFAULT_GLOBAL)
        self.config.register_guild(**DEFAULT_GUILD)
        self.config.register_member(**DEFAULT_MEMBER)
        self.config.register_user(**DEFAULT_USER)

        self._guild_policies: dict[int, GuildPolicy] = {}
        self._guild_mcp_policies: dict[int, MCPPolicy] = {}
        self._guild_economy_policies: dict[int, EconomyPolicy] = {}
        self._dm_economy_policy = EconomyPolicy()
        self._mcp_policy = MCPPolicy()
        self._profile_policy = ProfileRoutingPolicy()
        self._seen_message_ids: OrderedDict[int, None] = OrderedDict()
        self.media_store = MediaStore()
        self.economy_bridge = EconomyBridge(
            bot=bot,
            config=self.config,
            get_guild_economy_policy=self.get_guild_economy_policy,
            get_dm_economy_policy=self.get_dm_economy_policy,
            get_webhook_event_count=lambda: self.relay_server.usage_webhook_count,
        )
        self.bridge = DiscordBridge(
            bot=bot,
            media_store=self.media_store,
            get_guild_policy=self.get_guild_policy,
            on_outbound_sent=self.economy_bridge.on_outbound_sent,
        )
        self.relay_server = RelayServer(
            media_store=self.media_store,
            on_outbound=self.bridge.execute_outbound,
            on_usage_webhook=self.economy_bridge.handle_usage_webhook,
        )
        self.mcp_bridge = RedbotMCPBridge(
            bot=bot,
            get_mcp_policy=self.get_mcp_policy,
            get_guild_mcp_policy=self.get_guild_mcp_policy,
            get_secrets=lambda: (self.relay_server.secret, self.relay_server.mcp_secret),
        )
        self.mcp_handler = MCPServerHandler(self.mcp_bridge.execute_tool)
        self.relay_server.set_mcp_handler(self.mcp_handler.handle_payload)

    async def cog_load(self) -> None:
        all_guilds = await self.config.all_guilds()
        for gid, data in all_guilds.items():
            self._guild_policies[int(gid)] = GuildPolicy.from_mapping(data)
            self._guild_mcp_policies[int(gid)] = MCPPolicy.for_guild_mapping(data)
            self._guild_economy_policies[int(gid)] = EconomyPolicy.from_mapping(data)
        await self.refresh_mcp_policy()
        await self.refresh_profile_policy()
        await self.refresh_dm_economy_policy()

        bot_id = str(self.bot.user.id) if getattr(self.bot, "user", None) else ""
        if bot_id:
            self.relay_server.update_credentials(bot_id=bot_id)

        autostart = await self.config.relay_autostart()
        secret = await self.config.relay_secret()
        if autostart and secret:
            try:
                await self.start_relay()
            except Exception:
                log.exception("Failed auto-starting Hermes Relay server")
        elif autostart and not secret:
            log.warning(
                "Hermes Relay secret is not configured yet. Run `[p]hermes relay secret generate` to enable Relay."
            )

    async def cog_unload(self) -> None:
        await self.stop_relay()
        await self.economy_bridge.close()
        await self.bridge.close()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if getattr(self.bot, "user", None):
            self.relay_server.update_credentials(bot_id=str(self.bot.user.id))

    async def start_relay(self) -> None:
        """Apply current global config and start the Relay server."""
        host = await self.config.relay_host()
        port = int(await self.config.relay_port())
        gateway_id = await self.config.relay_gateway_id()
        secret = await self.config.relay_secret()
        if not secret:
            raise RuntimeError("Relay secret is not configured. Run `[p]hermes relay secret generate` first.")
        bot_id = str(self.bot.user.id) if getattr(self.bot, "user", None) else ""
        self.relay_server.host = str(host)
        self.relay_server.port = port
        self.relay_server.update_credentials(
            gateway_id=str(gateway_id or ""),
            secret=str(secret),
            bot_id=bot_id,
        )
        await self.refresh_mcp_policy()
        await self.refresh_profile_policy()
        await self.relay_server.start()

    async def stop_relay(self) -> None:
        """Stop the Relay server if running."""
        await self.relay_server.stop()

    async def restart_relay(self) -> None:
        """Restart the Relay server to apply new bind settings or credentials."""
        await self.stop_relay()
        await self.start_relay()

    def get_guild_policy(self, guild_id: int) -> GuildPolicy:
        """Return cached GuildPolicy for ``guild_id``."""
        return self._guild_policies.get(int(guild_id), GuildPolicy())

    async def refresh_guild_policy(self, guild_id: int) -> GuildPolicy:
        """Reload GuildPolicy for ``guild_id`` from Red Config."""
        data = await self.config.guild_from_id(guild_id).all()
        policy = GuildPolicy.from_mapping(data)
        self._guild_policies[int(guild_id)] = policy
        return policy

    async def get_dm_policy(self) -> DMPolicy:
        """Load global DMPolicy from Red Config."""
        data = await self.config.all()
        return DMPolicy.from_mapping(data)

    def get_mcp_policy(self) -> MCPPolicy:
        """Return cached global MCPPolicy."""
        return self._mcp_policy

    async def refresh_mcp_policy(self) -> MCPPolicy:
        """Reload global MCPPolicy from Red Config and sync RelayServer."""
        data = await self.config.all()
        policy = MCPPolicy.from_mapping(data)
        self._mcp_policy = policy
        self.relay_server.update_mcp(enabled=policy.enabled)
        return policy

    def get_guild_mcp_policy(self, guild_id: int) -> MCPPolicy:
        """Return cached fail-closed per-guild ``MCPPolicy``."""
        return self._guild_mcp_policies.get(int(guild_id), MCPPolicy(enabled=False))

    async def refresh_guild_mcp_policy(self, guild_id: int) -> MCPPolicy:
        """Reload per-guild ``MCPPolicy`` from Red Config."""
        data = await self.config.guild_from_id(guild_id).all()
        policy = MCPPolicy.for_guild_mapping(data)
        self._guild_mcp_policies[int(guild_id)] = policy
        return policy

    def get_profile_policy(self) -> ProfileRoutingPolicy:
        """Return cached global ProfileRoutingPolicy."""
        return self._profile_policy

    async def refresh_profile_policy(self) -> ProfileRoutingPolicy:
        """Reload global ProfileRoutingPolicy from Red Config."""
        data = await self.config.all()
        policy = ProfileRoutingPolicy.from_mapping(data)
        self._profile_policy = policy
        return policy

    def get_guild_economy_policy(self, guild_id: int) -> EconomyPolicy:
        """Return cached per-guild ``EconomyPolicy``."""
        return self._guild_economy_policies.get(int(guild_id), EconomyPolicy())

    async def refresh_guild_economy_policy(self, guild_id: int) -> EconomyPolicy:
        """Reload per-guild ``EconomyPolicy`` from Red Config."""
        data = await self.config.guild_from_id(guild_id).all()
        policy = EconomyPolicy.from_mapping(data)
        self._guild_economy_policies[int(guild_id)] = policy
        return policy

    def get_dm_economy_policy(self) -> EconomyPolicy:
        """Return cached global DM ``EconomyPolicy``."""
        return self._dm_economy_policy

    async def refresh_dm_economy_policy(self) -> EconomyPolicy:
        """Reload global DM ``EconomyPolicy`` from Red Config."""
        data = await self.config.all()
        policy = EconomyPolicy.for_dm_mapping(data)
        self._dm_economy_policy = policy
        return policy

    async def red_delete_data_for_user(self, *, requester: str, user_id: int) -> None:
        """Remove stored user/member statistics and explicit ID entries for ``user_id``."""
        await self.config.user_from_id(user_id).clear()
        all_members = await self.config.all_members()
        for gid, members in all_members.items():
            if user_id in members:
                await self.config.member_from_ids(gid, user_id).clear()

        for attr in ("dm_allowed_users", "mcp_allowed_actors", "dm_economy_exempt_users"):
            items = list(await getattr(self.config, attr)() or [])
            if user_id in items:
                await getattr(self.config, attr).set([uid for uid in items if uid != user_id])

        dm_map = dict(await self.config.profile_dm_users() or {})
        if dm_map.pop(str(user_id), None) is not None:
            await self.config.profile_dm_users.set(dm_map)

        all_guilds = await self.config.all_guilds()
        for gid in all_guilds:
            gconf = self.config.guild_from_id(gid)
            for attr in ("allowed_users", "mcp_allowed_actors", "economy_exempt_users"):
                items = list(await getattr(gconf, attr)() or [])
                if user_id in items:
                    await getattr(gconf, attr).set([uid for uid in items if uid != user_id])

    async def resolve_profile_for_scope(
        self,
        *,
        user: discord.abc.User,
        guild_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        parent_channel_id: Optional[int] = None,
        is_owner: Optional[bool] = None,
    ) -> Optional[str]:
        """Resolve the configured Hermes profile name for a DM, guild, or channel."""
        policy = self.get_profile_policy()
        owner_flag = is_owner if is_owner is not None else await self.bot.is_owner(user)
        return resolve_target_profile(
            policy,
            user_id=user.id,
            is_owner=bool(owner_flag),
            guild_id=guild_id,
            channel_id=channel_id,
            parent_channel_id=parent_channel_id,
        )

    def get_mutual_role_ids(self, user: discord.abc.User) -> Iterable[int]:
        """Collect role IDs held by ``user`` across mutual guilds for DM allowlist checks."""
        roles: set[int] = set()
        for guild in getattr(user, "mutual_guilds", ()) or ():
            member = guild.get_member(user.id)
            if member is not None:
                roles.update(r.id for r in getattr(member, "roles", ()) or ())
        return roles

    async def is_interaction_authorized(self, interaction: discord.Interaction) -> tuple[bool, str]:
        """Check whether ``interaction.user`` may invoke Hermes in this channel/DM."""
        user = interaction.user
        is_owner = await self.bot.is_owner(user)

        if interaction.guild is None:
            dm_policy = await self.get_dm_policy()
            opted_in = bool(await self.config.user(user).dm_enabled())
            mutual_roles = self.get_mutual_role_ids(user) if dm_policy.allowed_roles else ()
            if is_user_authorized_dm(
                user.id,
                mutual_roles,
                is_owner=is_owner,
                user_opted_in=opted_in,
                policy=dm_policy,
            ):
                return True, ""
            return False, "You are not authorized to use Hermes in DMs."

        policy = await self.refresh_guild_policy(interaction.guild.id)
        if not policy.enabled:
            return False, "Hermes is disabled in this server."

        channel = interaction.channel
        channel_id = channel.id
        parent_id = getattr(channel, "parent_id", None)

        if channel_id in policy.ignored_channels or (
            parent_id is not None and parent_id in policy.ignored_channels
        ):
            return False, "Hermes is ignored in this channel."

        if policy.allowed_channels and (
            channel_id not in policy.allowed_channels
            and (parent_id is None or parent_id not in policy.allowed_channels)
        ):
            return False, "This channel is not enabled for Hermes."

        role_ids = [r.id for r in getattr(user, "roles", ()) or ()]
        if not is_user_authorized_guild(user.id, role_ids, is_owner=is_owner, policy=policy):
            return False, "You are not authorized to use Hermes in this server."
        return True, ""
