import importlib.util
import sys
import types

# Allow pure-Python unit tests in fcfinance/tests to run cleanly on CI or
# local machines that do not have Red-DiscordBot installed.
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
