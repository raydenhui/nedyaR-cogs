import asyncio
import logging

import aiohttp
import discord
from redbot.core import commands
from redbot.core.utils.chat_formatting import pagify

from .api import HermesAPIError, HermesNotConfigured

log = logging.getLogger("red.nedyar.hermes")


def clean_bot_mentions(content: str, bot_id) -> str:
    """Strip the bot's own mentions (both plain and nickname forms) from message content"""
    for mention in (f"<@{bot_id}>", f"<@!{bot_id}>"):
        content = content.replace(mention, "")
    return content.strip()


def should_respond(message: discord.Message, bot, channel_id: int, enabled: bool, mode: str) -> bool:
    """Decide whether the bot should respond to a message.

    Rules:
    - never respond to bots or outside guilds
    - only respond in the assigned channel while enabled
    - never respond to command invocations
    - in `mention` mode, only respond to mentions of the bot or replies to the bot
    """
    if message.author.bot or not message.guild:
        return False
    if not channel_id or message.channel.id != channel_id:
        return False
    if not enabled:
        return False
    if mode == "mention":
        mentioned = any(u.id == bot.user.id for u in message.mentions)
        is_reply_to_bot = False
        if message.reference and message.reference.type is discord.MessageType.reply:
            resolved = message.reference.resolved
            if resolved is not None and getattr(resolved.author, "id", None) == bot.user.id:
                is_reply_to_bot = True
        if not (mentioned or is_reply_to_bot):
            return False
    return True


def should_respond_dm(message: discord.Message, enabled: bool) -> bool:
    """Decide whether the bot should respond to a direct message.

    Rules:
    - never respond to bots or to non-DM messages
    - only respond while the user has DMs enabled
    """
    if message.author.bot or message.guild is not None:
        return False
    return enabled


class HermesListener:
    """on_message listener for the Hermes cog"""

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return
        if message.guild is None:
            await self._handle_dm(message)
        else:
            await self._handle_guild_message(message)

    async def _handle_guild_message(self, message: discord.Message):
        guild_conf = self.config.guild(message.guild)
        channel_id = await guild_conf.channel()
        if not channel_id or message.channel.id != channel_id:
            return
        if not await guild_conf.enabled():
            return

        ctx = await self.bot.get_context(message)
        if ctx.valid:
            return

        mode = await guild_conf.mode()
        if not should_respond(message, self.bot, channel_id, True, mode):
            return

        content = clean_bot_mentions(message.content, self.bot.user.id)
        if not content:
            return

        lock = self._locks.setdefault(message.channel.id, asyncio.Lock())
        async with message.channel.typing():
            async with lock:
                reply = await self._get_reply_safely(
                    message.channel, lambda: self.get_reply(message.guild.id, content)
                )
        if reply is None:
            return
        await self._send_reply(message.channel, reply)

    async def _handle_dm(self, message: discord.Message):
        user_conf = self.config.user(message.author)
        if not await user_conf.enabled():
            return

        ctx = await self.bot.get_context(message)
        if ctx.valid:
            return

        if not should_respond_dm(message, True):
            return

        content = clean_bot_mentions(message.content, self.bot.user.id)
        if not content:
            return

        lock = self._locks.setdefault(message.channel.id, asyncio.Lock())
        async with message.channel.typing():
            async with lock:
                reply = await self._get_reply_safely(
                    message.channel, lambda: self.get_dm_reply(message.author.id, content)
                )
        if reply is None:
            return
        await self._send_reply(message.channel, reply)

    async def _get_reply_safely(self, channel, get_reply) -> str:
        """Call get_reply and send error messages to the channel; return None on failure"""
        try:
            return await get_reply()
        except HermesNotConfigured:
            await channel.send(
                "The Hermes API server is not configured yet. The bot owner must run "
                "`[p]hermes api url` and `[p]hermes api key`."
            )
        except HermesAPIError as e:
            await channel.send(f"Hermes API error: {e}")
        except asyncio.TimeoutError:
            await channel.send("The Hermes agent took too long to respond.")
        except aiohttp.ClientError as e:
            await channel.send(f"Could not reach the Hermes API server: {e}")
        return None

    @staticmethod
    async def _send_reply(channel, reply: str):
        if not reply:
            reply = "*(The Hermes agent returned an empty response.)*"
        for page in pagify(reply):
            await channel.send(page)
