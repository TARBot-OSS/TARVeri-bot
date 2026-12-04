"""
Base mixin defining the verification service contract and dependencies.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import discord
    from discord.ext import commands

    from tarveri.config import Settings
    from tarveri.database import Database
    from tarveri.rate_limiter import RateLimiter
    from tarveri.services.email_service import EmailService


@dataclass(slots=True)
class RoleSyncResult:
    verified_in: list[tuple[int, str, str]] = field(default_factory=list)  # (guild_id, guild_name, role_name)
    already_had_role_in: list[tuple[int, str, str]] = field(default_factory=list)  # (guild_id, guild_name, role_name)
    missing_role_in: list[str] = field(default_factory=list)
    failed_in: list[str] = field(default_factory=list)
    requires_email_in: list[str] = field(default_factory=list)


class BaseVerificationMixin:
    """Base mixin providing type annotations and lock access for verification mixins."""

    bot: commands.Bot
    db: Database
    secret: str
    rate_limiter: RateLimiter
    settings: Settings
    email_service: EmailService | None
    _guild_role_locks: dict[int, asyncio.Lock]

    def _get_guild_role_lock(self, guild_id: int) -> asyncio.Lock:
        if guild_id not in self._guild_role_locks:
            self._guild_role_locks[guild_id] = asyncio.Lock()
        return self._guild_role_locks[guild_id]

    async def _is_blacklisted_in_guild(
        self,
        guild: discord.Guild,
        user_id: int,
        student_id_hash: str | None = None,
        email_hash: str | None = None,
    ) -> bool:
        """True when the user, student ID hash, or email hash is blacklisted in the guild."""
        if not hasattr(self.db, "is_blacklisted"):  # lightweight test doubles without the blacklist repo
            return False
        try:
            is_bl, _ = await self.db.is_blacklisted(
                guild.id, user_id=user_id, student_id_hash=student_id_hash, email_hash=email_hash
            )
        except Exception as exc:
            # Fail closed: skipping a grant is recoverable by reconciliation, a blacklist bypass is not.
            logging.getLogger("tarveri").warning("Blacklist check failed for %s in %s: %s", user_id, guild, exc)
            return True
        # `is True` so unconfigured mocks (truthy MagicMock results) never block role grants
        return is_bl is True

    async def _alumni_role_blocked(
        self,
        guild: discord.Guild,
        user_id: int,
        student_id_hash: str | None,
        email_hash: str | None,
    ) -> bool:
        """True when blacklist or the guild's enforced email policy forbids granting the alumni role."""
        if await self._is_blacklisted_in_guild(guild, user_id, student_id_hash, email_hash):
            return True
        if email_hash:
            return False
        if not hasattr(self.db, "is_guild_email_verification_enabled"):
            return False
        try:
            required = await self.db.is_guild_email_verification_enabled(guild.id)
            enforced = await self.db.is_guild_email_enforcement_enabled(guild.id)
        except Exception as exc:
            logging.getLogger("tarveri").warning("Email policy check failed for %s: %s", guild, exc)
            return True
        if enforced is not True:
            enforced = getattr(getattr(self, "settings", None), "enable_email_role_enforcement", False)
        # Alumni are past-verified, so only an enforced email policy blocks them (see INC-2026-09A).
        return required is True and enforced is True

    async def get_or_fetch_member(self, guild: discord.Guild, user_id: int) -> discord.Member | None: ...

    async def get_mutual_guilds_for_user(self, user_id: int) -> list[discord.Guild]: ...
