from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fcfinance.fcfinance import FCFinance
from fcfinance.models import ConsumablesStock, SubmarineFleetSnapshot, SubmarineSlot


class _FakeSetting:
    def __init__(self, value):
        self._value = value

    async def __call__(self):
        return self._value

    async def set(self, value):
        self._value = value


class _FakeGuildConf:
    def __init__(self):
        self.seen_keys = _FakeSetting([])
        self.seen_sub_alerts = _FakeSetting([])
        self.seen_submission_ids = _FakeSetting([])
        self.poller_initialized = _FakeSetting(True)


@pytest.mark.asyncio
async def test_poll_single_guild_batches_submarines_within_10_minutes():
    base = 1_700_000_000
    s1 = SubmarineSlot("Sub 1", "Syldra", "110", "S+S+U+C", "OJ", "Ready!", "450,000", "", return_time_unix=base)
    s2 = SubmarineSlot("Sub 2", "Altair", "115", "W+S+U+C", "J", "4m", "420,000", "", return_time_unix=base + 240)
    stock = ConsumablesStock("200", "8", "300", "100000", "2026-12-20", "Tester", "Stock OK")
    fleet = SubmarineFleetSnapshot("0", "0", "0", "0%", "0", "0", "0", "0%", (s1, s2), "870,000", stock)

    fake_client = MagicMock()
    fake_client.is_configured = True
    fake_client.fetch_ledger = AsyncMock(return_value=[])
    fake_client.fetch_submarines = AsyncMock(return_value=fleet)
    fake_client.fetch_submissions = AsyncMock(return_value=[])

    guild_conf = _FakeGuildConf()
    fake_conf = MagicMock()
    fake_conf.guild.return_value = guild_conf

    guild = SimpleNamespace(id=12345)
    channel = MagicMock()
    channel.send = AsyncMock()

    with patch("fcfinance.fcfinance.Config.get_conf", return_value=fake_conf):
        cog = FCFinance(MagicMock())

    cog.get_guild_server_client = AsyncMock(return_value=(fake_client, "https://ledger.example.com"))

    # First poll: Sub 1 returned, Sub 2 finishes in 4 minutes -> wait, 0 messages sent
    with patch("fcfinance.fcfinance.time.time", return_value=base + 60):
        await cog._poll_single_guild(guild, channel)
    assert channel.send.await_count == 0
    assert await guild_conf.seen_sub_alerts() == []

    # Second poll: Sub 2 returned -> exactly 1 combined message mentioning both submarines
    with patch("fcfinance.fcfinance.time.time", return_value=base + 240):
        await cog._poll_single_guild(guild, channel)
    assert channel.send.await_count == 1
    embed = channel.send.await_args.kwargs["embed"]
    assert "2 Submarines Returned!" in embed.title
    field_names = [f.name for f in embed.fields]
    assert field_names == ["Sub 1: Syldra", "Sub 2: Altair"]
    assert set(await guild_conf.seen_sub_alerts()) == {f"Sub 1:{base}", f"Sub 2:{base + 240}"}

    # Third poll: both already alerted -> 0 additional messages
    with patch("fcfinance.fcfinance.time.time", return_value=base + 600):
        await cog._poll_single_guild(guild, channel)
    assert channel.send.await_count == 1
