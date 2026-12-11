"""Composite command mixin for the Hermes cog."""

from __future__ import annotations

from ..abc import CompositeMetaClass
from .economy_cmds import EconomyCommands
from .guild_cmds import DMCommands, GuildCommands
from .mcp_cmds import MCPCommands
from .profile_cmds import ProfileCommands
from .relay_cmds import RelayCommands
from .slash_cmds import SlashCommands


class HermesCommands(
    RelayCommands,
    MCPCommands,
    ProfileCommands,
    EconomyCommands,
    GuildCommands,
    DMCommands,
    SlashCommands,
    metaclass=CompositeMetaClass,
):
    """Subclass all prefix and slash command mixins."""
