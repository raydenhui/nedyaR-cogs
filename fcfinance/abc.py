from __future__ import annotations

from abc import ABC, ABCMeta, abstractmethod
from typing import Optional

import discord
from discord.ext.commands.cog import CogMeta
from redbot.core.bot import Red

from .server_api import CompanyLedgerServerClient


class CompositeMetaClass(CogMeta, ABCMeta):
    """Type detection metaclass combining CogMeta and ABCMeta."""


class MixinMeta(ABC):
    """Type hinting contract for fcfinance command mixins."""

    def __init__(self, *_args):
        self.bot: Red
        self.config

    @property
    def config(self):
        raise NotImplementedError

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
