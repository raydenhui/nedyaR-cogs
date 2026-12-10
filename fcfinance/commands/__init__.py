from __future__ import annotations

from ..abc import CompositeMetaClass
from .finance_cmds import FinanceCommands
from .setup_cmds import SetupCommands


class FCFinanceCommands(SetupCommands, FinanceCommands, metaclass=CompositeMetaClass):
    """Combined command mixin for FCFinance."""
