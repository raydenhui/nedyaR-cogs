"""Shared pytest setup for offline Hermes cog unit tests."""

from __future__ import annotations

import importlib.util
import sys
import types

# Allow pure-Python unit tests to run cleanly when Red-DiscordBot is absent.
if importlib.util.find_spec("redbot") is None:
    redbot = types.ModuleType("redbot")
    redbot_core = types.ModuleType("redbot.core")
    redbot_bot = types.ModuleType("redbot.core.bot")
    redbot_utils = types.ModuleType("redbot.core.utils")

    class _DummyRed:
        pass

    def _dummy_euds(_path: str) -> str:
        return "Stub EUD statement for unit tests."

    redbot_bot.Red = _DummyRed
    redbot_utils.get_end_user_data_statement = _dummy_euds
    redbot.core = redbot_core
    redbot_core.bot = redbot_bot
    redbot_core.utils = redbot_utils

    sys.modules["redbot"] = redbot
    sys.modules["redbot.core"] = redbot_core
    sys.modules["redbot.core.bot"] = redbot_bot
    sys.modules["redbot.core.utils"] = redbot_utils
