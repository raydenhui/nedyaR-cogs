from abc import ABC, ABCMeta, abstractmethod

from discord.ext.commands.cog import CogMeta
from redbot.core.bot import Red


class CompositeMetaClass(CogMeta, ABCMeta):
    """Type detection"""


class MixinMeta(ABC):
    """Type hinting for the composite cog"""

    def __init__(self, *_args):
        self.bot: Red
        self.config
        self.api

    @property
    def config(self):
        raise NotImplementedError

    @property
    def api(self):
        raise NotImplementedError

    @abstractmethod
    async def get_reply(self, guild_id: int, text: str) -> str:
        """Send text to the Hermes agent and return the reply text"""
        raise NotImplementedError

    @abstractmethod
    async def get_dm_reply(self, user_id: int, text: str) -> str:
        """Send text to the Hermes agent on behalf of a user and return the reply text"""
        raise NotImplementedError

    @abstractmethod
    async def reset_conversation(self, guild_id: int) -> str:
        """Start a new conversation for the guild and return its name"""
        raise NotImplementedError

    @abstractmethod
    async def reset_dm_conversation(self, user_id: int) -> str:
        """Start a new personal conversation for the user and return its name"""
        raise NotImplementedError
