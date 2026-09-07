import discord
from redbot.core import commands

from ..abc import CompositeMetaClass
from .api_cmds import ApiCommands
from .guild_cmds import GuildCommands


class HermesCommands(ApiCommands, GuildCommands, metaclass=CompositeMetaClass):
    """Subclass all command classes"""
