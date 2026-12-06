import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord

from tarveri.cogs.verification_cog import VerificationCog
from tarveri.config import Settings
from tarveri.database import Database
from tarveri.rate_limiter import RateLimiter
from tarveri.services.storage_guard_service import StorageGuardService

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "borg_backup.sh"


def _cog(db):
    return VerificationCog(MagicMock(), db, MagicMock(), RateLimiter())


def _message(user_id: int):
    guild = MagicMock(spec=discord.Guild)
    guild.id = 4242
    author = MagicMock(spec=discord.Member)
    author.id = user_id
    author.bot = False
    author.send = AsyncMock()
    message = MagicMock(spec=discord.Message)
    message.guild = guild
    message.author = author
    return message


async def test_is_help_channel_hits_ram_and_invalidates_on_write(db):
    cog = _cog(db)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 31337
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = 555
    channel.name = "general"
    channel.guild = guild

    await db.set_guild_help_channel(guild.id, 555)
    db.get_guild_settings = AsyncMock(wraps=db.get_guild_settings)

    assert await cog.is_help_channel(channel) is True
    assert await cog.is_help_channel(channel) is True
    assert db.get_guild_settings.await_count == 1

    await db.set_guild_help_channel(guild.id, 999)
    assert await cog.is_help_channel(channel) is False
    assert db.get_guild_settings.await_count == 2


async def test_lifecycle_negative_cache_skips_sqlite_until_verification_write(db):
    cog = _cog(db)
    db.get_verification_details = AsyncMock(wraps=db.get_verification_details)
    message = _message(8080)

    # Unverified user: second message must not re-query SQLite.
    await cog.handle_expired_student_activity(message)
    await cog.handle_expired_student_activity(message)
    assert db.get_verification_details.await_count == 1

    # Verifying drops the cached entry so the next message is checked again.
    await db.record_verification(8080, "hash-8080", "M", card_expiry_date="2999-05-31")
    await cog.handle_expired_student_activity(message)
    await cog.handle_expired_student_activity(message)
    assert db.get_verification_details.await_count == 2
    message.author.send.assert_not_called()


async def test_bot_disables_message_and_voice_caches(tmp_path):
    from tarveri.bot import TARVeriBot

    settings = Settings(
        bot_token="t",
        id_hash_secret="s",
        db_path=str(tmp_path / "bot.db"),
        sqlite_mmap_size_mb=8,
        uptime_heartbeat_interval_seconds=90,
    )
    bot = TARVeriBot(settings)
    try:
        assert bot._connection.max_messages is None
        assert bot._connection.member_cache_flags.voice is False
        assert bot._connection.member_cache_flags.joined is True
        assert bot.db.mmap_size_mb == 8
        assert bot.uptime_service.heartbeat_interval_seconds == 90
    finally:
        await bot.close()


async def test_database_mmap_size_and_incremental_vacuum(tmp_path):
    db = Database(str(tmp_path / "mmap.db"), mmap_size_mb=2)
    await db.connect()
    try:
        cursor = await db._conn.execute("PRAGMA mmap_size;")
        assert (await cursor.fetchone())[0] == 2 * 1024 * 1024
        cursor = await db._conn.execute("PRAGMA auto_vacuum;")
        assert (await cursor.fetchone())[0] == 2  # INCREMENTAL on a fresh DB file
        await db.incremental_vacuum(pages=50)
    finally:
        await db.close()


async def test_daily_maintenance_prunes_with_retention_and_vacuums(tmp_path):
    settings = Settings(bot_token="t", id_hash_secret="s", db_path=str(tmp_path / "x.db"), audit_log_retention_days=45)
    db = MagicMock()
    db.prune_audit_logs = AsyncMock()
    db.incremental_vacuum = AsyncMock()
    service = StorageGuardService(db=db, settings=settings)

    await service._daily_maintenance()

    db.prune_audit_logs.assert_awaited_once_with(older_than_days=45)
    db.incremental_vacuum.assert_awaited_once_with(pages=200)


def test_borg_backup_script_syntax_and_help():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
    result = subprocess.run(["bash", str(SCRIPT), "--help"], capture_output=True, text=True, check=True)
    assert "TARVERI_BORG_REPO" in result.stdout
