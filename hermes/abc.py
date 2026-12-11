"""Typing contract for the composite Hermes Redbot cog."""

from __future__ import annotations

from abc import ABC, ABCMeta, abstractmethod
from typing import Optional

from discord.ext.commands.cog import CogMeta
from redbot.core.bot import Red

from .discord_bridge import DiscordBridge
from .economy import EconomyPolicy
from .economy_bridge import EconomyBridge
from .mcp_bridge import RedbotMCPBridge
from .mcp_policy import MCPPolicy
from .mcp_protocol import MCPServerHandler
from .media_store import MediaStore
from .policy import DMPolicy, GuildPolicy, ProfileRoutingPolicy
from .relay_server import RelayServer


class CompositeMetaClass(CogMeta, ABCMeta):
    """Combined metaclass for Redbot cogs using ABC mixins."""


class MixinMeta(ABC):
    """Type-hinting contract shared across Hermes cog mixins."""

    def __init__(self, *_args) -> None:
        self.bot: Red
        self.config: object
        self.media_store: MediaStore
        self.economy_bridge: EconomyBridge
        self.bridge: DiscordBridge
        self.mcp_bridge: RedbotMCPBridge
        self.mcp_handler: MCPServerHandler
        self.relay_server: RelayServer

    @abstractmethod
    async def start_relay(self) -> None:
        """Start the embedded Relay server with current config."""
        raise NotImplementedError

    @abstractmethod
    async def stop_relay(self) -> None:
        """Stop the embedded Relay server."""
        raise NotImplementedError

    @abstractmethod
    async def restart_relay(self) -> None:
        """Restart the embedded Relay server to apply new bind settings."""
        raise NotImplementedError

    @abstractmethod
    def get_guild_policy(self, guild_id: int) -> GuildPolicy:
        """Return cached GuildPolicy for ``guild_id``."""
        raise NotImplementedError

    @abstractmethod
    async def refresh_guild_policy(self, guild_id: int) -> GuildPolicy:
        """Reload GuildPolicy for ``guild_id`` from Red Config."""
        raise NotImplementedError

    @abstractmethod
    async def get_dm_policy(self) -> DMPolicy:
        """Load global DMPolicy from Red Config."""
        raise NotImplementedError

    @abstractmethod
    async def is_interaction_authorized(self, interaction) -> tuple[bool, str]:
        """Validate guild/DM user and channel permissions for an interaction."""
        raise NotImplementedError

    @abstractmethod
    def get_mcp_policy(self) -> MCPPolicy:
        """Return cached global MCPPolicy."""
        raise NotImplementedError

    @abstractmethod
    async def refresh_mcp_policy(self) -> MCPPolicy:
        """Reload global MCPPolicy from Red Config and sync RelayServer."""
        raise NotImplementedError

    @abstractmethod
    def get_guild_mcp_policy(self, guild_id: int) -> MCPPolicy:
        """Return cached per-guild MCPPolicy."""
        raise NotImplementedError

    @abstractmethod
    async def refresh_guild_mcp_policy(self, guild_id: int) -> MCPPolicy:
        """Reload per-guild MCPPolicy from Red Config."""
        raise NotImplementedError

    @abstractmethod
    def get_profile_policy(self) -> ProfileRoutingPolicy:
        """Return cached global ProfileRoutingPolicy."""
        raise NotImplementedError

    @abstractmethod
    async def refresh_profile_policy(self) -> ProfileRoutingPolicy:
        """Reload global ProfileRoutingPolicy from Red Config."""
        raise NotImplementedError

    @abstractmethod
    async def resolve_profile_for_scope(
        self,
        *,
        user,
        guild_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        parent_channel_id: Optional[int] = None,
        is_owner: Optional[bool] = None,
    ) -> Optional[str]:
        """Resolve the configured Hermes profile name for a DM, guild, or channel."""
        raise NotImplementedError

    @abstractmethod
    def get_guild_economy_policy(self, guild_id: int) -> EconomyPolicy:
        """Return cached per-guild EconomyPolicy."""
        raise NotImplementedError

    @abstractmethod
    async def refresh_guild_economy_policy(self, guild_id: int) -> EconomyPolicy:
        """Reload per-guild EconomyPolicy from Red Config."""
        raise NotImplementedError

    @abstractmethod
    def get_dm_economy_policy(self) -> EconomyPolicy:
        """Return cached global DM EconomyPolicy."""
        raise NotImplementedError

    @abstractmethod
    async def refresh_dm_economy_policy(self) -> EconomyPolicy:
        """Reload global DM EconomyPolicy from Red Config."""
        raise NotImplementedError
