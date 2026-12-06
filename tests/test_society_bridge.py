"""
Unit tests for TARClub society bridge, pairing token generation, and student eligibility queries.
"""

from __future__ import annotations

import pytest

from tarveri.config import generate_society_pairing_token, sign_society_pairing
from tarveri.database import Database


def test_pairing_token_format():
    guild_id = 123456789012345678
    token, token_hash = generate_society_pairing_token(guild_id, "s3cret")

    assert token.startswith(f"TARV-{guild_id}-")
    assert len(token_hash) == 64  # SHA-256
    _, _, ts, sig = token.split("-")
    assert sig == sign_society_pairing(guild_id, int(ts), "s3cret")


def test_pairing_token_requires_secret(monkeypatch):
    monkeypatch.delenv("TARVERI_BRIDGE_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="TARVERI_BRIDGE_SECRET"):
        generate_society_pairing_token(1)


async def test_society_pairing_crud(db: Database):
    guild_id = 987654321098765432
    _, token_hash = generate_society_pairing_token(guild_id, "s3cret")

    def find(rows):
        return next((r for r in rows if r["society_guild_id"] == guild_id), None)

    assert find(await db.list_paired_societies()) is None
    assert await db.revoke_society_pairing(guild_id) is False

    await db.create_society_pairing(
        society_guild_id=guild_id,
        token_hash=token_hash,
        paired_by=111222333,
        notes="Computer Science Society",
    )

    paired = find(await db.list_paired_societies())
    assert paired is not None
    assert paired["paired_by_user_id"] == 111222333
    assert paired["is_active"] is True
    assert paired["notes"] == "Computer Science Society"

    assert await db.revoke_society_pairing(guild_id) is True
    after_revoke = find(await db.list_paired_societies())
    assert after_revoke is not None
    assert after_revoke["is_active"] is False

    # Re-pairing reactivates the existing row
    await db.create_society_pairing(society_guild_id=guild_id, token_hash=token_hash, paired_by=1)
    assert find(await db.list_paired_societies())["is_active"] is True
