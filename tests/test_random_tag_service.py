from unittest.mock import AsyncMock, MagicMock

import pytest

from tarveri.services.random_tag_service import RandomTagService, calculate_next_random_delay


@pytest.mark.asyncio
async def test_calculate_next_random_delay():
    delay = calculate_next_random_delay(15, 60)
    assert 15 * 60 <= delay <= 61 * 60


@pytest.mark.asyncio
async def test_random_tag_service_config(tmp_path):
    from tarveri.database import Database

    db_path = str(tmp_path / "test_random_tag.db")
    db = Database(db_path)
    await db.connect()

    bot = MagicMock()
    bot.guilds = []

    service = RandomTagService(bot, db)
    await service.start()

    # Initial default config
    config = await service.get_config(123456789)
    assert config["is_enabled"] is False
    assert config["max_daily_runs"] == 5
    assert config["chance_denominator"] == 5
    assert config["word_rotation_mode"] == "random"

    # Update config
    await service.update_config(
        123456789,
        is_enabled=True,
        max_daily_runs=8,
        chance_denominator=3,
        words_list=["Hello", "Sup", "Cheers"],
        word_rotation_mode="round_robin",
    )

    updated = await service.get_config(123456789)
    assert updated["is_enabled"] is True
    assert updated["max_daily_runs"] == 8
    assert updated["chance_denominator"] == 3
    assert updated["words_list"] == ["Hello", "Sup", "Cheers"]
    assert updated["word_rotation_mode"] == "round_robin"

    service.stop()
    await db.close()


@pytest.mark.asyncio
async def test_random_tag_execution_strictly_general(tmp_path):
    from tarveri.database import Database

    db_path = str(tmp_path / "test_tag_exec.db")
    db = Database(db_path)
    await db.connect()

    bot = MagicMock()
    guild = MagicMock()
    guild.id = 123456789
    guild.chunked = True

    # General channel mock
    general_channel = MagicMock()
    general_channel.name = "general"
    general_channel.send = AsyncMock()

    other_channel = MagicMock()
    other_channel.name = "announcements"

    guild.text_channels = [other_channel, general_channel]
    guild.get_channel = MagicMock(return_value=None)

    # Human member and bot member
    human_member = MagicMock()
    human_member.bot = False
    human_member.mention = "<@111222333>"

    bot_member = MagicMock()
    bot_member.bot = True

    guild.members = [bot_member, human_member]
    bot.get_guild = MagicMock(return_value=guild)

    service = RandomTagService(bot, db)
    await service.start()

    await service.update_config(
        123456789,
        is_enabled=True,
        max_daily_runs=5,
        chance_denominator=1,  # 100% chance for test
        words_list=["Yo"],
    )

    await service._process_tick(123456789)

    # Verify message sent only to general channel
    general_channel.send.assert_awaited_once()
    sent_args = general_channel.send.call_args[1]
    assert sent_args["content"] == "Yo <@111222333>"

    service.stop()
    await db.close()


def _guild_with_general(guild_id: int) -> tuple[MagicMock, MagicMock]:
    guild = MagicMock()
    guild.id = guild_id
    guild.chunked = True
    general = MagicMock()
    general.name = "general"
    general.send = AsyncMock()
    guild.text_channels = [general]
    guild.get_channel = MagicMock(return_value=None)
    human = MagicMock()
    human.bot = False
    human.mention = "<@1>"
    guild.members = [human]
    return guild, general


@pytest.mark.asyncio
async def test_worker_survives_its_own_config_updates(tmp_path, monkeypatch):
    """Regression: round_robin + midnight reset inside the worker used to cancel the worker itself."""
    import asyncio

    import tarveri.services.random_tag_service as mod
    from tarveri.database import Database

    monkeypatch.setattr(mod, "calculate_next_random_delay", lambda *_: 0.01)
    db = Database(str(tmp_path / "rt_self.db"))
    await db.connect()
    guild, general = _guild_with_general(42)
    bot = MagicMock()
    bot.guilds = []
    bot.get_guild = MagicMock(return_value=guild)
    service = RandomTagService(bot, db)
    await service.start()

    await service.update_config(
        42,
        is_enabled=True,
        max_daily_runs=2,
        chance_denominator=1,
        words_list=["A", "B"],
        word_rotation_mode="round_robin",
        last_reset_date="2000-01-01",  # forces the midnight reset path on first tick
    )
    worker = service._guild_tasks[42]
    # Poll the persisted counter: it is written after send, so send count alone races it
    for _ in range(500):
        config = await service.get_config(42)
        if config["current_daily_runs"] >= 2:
            break
        await asyncio.sleep(0.01)

    assert general.send.await_count == 2
    assert service._guild_tasks[42] is worker
    assert not worker.done()
    assert config["current_daily_runs"] == 2
    assert config["last_word_index"] == 0  # 0 -> 1 -> 0

    service.stop()
    await asyncio.gather(worker, return_exceptions=True)
    await db.close()


@pytest.mark.asyncio
async def test_worker_keeps_running_after_transient_error(tmp_path, monkeypatch):
    import asyncio

    import tarveri.services.random_tag_service as mod
    from tarveri.database import Database

    monkeypatch.setattr(mod, "calculate_next_random_delay", lambda *_: 0.01)
    db = Database(str(tmp_path / "rt_err.db"))
    await db.connect()
    bot = MagicMock()
    bot.guilds = []
    service = RandomTagService(bot, db)
    service._error_backoff_seconds = 0.0
    calls = []

    async def flaky_tick(guild_id):
        calls.append(guild_id)
        if len(calls) == 1:
            raise RuntimeError("database is locked")

    monkeypatch.setattr(service, "_process_tick", flaky_tick)
    await service.start()
    await service.update_config(7, is_enabled=True)
    worker = service._guild_tasks[7]
    for _ in range(200):
        if len(calls) >= 2:
            break
        await asyncio.sleep(0.01)

    assert len(calls) >= 2
    assert not worker.done()
    service.stop()
    await asyncio.gather(worker, return_exceptions=True)
    await db.close()


@pytest.mark.asyncio
async def test_on_ready_starts_workers_for_enabled_guilds():
    """setup_hook() runs with an empty guild cache; on_ready must start the workers."""
    import asyncio

    from tarveri.bot import TARVeriBot

    bot = MagicMock()
    bot._is_ready_logged = False
    bot.outage_service = None
    bot.console_service = None
    bot.service = None
    bot.guest_service = None
    bot.guilds = []
    bot.db = AsyncMock()
    bot.db.total_verified = AsyncMock(return_value=0)
    bot.capture_admin_roles = AsyncMock()
    bot.random_tag_service = MagicMock()
    bot.random_tag_service.refresh_all_workers = AsyncMock()

    await TARVeriBot.on_ready(bot)
    await asyncio.sleep(0)

    bot.random_tag_service.refresh_all_workers.assert_awaited_once()


@pytest.mark.asyncio
async def test_randomtag_dashboard_rejects_member_without_manage_guild():
    from tarveri.cogs.random_tag_cog import RandomTagCog

    service = MagicMock()
    service.get_config = AsyncMock()
    cog = RandomTagCog(bot=MagicMock(), service=service)
    interaction = MagicMock()
    interaction.user.guild_permissions.manage_guild = False
    interaction.user.guild_permissions.administrator = False
    interaction.response.send_message = AsyncMock()

    await cog.dashboard.callback(cog, interaction)

    service.get_config.assert_not_called()
    assert "Manage Server" in interaction.response.send_message.call_args.args[0]
