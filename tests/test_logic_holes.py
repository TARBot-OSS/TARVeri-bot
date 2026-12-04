"""Regression tests for the access-control and invariant logic holes (items 1-7)."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from tarveri.cogs.admin_cog import AdminCog
from tarveri.cogs.admin_dashboard_modals import NOT_IN_GUILD_MSG
from tarveri.cogs.guest_cog import GuestCog
from tarveri.config import EXTENSION_TOO_FAR_MSG, extension_exceeds_cap, get_configured_tz, hash_student_id
from tarveri.database import Database
from tarveri.rate_limiter import RateLimiter
from tarveri.services.guest_service import GuestService
from tarveri.services.verification_service import VerificationService
from tarveri.views.guest_views import VouchModal


def _role(name: str, position: int) -> MagicMock:
    role = MagicMock(spec=discord.Role)
    role.name = name
    role.position = position
    return role


def _guild(guild_id: int, name: str, roles: list) -> MagicMock:
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    guild.name = name
    guild.roles = roles
    me = MagicMock()
    me.guild_permissions.manage_roles = True
    me.top_role.position = 20
    guild.me = me
    return guild


def _member(user_id: int, roles: list) -> MagicMock:
    member = MagicMock(spec=discord.Member)
    member.id = user_id
    member.roles = roles
    member.add_roles = AsyncMock()
    member.remove_roles = AsyncMock()
    return member


@pytest.fixture
async def db(tmp_path):
    database = Database(str(tmp_path / "logic_holes.db"))
    await database.connect()
    yield database
    await database.close()


# --- Item 1: /dropout only grants Guest(Approved) where student roles were stripped ---


@pytest.mark.asyncio
async def test_dropout_grants_guest_only_where_student_roles_were_stripped(db):
    focs = _role("FOCS", 5)
    guest_a = _role("Guest(Approved)", 2)
    guest_b = _role("Guest(Approved)", 2)
    guild_a = _guild(1, "Throwaway", [focs, guest_a])
    guild_b = _guild(2, "Strict", [guest_b])
    guild_a.create_role = AsyncMock(return_value=guest_a)
    guild_b.create_role = AsyncMock(return_value=guest_b)

    user_id = 4242
    member_a = _member(user_id, [focs])
    member_b = _member(user_id, [])
    guild_a.get_member.return_value = member_a
    guild_b.get_member.return_value = member_b

    bot = MagicMock()
    bot.guilds = [guild_a, guild_b]
    service = VerificationService(bot, db, "secret", RateLimiter())
    await db.record_verification(user_id, "hash_dropout_mt", "M", campus_code="W", level_code="R")

    result = await service.process_student_dropout(member_a, reason="Gap year")

    assert result["success"] is True
    assert result["guest_guilds_granted"] == 1
    member_a.add_roles.assert_called_once()
    member_b.add_roles.assert_not_called()


# --- Item 2: STUDENT_ID / EMAIL blacklists apply even when callers omit hashes ---


@pytest.mark.asyncio
async def test_assign_role_without_hashes_still_honours_student_id_blacklist(db):
    focs = _role("FOCS", 5)
    guild = _guild(10, "Main", [focs])
    member = _member(5150, [])
    guild.get_member.return_value = member

    service = VerificationService(MagicMock(), db, "secret", RateLimiter())
    await db.record_verification(member.id, "hash_banned", "M", campus_code="W", level_code="R")
    await db.add_to_blacklist(guild.id, "STUDENT_ID", "hash_banned", reason="fraud")

    result = await service.assign_role_across_guilds(member.id, "FOCS", [guild])

    member.add_roles.assert_not_called()
    assert not result.verified_in


@pytest.mark.asyncio
async def test_restore_roles_passes_identity_hashes(db):
    user_id = 6161
    await db.record_verification(user_id, "hash_restore", "M", campus_code="W", level_code="R")

    bot = MagicMock()
    service = MagicMock()
    sync_result = MagicMock(verified_in=[], already_had_role_in=[], missing_role_in=[], failed_in=[])
    sync_result.requires_email_in = []
    service.assign_role_across_guilds = AsyncMock(return_value=sync_result)
    service.format_role_summary.return_value = "ok"
    guild = _guild(20, "Main", [])
    service.get_mutual_guilds_for_user = AsyncMock(return_value=[guild])
    cog = AdminCog(bot=bot, db=db, service=service, rate_limiter=MagicMock(), admin_role_name="Admin")

    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.guild_permissions.administrator = True
    interaction.guild = guild
    interaction.response.defer = AsyncMock()
    interaction.response.send_message = AsyncMock()
    interaction.followup.send = AsyncMock()
    target = MagicMock(spec=discord.Member)
    target.id = user_id

    await cog.restore_roles.callback(cog, interaction, user=target)

    kwargs = service.assign_role_across_guilds.call_args.kwargs
    assert kwargs["student_id_hash"] == "hash_restore"
    assert kwargs["email_hash"] is None


# --- Item 3: email-required (not enforced) guilds never grant fresh roles to Tier-1 ---


@pytest.mark.asyncio
async def test_tier1_without_student_role_not_granted_in_email_required_guild(db):
    focs, kl = _role("FOCS", 5), _role("KL Main Campus", 4)
    guild = _guild(30, "Opt-In", [focs, kl])
    member = _member(7171, [])
    guild.get_member.return_value = member
    await db.set_guild_email_verification(guild.id, enabled=True)
    await db.record_verification(member.id, "hash_t1", "M", campus_code="W", level_code="R")
    service = VerificationService(MagicMock(), db, "secret", RateLimiter())

    result = await service.assign_role_across_guilds(member.id, "FOCS", [guild], campus_role_name="KL Main Campus")

    assert result.requires_email_in == ["Opt-In"]
    member.add_roles.assert_not_called()


@pytest.mark.asyncio
async def test_tier1_holding_student_role_still_restored_inc_2026_09a(db):
    focs, kl = _role("FOCS", 5), _role("KL Main Campus", 4)
    guild = _guild(31, "Opt-In", [focs, kl])
    member = _member(7272, [kl])
    guild.get_member.return_value = member
    await db.set_guild_email_verification(guild.id, enabled=True)
    await db.record_verification(member.id, "hash_t1b", "M", campus_code="W", level_code="R")
    service = VerificationService(MagicMock(), db, "secret", RateLimiter())

    result = await service.assign_role_across_guilds(member.id, "FOCS", [guild], campus_role_name="KL Main Campus")

    assert not result.requires_email_in
    member.add_roles.assert_called()
    assert focs in member.add_roles.call_args.args


# --- Item 4: hoster gates and same-guild target checks ---


def _admin_cog(db, hoster_id):
    bot = MagicMock()
    bot.settings = SimpleNamespace(hoster_discord_id=hoster_id)
    return AdminCog(bot=bot, db=db, service=MagicMock(), rate_limiter=MagicMock(), admin_role_name="Admin")


def _admin_interaction(user_id: int, guild) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.id = user_id
    interaction.user.guild_permissions.administrator = True
    interaction.guild = guild
    interaction.response.defer = AsyncMock()
    interaction.response.send_message = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


@pytest.mark.asyncio
async def test_check_hoster_configured_and_fallback(db):
    guild = _guild(40, "Tenant", [])
    admin = _admin_interaction(111, guild)
    hoster = _admin_interaction(999, guild)

    configured = _admin_cog(db, 999)
    assert configured._check_hoster(hoster) is True
    assert configured._check_hoster(admin) is False

    unconfigured = _admin_cog(db, None)
    assert unconfigured._check_hoster(admin) is True


@pytest.mark.asyncio
async def test_society_bridge_pair_rejects_non_hoster_admin(db):
    cog = _admin_cog(db, 999)
    interaction = _admin_interaction(111, _guild(41, "Tenant", []))

    await cog.pair_society.callback(cog, interaction, society_guild_id="123456")

    interaction.response.send_message.assert_called_once()
    assert "permission" in interaction.response.send_message.call_args.args[0]


@pytest.mark.asyncio
async def test_unverify_rejects_target_outside_caller_guild(db):
    cog = _admin_cog(db, 999)
    guild = _guild(42, "Tenant", [])
    guild.get_member.return_value = None
    guild.fetch_member = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "Unknown Member"))
    interaction = _admin_interaction(111, guild)
    cog.service.unverify_member = AsyncMock()
    target = MagicMock(spec=discord.User)
    target.id = 8080

    await cog.unverify.callback(cog, interaction, user=target)

    interaction.followup.send.assert_called_once_with(NOT_IN_GUILD_MSG, ephemeral=True)
    cog.service.unverify_member.assert_not_called()


# --- Item 5: referral generation needs a DB record and honours identity blacklists ---


@pytest.mark.asyncio
async def test_create_referral_blocked_by_student_id_blacklist(db):
    service = GuestService(MagicMock(), db, admin_role_name="Admin")
    await db.record_verification(9001, "hash_ref_banned", "M")
    await db.add_to_blacklist(50, "STUDENT_ID", "hash_ref_banned", reason="fraud")
    user = _member(9001, [])

    ok, msg = await service.create_referral_code(50, user)

    assert ok is False
    assert "blacklisted" in msg


def _guest_interaction(user, guild) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = guild
    interaction.user = user
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


@pytest.mark.asyncio
async def test_referral_generate_rejects_role_without_db_record(db):
    guild = _guild(51, "Main", [])
    cog = GuestCog(MagicMock(), db, GuestService(MagicMock(), db), MagicMock(spec=VerificationService))
    interaction = _guest_interaction(_member(9100, [_role("FOCS", 5)]), guild)

    await cog.referral_generate.callback(cog, interaction, ttl_hours=48)

    assert "Only verified TARUMT students" in interaction.response.send_message.call_args.args[0]


@pytest.mark.asyncio
async def test_referral_generate_email_gate_blocks_tier1_without_student_role(db):
    guild = _guild(52, "Opt-In", [])
    await db.set_guild_email_verification(guild.id, enabled=True)
    await db.record_verification(9200, "hash_ref_t1", "M")
    cog = GuestCog(MagicMock(), db, GuestService(MagicMock(), db), MagicMock(spec=VerificationService))

    blocked = _guest_interaction(_member(9200, []), guild)
    await cog.referral_generate.callback(cog, blocked, ttl_hours=48)
    assert "Only verified TARUMT students" in blocked.response.send_message.call_args.args[0]

    allowed = _guest_interaction(_member(9200, [_role("FOCS", 5)]), guild)
    await cog.referral_generate.callback(cog, allowed, ttl_hours=48)
    allowed.followup.send.assert_called_once()
    assert "TAR-" in allowed.followup.send.call_args.kwargs["embed"].description


# --- Item 6: VouchModal never mutates a closed ticket ---


@pytest.mark.asyncio
async def test_vouch_modal_rejects_closed_ticket():
    guest_service = MagicMock()
    guest_service.db.get_guest_ticket_by_id = AsyncMock(return_value={"ticket_id": 1, "status": "APPROVED"})
    guest_service.db.update_guest_ticket_vouch = AsyncMock()
    message = MagicMock(spec=discord.Message)
    message.edit = AsyncMock()
    modal = VouchModal(guest_service, {"ticket_id": 1, "status": "OPEN"}, message)
    modal.vouch_note._value = "Classmate"

    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()

    await modal.on_submit(interaction)

    assert "already closed" in interaction.followup.send.call_args.args[0]
    guest_service.db.update_guest_ticket_vouch.assert_not_called()
    message.edit.assert_not_called()


# --- Item 7: self-service card expiry extensions are capped at 3 years ---


def _month_shift(today: datetime, months: int) -> str:
    total = today.year * 12 + (today.month - 1) + months
    return f"{total // 12:04d}-{total % 12 + 1:02d}-28"


def test_extension_cap_boundary():
    today = datetime.now(get_configured_tz())
    assert extension_exceeds_cap(_month_shift(today, 36)) is False
    assert extension_exceeds_cap(_month_shift(today, 37)) is True


@pytest.mark.asyncio
async def test_verify_refresh_cannot_push_expiry_past_cap(db):
    student_id = "24WMR12331"
    user = MagicMock(spec=discord.Member)
    user.id = 9300
    stored = f"{datetime.now(get_configured_tz()).year + 1}-06-30"
    await db.record_verification(
        user.id,
        hash_student_id(student_id, "secret"),
        "M",
        campus_code="W",
        level_code="R",
        card_expiry_date=stored,
    )
    service = VerificationService(MagicMock(), db, "secret", RateLimiter())
    far_yy = (datetime.now(get_configured_tz()).year + 10) % 100

    reply = await service.perform_verification(user, student_id, raw_expiry_date=f"12/{far_yy:02d}")

    assert reply == EXTENSION_TOO_FAR_MSG
    assert (await db.get_verification_details(user.id))["card_expiry_date"] == stored
