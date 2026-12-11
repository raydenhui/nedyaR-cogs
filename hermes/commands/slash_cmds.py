"""Discord ``/hermes`` application command group (24 subcommands, <= Discord's 25 cap)."""

from __future__ import annotations

from typing import Optional

import discord
from redbot.core import app_commands

from ..discord_bridge import derive_thread_name

_REASONING_CHOICES = [
    app_commands.Choice(name=level, value=level)
    for level in (
        "none",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
        "ultra",
        "reset",
        "show",
        "hide",
    )
]

_APPROVE_CHOICES = [
    app_commands.Choice(name=scope, value=scope)
    for scope in ("once", "session", "always", "all")
]


class SlashCommands:
    """Single ``/hermes`` slash command group forwarded to Hermes Relay."""

    hermes_slash = app_commands.Group(
        name="hermes",
        description="Interact with Hermes Agent",
    )

    async def _forward_slash(self, interaction: discord.Interaction, command_text: str) -> None:
        allowed, reason = await self.is_interaction_authorized(interaction)
        if not allowed:
            await interaction.response.send_message(reason, ephemeral=True)
            return

        if not self.relay_server.is_connected and not self.relay_server.buffered_only:
            await interaction.response.send_message(
                "Hermes gateway is not connected. Ask the bot owner to check `[p]hermes relay status`.",
                ephemeral=True,
            )
            return

        user = interaction.user
        is_owner = await self.bot.is_owner(user)
        role_ids = [r.id for r in getattr(user, "roles", ()) or ()] if interaction.guild is not None else ()
        allowed_econ, refusal, econ_policy = await self.economy_bridge.precheck_turn(
            user=user,
            guild=interaction.guild,
            is_owner=is_owner,
            role_ids=role_ids,
            is_command=True,
            command_text=command_text,
        )
        if not allowed_econ:
            await interaction.response.send_message(refusal, ephemeral=True)
            return

        await interaction.response.defer()
        self.bridge.register_pending_slash_interaction(str(interaction.channel_id), interaction)
        channel = interaction.channel
        profile = await self.resolve_profile_for_scope(
            user=user,
            guild_id=getattr(interaction, "guild_id", None),
            channel_id=getattr(channel, "id", None),
            parent_channel_id=getattr(channel, "parent_id", None),
            is_owner=is_owner,
        )
        if econ_policy is not None:
            self.economy_bridge.register_turn(
                message_id=interaction.id,
                user_id=user.id,
                guild_id=getattr(interaction, "guild_id", None),
                channel_id=channel.id,
                profile=profile,
                prompt_text=command_text,
                input_chars=len(command_text or ""),
                policy=econ_policy,
                user_obj=user,
            )
        event = self.bridge.build_interaction_command_event(
            interaction, command_text, profile=profile
        )
        status = await self.relay_server.push_inbound(event)
        if status == "buffered":
            await interaction.followup.send("Hermes gateway is idle; your command was queued.")

    @hermes_slash.command(name="new", description="Start a new Hermes conversation")
    async def slash_new(self, interaction: discord.Interaction) -> None:
        await self._forward_slash(interaction, "/new")

    @hermes_slash.command(name="reset", description="Reset your Hermes session")
    async def slash_reset(self, interaction: discord.Interaction) -> None:
        await self._forward_slash(interaction, "/reset")

    @hermes_slash.command(name="model", description="Show or change the model")
    @app_commands.describe(name="Model name (leave empty to show current)")
    async def slash_model(self, interaction: discord.Interaction, name: Optional[str] = None) -> None:
        cmd = f"/model {name.strip()}" if name and name.strip() else "/model"
        await self._forward_slash(interaction, cmd)

    @hermes_slash.command(name="reasoning", description="Show or change reasoning effort")
    @app_commands.describe(effort="Effort level, reset, or show/hide")
    @app_commands.choices(effort=_REASONING_CHOICES)
    async def slash_reasoning(
        self, interaction: discord.Interaction, effort: Optional[str] = None
    ) -> None:
        cmd = f"/reasoning {effort}" if effort else "/reasoning"
        await self._forward_slash(interaction, cmd)

    @hermes_slash.command(name="personality", description="Show or set a personality")
    @app_commands.describe(name="Personality name (leave empty to list)")
    async def slash_personality(
        self, interaction: discord.Interaction, name: Optional[str] = None
    ) -> None:
        cmd = f"/personality {name.strip()}" if name and name.strip() else "/personality"
        await self._forward_slash(interaction, cmd)

    @hermes_slash.command(name="status", description="Show Hermes session status")
    async def slash_status(self, interaction: discord.Interaction) -> None:
        await self._forward_slash(interaction, "/status")

    @hermes_slash.command(name="stop", description="Stop the running Hermes agent")
    async def slash_stop(self, interaction: discord.Interaction) -> None:
        await self._forward_slash(interaction, "/stop")

    @hermes_slash.command(name="steer", description="Inject a message after the next tool call")
    @app_commands.describe(text="Steering instruction for the running agent")
    async def slash_steer(self, interaction: discord.Interaction, text: str) -> None:
        await self._forward_slash(interaction, f"/steer {text}")

    @hermes_slash.command(name="queue", description="Queue a prompt for the next turn")
    @app_commands.describe(text="Prompt to queue")
    async def slash_queue(self, interaction: discord.Interaction, text: str) -> None:
        await self._forward_slash(interaction, f"/queue {text}")

    @hermes_slash.command(name="retry", description="Retry your last message")
    async def slash_retry(self, interaction: discord.Interaction) -> None:
        await self._forward_slash(interaction, "/retry")

    @hermes_slash.command(name="undo", description="Remove the last exchange")
    async def slash_undo(self, interaction: discord.Interaction) -> None:
        await self._forward_slash(interaction, "/undo")

    @hermes_slash.command(name="compress", description="Compress conversation context")
    async def slash_compress(self, interaction: discord.Interaction) -> None:
        await self._forward_slash(interaction, "/compress")

    @hermes_slash.command(name="title", description="Set or show the session title")
    @app_commands.describe(text="New title (leave empty to show)")
    async def slash_title(self, interaction: discord.Interaction, text: Optional[str] = None) -> None:
        cmd = f"/title {text.strip()}" if text and text.strip() else "/title"
        await self._forward_slash(interaction, cmd)

    @hermes_slash.command(name="resume", description="Resume a previously named session")
    @app_commands.describe(name="Session title or ID")
    async def slash_resume(
        self, interaction: discord.Interaction, name: Optional[str] = None
    ) -> None:
        cmd = f"/resume {name.strip()}" if name and name.strip() else "/resume"
        await self._forward_slash(interaction, cmd)

    @hermes_slash.command(name="usage", description="Show token usage for this session")
    async def slash_usage(self, interaction: discord.Interaction) -> None:
        await self._forward_slash(interaction, "/usage")

    @hermes_slash.command(name="btw", description="Ask a side question about the current session")
    @app_commands.describe(text="Question to ask")
    async def slash_btw(self, interaction: discord.Interaction, text: str) -> None:
        await self._forward_slash(interaction, f"/btw {text}")

    @hermes_slash.command(name="bg", description="Run a prompt in a separate background session")
    @app_commands.describe(text="Prompt to run in background")
    async def slash_bg(self, interaction: discord.Interaction, text: str) -> None:
        await self._forward_slash(interaction, f"/bg {text}")

    @hermes_slash.command(name="branch", description="Fork the current session into a sibling thread")
    @app_commands.describe(title="Optional title for the branched thread")
    async def slash_branch(
        self, interaction: discord.Interaction, title: Optional[str] = None
    ) -> None:
        cmd = f"/branch {title.strip()}" if title and title.strip() else "/branch"
        await self._forward_slash(interaction, cmd)

    @hermes_slash.command(name="thread", description="Create a Discord thread for a Hermes session")
    @app_commands.describe(
        name="Thread title",
        message="Optional opening prompt to send into the new thread",
    )
    async def slash_thread(
        self,
        interaction: discord.Interaction,
        name: Optional[str] = None,
        message: Optional[str] = None,
    ) -> None:
        allowed, reason = await self.is_interaction_authorized(interaction)
        if not allowed:
            await interaction.response.send_message(reason, ephemeral=True)
            return
        if interaction.guild is None:
            await interaction.response.send_message(
                "Threads can only be created inside a server text channel.", ephemeral=True
            )
            return
        channel = interaction.channel
        if isinstance(channel, discord.Thread) or getattr(channel, "parent_id", None) is not None:
            await interaction.response.send_message("You are already inside a thread.", ephemeral=True)
            return

        opening_prompt = message.strip() if message else ""
        econ_policy = None
        is_owner = await self.bot.is_owner(interaction.user)
        if opening_prompt:
            role_ids = [r.id for r in getattr(interaction.user, "roles", ()) or ()]
            allowed_econ, refusal, econ_policy = await self.economy_bridge.precheck_turn(
                user=interaction.user,
                guild=interaction.guild,
                is_owner=is_owner,
                role_ids=role_ids,
                is_command=False,
                command_text=opening_prompt,
            )
            if not allowed_econ:
                await interaction.response.send_message(refusal, ephemeral=True)
                return

        await interaction.response.defer()
        thread_name = derive_thread_name(name or message or "Hermes Thread", max_len=100)
        try:
            thread = await channel.create_thread(
                name=thread_name,
                type=discord.ChannelType.public_thread,
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            await interaction.followup.send(f"Could not create thread: {exc}")
            return

        self.bridge.register_auto_thread(str(thread.id), thread_name)
        await interaction.followup.send(f"Created thread {thread.mention}.")

        if opening_prompt:
            if not self.relay_server.is_connected and not self.relay_server.buffered_only:
                await thread.send("Hermes gateway is currently disconnected.")
                return
            display_name = getattr(interaction.user, "display_name", None) or interaction.user.name
            chan_name = getattr(channel, "name", str(channel.id))
            profile = await self.resolve_profile_for_scope(
                user=interaction.user,
                guild_id=getattr(interaction, "guild_id", None),
                channel_id=channel.id,
                parent_channel_id=getattr(channel, "parent_id", None),
                is_owner=is_owner,
            )
            if econ_policy is not None:
                self.economy_bridge.register_turn(
                    message_id=interaction.id,
                    user_id=interaction.user.id,
                    guild_id=getattr(interaction, "guild_id", None),
                    channel_id=thread.id,
                    profile=profile,
                    prompt_text=opening_prompt,
                    input_chars=len(opening_prompt),
                    policy=econ_policy,
                    user_obj=interaction.user,
                )
            source = {
                "platform": "discord",
                "chat_id": str(thread.id),
                "chat_type": "thread",
                "chat_name": f"{interaction.guild.name} / #{chan_name} > {thread_name}",
                "user_id": str(interaction.user.id),
                "user_name": display_name,
                "user_display_name": display_name,
                "thread_id": str(thread.id),
                "parent_chat_id": str(channel.id),
                "scope_id": str(interaction.guild_id),
                "chat_topic": getattr(channel, "topic", None),
                "message_id": str(interaction.id),
                "auto_thread_created": True,
                "auto_thread_initial_name": thread_name,
            }
            if profile:
                source["profile"] = profile
            event = {
                "text": opening_prompt,
                "message_type": "text",
                "message_id": str(interaction.id),
                "source": source,
            }
            await self.relay_server.push_inbound(event)

    @hermes_slash.command(name="sethome", description="Set this chat as the Hermes home channel")
    async def slash_sethome(self, interaction: discord.Interaction) -> None:
        await self._forward_slash(interaction, "/sethome")

    @hermes_slash.command(name="approve", description="Approve a pending dangerous command")
    @app_commands.describe(scope="Approval scope")
    @app_commands.choices(scope=_APPROVE_CHOICES)
    async def slash_approve(
        self, interaction: discord.Interaction, scope: Optional[str] = None
    ) -> None:
        cmd = f"/approve {scope}" if scope else "/approve"
        await self._forward_slash(interaction, cmd)

    @hermes_slash.command(name="deny", description="Deny a pending dangerous command")
    @app_commands.describe(reason="Optional reason relayed to the agent")
    async def slash_deny(
        self, interaction: discord.Interaction, reason: Optional[str] = None
    ) -> None:
        cmd = f"/deny {reason.strip()}" if reason and reason.strip() else "/deny"
        await self._forward_slash(interaction, cmd)

    @hermes_slash.command(name="help", description="Show available Hermes commands")
    async def slash_help(self, interaction: discord.Interaction) -> None:
        await self._forward_slash(interaction, "/help")

    @hermes_slash.command(name="cmd", description="Run any Hermes command by name")
    @app_commands.describe(
        command="Command name without leading slash (e.g. insights, reload, voice)",
        args="Optional command arguments",
    )
    async def slash_cmd(
        self,
        interaction: discord.Interaction,
        command: str,
        args: Optional[str] = None,
    ) -> None:
        name = command.strip().lstrip("/")
        if not name:
            await interaction.response.send_message("Please provide a command name.", ephemeral=True)
            return
        full = f"/{name} {args.strip()}" if args and args.strip() else f"/{name}"
        await self._forward_slash(interaction, full)
