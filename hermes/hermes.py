import asyncio
import logging
import uuid
from typing import Optional

import discord
from redbot.core import Config, commands
from redbot.core.bot import Red

from .abc import CompositeMetaClass
from .api import HermesClient, build_payload, extract_text
from .commands import HermesCommands
from .listener import HermesListener

log = logging.getLogger("red.nedyar.hermes")

DEFAULT_GLOBAL = {
    "url": None,
    "key": None,
}

DEFAULT_GUILD = {
    "channel": None,
    "enabled": False,
    "mode": "all",
    "conversation": None,
}

DEFAULT_USER = {
    "enabled": False,
    "conversation": None,
}


class Hermes(
    HermesCommands,
    HermesListener,
    commands.Cog,
    metaclass=CompositeMetaClass,
):
    """Link a Hermes agent API server to a Discord text channel."""

    def __init__(self, bot: Red):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=8941276531, force_registration=True)
        self.config.register_global(**DEFAULT_GLOBAL)
        self.config.register_guild(**DEFAULT_GUILD)
        self.config.register_user(**DEFAULT_USER)
        self._client: Optional[HermesClient] = None
        self._locks: dict = {}

    @property
    def api(self) -> Optional[HermesClient]:
        """Return the active Hermes API client, or None when not created yet"""
        return self._client

    async def cog_unload(self):
        if self._client:
            await self._client.close()

    async def _get_client(self) -> HermesClient:
        """Return the cached client, creating it from current settings if needed"""
        if self._client is None:
            self._client = HermesClient(
                url=await self.config.url(),
                key=await self.config.key(),
            )
        return self._client

    async def _reset_client(self):
        """Drop the cached client so the next request rebuilds it from settings"""
        if self._client:
            await self._client.close()
            self._client = None

    async def get_reply(self, guild_id: int, text: str) -> str:
        """Send text to the Hermes agent and return the reply text"""
        client = await self._get_client()
        conversation = await self.config.guild_from_id(guild_id).conversation()
        if not conversation:
            conversation = await self.reset_conversation(guild_id)
        data = await client.responses(build_payload(text, conversation))
        return extract_text(data)

    async def reset_conversation(self, guild) -> str:
        """Start a new conversation for the guild and return its name"""
        guild_id = guild.id if hasattr(guild, "id") else guild
        conversation = f"discord-{guild_id}-{uuid.uuid4().hex[:12]}"
        await self.config.guild_from_id(guild_id).conversation.set(conversation)
        return conversation

    async def get_dm_reply(self, user_id: int, text: str) -> str:
        """Send text to the Hermes agent on behalf of a user and return the reply text"""
        client = await self._get_client()
        conversation = await self.config.user_from_id(user_id).conversation()
        if not conversation:
            conversation = await self.reset_dm_conversation(user_id)
        data = await client.responses(build_payload(text, conversation))
        return extract_text(data)

    async def reset_dm_conversation(self, user) -> str:
        """Start a new personal conversation for the user and return its name"""
        user_id = user.id if hasattr(user, "id") else user
        conversation = f"discord-dm-{user_id}-{uuid.uuid4().hex[:12]}"
        await self.config.user_from_id(user_id).conversation.set(conversation)
        return conversation
