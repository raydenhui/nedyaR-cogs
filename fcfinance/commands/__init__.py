from __future__ import annotations

from ..abc import CompositeMetaClass
from .finance_cmds import FinanceCommands
from .setup_cmds import SetupCommands
from .slash_cmds import SlashCommands


class FCFinanceCommands(SetupCommands, FinanceCommands, SlashCommands, metaclass=CompositeMetaClass):
    """Combined command mixin for FCFinance."""
