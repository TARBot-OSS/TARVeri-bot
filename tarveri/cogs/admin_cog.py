"""
Admin Commands, Interactive Dashboard & Audit Tools for TARVeri.
"""

from __future__ import annotations

import logging
from typing import Any

import discord
from discord.ext import commands

from tarveri.cogs.admin import groups
from tarveri.cogs.admin.blacklist_mixin import AdminBlacklistCommands
from tarveri.cogs.admin.settings_mixin import AdminSettingsCommands
from tarveri.cogs.admin.society_bridge_mixin import AdminSocietyBridgeCommands
from tarveri.cogs.admin.status_mixin import AdminStatusCommands
from tarveri.cogs.admin.users_mixin import AdminUserCommands
from tarveri.database import Database
from tarveri.rate_limiter import RateLimiter
from tarveri.services.guest_service import GuestService
from tarveri.services.log_service import LogRotationService
from tarveri.services.update_checker import UpdateCheckerService
from tarveri.services.uptime_service import UptimeService
from tarveri.services.verification_service import VerificationService
from tarveri.views.admin_views import MassRevocationApprovalView
from tarveri.views.guest_views import is_admin_or_has_role

logger = logging.getLogger("tarveri")


class AdminCog(
    AdminStatusCommands,
    AdminUserCommands,
    AdminSettingsCommands,
    AdminBlacklistCommands,
    AdminSocietyBridgeCommands,
    commands.Cog,
    name="Admin",
):
    """Consolidated Administrator Control Center and Server Operations."""

    admin_group = groups.admin_group
    society_bridge_group = groups.society_bridge_group
    blacklist_group = groups.blacklist_group

    def __init__(
        self,
        bot: commands.Bot,
        db: Database,
        service: VerificationService,
        rate_limiter: RateLimiter,
        admin_role_name: str,
        update_checker: UpdateCheckerService | None = None,
        log_rotator: LogRotationService | None = None,
        guest_service: GuestService | None = None,
        uptime_service: UptimeService | None = None,
        dead_letter_service: Any = None,
    ):
        self.bot = bot
        self.db = db
        self.service = service
        self.rate_limiter = rate_limiter
        self.admin_role_name = admin_role_name
        self.update_checker = update_checker
        self.log_rotator = log_rotator
        self.guest_service = guest_service
        self.uptime_service = uptime_service
        self.dead_letter_service = dead_letter_service

    def _check_admin(self, interaction: discord.Interaction) -> bool:
        return is_admin_or_has_role(interaction, self.admin_role_name)

    def _hoster_id(self) -> int | None:
        hoster_id = getattr(getattr(self.bot, "settings", None), "hoster_discord_id", None)
        return hoster_id if isinstance(hoster_id, int) and not isinstance(hoster_id, bool) and hoster_id else None

    def _check_hoster(self, interaction: discord.Interaction) -> bool:
        """Bot-wide operations: only the configured hoster; falls back to admin check when none is configured."""
        hoster_id = self._hoster_id()
        if hoster_id is None:
            return self._check_admin(interaction)
        return interaction.user.id == hoster_id

    async def _target_in_caller_guild(self, interaction: discord.Interaction, user_id: int) -> bool:
        """Multi-tenant guard: a non-hoster admin may only act on members of their own server."""
        hoster_id = self._hoster_id()
        if hoster_id is None or interaction.user.id == hoster_id:
            return True
        guild = interaction.guild
        if guild is None:
            return False
        if guild.get_member(user_id) is not None:
            return True
        try:
            await guild.fetch_member(user_id)
            return True
        except discord.HTTPException:
            return False

    def _get_guest_service(self) -> GuestService:
        """Prefers the bot-wide guest service (single RoleManager); builds one only when none is wired."""
        return (
            self.guest_service
            or getattr(self.bot, "guest_service", None)
            or GuestService(
                bot=self.bot, db=self.db, rate_limiter=self.rate_limiter, admin_role_name=self.admin_role_name
            )
        )

    async def _build_gateway_panel(self, guild: discord.Guild | None) -> tuple[discord.Embed, discord.ui.View]:
        """Builds the verification gateway panel embed and its persistent view for a guild."""
        from tarveri.cogs.guest_cog import VerificationGatewayView, build_gateway_panel_embed

        email_required = await self.db.is_guild_email_verification_enabled(guild.id) if guild else False
        embed = build_gateway_panel_embed(
            guild_name=guild.name if guild else "the Server", require_email=email_required
        )
        return embed, VerificationGatewayView(self.service, self._get_guest_service())


__all__ = ["AdminCog", "MassRevocationApprovalView", "is_admin_or_has_role"]
