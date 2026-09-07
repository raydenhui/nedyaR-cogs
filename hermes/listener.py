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


class HermesListener:
    """on_message listener for the Hermes cog"""

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return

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
                try:
                    reply = await self.get_reply(message.guild.id, content)
                except HermesNotConfigured:
                    await message.channel.send(
                        "The Hermes API server is not configured yet. The bot owner must run "
                        "`[p]hermes api url` and `[p]hermes api key`."
                    )
                    return
                except HermesAPIError as e:
                    await message.channel.send(f"Hermes API error: {e}")
                    return
                except asyncio.TimeoutError:
                    await message.channel.send("The Hermes agent took too long to respond.")
                    return
                except aiohttp.ClientError as e:
                    await message.channel.send(f"Could not reach the Hermes API server: {e}")
                    return

        if not reply:
            reply = "*(The Hermes agent returned an empty response.)*"
        for page in pagify(reply):
            await message.channel.send(page)
