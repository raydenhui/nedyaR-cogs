from __future__ import annotations

from abc import ABC, ABCMeta, abstractmethod
from typing import Optional

import discord
from discord.ext.commands.cog import CogMeta
from redbot.core.bot import Red

from .models import DiscordProfileBinding
from .server_api import CompanyLedgerServerClient


class CompositeMetaClass(CogMeta, ABCMeta):
    """Type detection metaclass combining CogMeta and ABCMeta."""


class MixinMeta(ABC):
    """Type hinting contract for fcfinance command mixins."""

    def __init__(self, *_args):
        self.bot: Red
        self.config: object

    @abstractmethod
    async def get_guild_server_client(
        self, guild: Optional[discord.Guild]
    ) -> tuple[Optional[CompanyLedgerServerClient], Optional[str]]:
        raise NotImplementedError

    @abstractmethod
    async def reset_guild_server_client(self, guild_id: int) -> None:
        raise NotImplementedError

    @abstractmethod
    async def seed_poller_baseline(self, guild: discord.Guild) -> Optional[int]:
        raise NotImplementedError

    @abstractmethod
    async def can_log_finance(self, ctx) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def can_log_member(self, guild: Optional[discord.Guild], user) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def get_bound_profile(
        self,
        guild: Optional[discord.Guild],
        user,
        *,
        force_refresh: bool = False,
    ) -> Optional[DiscordProfileBinding]:
        raise NotImplementedError

    @abstractmethod
    def invalidate_bound_profile(self, guild_id: int, user_id: int) -> None:
        raise NotImplementedError

    @abstractmethod
    async def resolve_actor_name(
        self, guild: Optional[discord.Guild], user
    ) -> str:
        raise NotImplementedError

    @abstractmethod
    async def get_guild_categories(
        self, guild: Optional[discord.Guild]
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        raise NotImplementedError
