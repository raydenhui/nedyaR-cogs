from redbot.core.bot import Red
from redbot.core.utils import get_end_user_data_statement

from .hermes import Hermes

__red_end_user_data_statement__ = get_end_user_data_statement(__file__)


async def setup(bot: Red):
    cog = Hermes(bot)
    await bot.add_cog(cog)
