from __future__ import annotations

import discord

from .formatting import EmbedSpec


def to_discord_embed(spec: EmbedSpec) -> discord.Embed:
    """Convert a pure EmbedSpec into a discord.Embed."""
    embed = discord.Embed(
        title=spec.title,
        description=spec.description,
        color=discord.Color(spec.color),
        url=spec.url,
    )
    for field in spec.fields:
        embed.add_field(name=field.name, value=field.value, inline=field.inline)
    if spec.footer:
        embed.set_footer(text=spec.footer)
    return embed
