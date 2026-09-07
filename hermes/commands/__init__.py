import discord
from redbot.core import commands

from ..abc import CompositeMetaClass
from .api_cmds import ApiCommands
from .guild_cmds import DMCommands, GuildCommands


class HermesCommands(ApiCommands, GuildCommands, DMCommands, metaclass=CompositeMetaClass):
    """Subclass all command classes"""
