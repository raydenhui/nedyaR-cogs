from redbot.core.bot import Red
from redbot.core.utils import get_end_user_data_statement

__red_end_user_data_statement__ = get_end_user_data_statement(__file__)


async def setup(bot: Red) -> None:
    from .hermes import Hermes

    cog = Hermes(bot)
    await bot.add_cog(cog)
