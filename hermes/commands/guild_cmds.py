import discord
from redbot.core import commands


class GuildCommands:
    """Per-guild configuration commands for the Hermes agent"""

    @commands.group()
    async def hermes(self, ctx: commands.Context):
        """Configure the Hermes agent connection"""

    @hermes.group(name="api")
    @commands.is_owner()
    async def hermes_api(self, ctx: commands.Context):
        """Manage the Hermes API server connection (bot owner only)"""

    @hermes.command(name="channel")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_channels=True)
    async def hermes_channel(self, ctx: commands.Context, channel: discord.TextChannel = None):
        """Set the text channel the Hermes agent is assigned to

        Leave empty to unassign the channel.
        """
        guild_conf = self.config.guild(ctx.guild)
        if channel is None:
            await guild_conf.channel.set(None)
            await ctx.send("Hermes agent channel unassigned.")
            return
        await guild_conf.channel.set(channel.id)
        await self.reset_conversation(ctx.guild)
        await ctx.send(f"Hermes agent assigned to {channel.mention}.")

    @hermes.command(name="toggle")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_channels=True)
    async def hermes_toggle(self, ctx: commands.Context):
        """Enable or disable the Hermes agent in this server"""
        guild_conf = self.config.guild(ctx.guild)
        enabled = not await guild_conf.enabled()
        await guild_conf.enabled.set(enabled)
        if enabled:
            channel_id = await guild_conf.channel()
            if not channel_id:
                await ctx.send("Hermes agent enabled, but no channel is assigned. Use `[p]hermes channel` first.")
                return
            channel = ctx.guild.get_channel(channel_id)
            await ctx.send(f"Hermes agent enabled in {channel.mention if channel else 'the assigned channel'}.")
        else:
            await ctx.send("Hermes agent disabled.")

    @hermes.command(name="mode")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_channels=True)
    async def hermes_mode(self, ctx: commands.Context, mode: str = None):
        """Set how the agent is triggered in the assigned channel

        Modes:
        - `all`: respond to every message in the channel
        - `mention`: respond only when mentioned or replied to
        """
        if mode is None:
            current = await self.config.guild(ctx.guild).mode()
            await ctx.send(f"Current mode: `{current}`. Use `[p]hermes mode all` or `[p]hermes mode mention`.")
            return
        mode = mode.lower()
        if mode not in ("all", "mention"):
            await ctx.send("Invalid mode. Choose `all` or `mention`.")
            return
        await self.config.guild(ctx.guild).mode.set(mode)
        await ctx.send(f"Trigger mode set to `{mode}`.")

    @hermes.command(name="reset")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_channels=True)
    async def hermes_reset(self, ctx: commands.Context):
        """Reset the conversation with the Hermes agent"""
        await self.reset_conversation(ctx.guild)
        await ctx.send("Conversation reset. The agent will start a fresh conversation.")

    @hermes.command(name="view")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_channels=True)
    async def hermes_view(self, ctx: commands.Context):
        """View the current Hermes agent settings for this server"""
        guild_conf = self.config.guild(ctx.guild)
        channel_id = await guild_conf.channel()
        channel = ctx.guild.get_channel(channel_id) if channel_id else None
        enabled = await guild_conf.enabled()
        mode = await guild_conf.mode()
        url = await self.config.url()
        key_set = await self.config.key() is not None

        embed = discord.Embed(title="Hermes Agent Settings", color=await ctx.embed_colour())
        embed.add_field(name="Channel", value=channel.mention if channel else "Not set", inline=True)
        embed.add_field(name="Enabled", value="Yes" if enabled else "No", inline=True)
        embed.add_field(name="Mode", value=mode, inline=True)
        embed.add_field(name="API URL", value=url if url else "Not set", inline=False)
        embed.add_field(name="API Key", value="Set" if key_set else "Not set", inline=True)
        await ctx.send(embed=embed)


class DMCommands:
    """Per-user DM configuration commands for the Hermes agent"""

    @commands.group(name="hermesdm")
    async def hermesdm(self, ctx: commands.Context):
        """Manage your personal Hermes agent DM conversation"""

    @hermesdm.command(name="toggle")
    async def hermesdm_toggle(self, ctx: commands.Context):
        """Enable or disable the Hermes agent in your DMs"""
        user_conf = self.config.user(ctx.author)
        enabled = not await user_conf.enabled()
        await user_conf.enabled.set(enabled)
        if enabled:
            await ctx.send("Hermes agent enabled in your DMs. Send me a direct message to chat.")
        else:
            await ctx.send("Hermes agent disabled in your DMs.")

    @hermesdm.command(name="reset")
    async def hermesdm_reset(self, ctx: commands.Context):
        """Reset your personal conversation with the Hermes agent"""
        await self.reset_dm_conversation(ctx.author)
        await ctx.send("Conversation reset. The agent will start a fresh conversation.")

    @hermesdm.command(name="view")
    async def hermesdm_view(self, ctx: commands.Context):
        """View your personal Hermes agent DM settings"""
        user_conf = self.config.user(ctx.author)
        enabled = await user_conf.enabled()

        embed = discord.Embed(title="Hermes Agent DM Settings", color=await ctx.embed_colour())
        embed.add_field(name="Enabled", value="Yes" if enabled else "No", inline=True)
        await ctx.send(embed=embed)
