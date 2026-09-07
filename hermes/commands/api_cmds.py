import asyncio
import contextlib

import aiohttp
import discord
from redbot.core import commands

from ..api import HermesAPIError, HermesNotConfigured


class ApiCommands:
    """Owner-only commands for the Hermes API server connection"""

    @commands.group(name="api")
    @commands.is_owner()
    async def hermes_api(self, ctx: commands.Context):
        """Manage the Hermes API server connection (bot owner only)"""

    @hermes_api.command(name="url")
    async def api_url(self, ctx: commands.Context, url: str):
        """Set the Hermes API server URL

        Example: http://127.0.0.1:8642
        """
        await self.config.url.set(url.rstrip("/"))
        await self._reset_client()
        await ctx.send(f"Hermes API server URL set to `{url.rstrip('/')}`.")

    @hermes_api.command(name="key")
    async def api_key(self, ctx: commands.Context, key: str):
        """Set the Hermes API server bearer key"""
        await self.config.key.set(key)
        await self._reset_client()
        with contextlib.suppress(discord.Forbidden, discord.HTTPException):
            await ctx.message.delete()
        await ctx.send("Hermes API server key set.")

    @hermes_api.command(name="test")
    async def api_test(self, ctx: commands.Context):
        """Test the connection to the Hermes API server"""
        try:
            client = await self._get_client()
            data = await client.health()
        except HermesNotConfigured:
            await ctx.send("The API server URL and key must be set first.")
            return
        except HermesAPIError as e:
            await ctx.send(f"Connection failed: {e}")
            return
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            await ctx.send(f"Could not reach the API server: {e}")
            return
        await ctx.send(f"Connection successful: `{data}`")
