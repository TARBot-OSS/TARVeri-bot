"""
Pending Mass Actions and Bounced Emails repository mixin.
"""

from __future__ import annotations

import json
from typing import Any

from tarveri.config import now_formatted
from tarveri.db.base import BaseRepoMixin


def _row_to_mass_action(row: Any) -> dict[str, Any]:
    """Maps a pending_mass_actions row (standard column order) to a dict with decoded user_ids."""
    try:
        uids = json.loads(row[3])
    except Exception:
        uids = []
    return {
        "action_id": row[0],
        "guild_id": row[1],
        "action_type": row[2],
        "user_ids": uids,
        "reason": row[4],
        "created_at": row[5],
        "status": row[6],
        "decided_by_id": row[7],
        "decided_at": row[8],
    }


class MassActionRepoMixin(BaseRepoMixin):
    async def create_pending_mass_action(
        self,
        action_id: str,
        guild_id: int,
        action_type: str,
        user_ids: list[int],
        reason: str,
    ) -> bool:
        """Stages a mass action requiring explicit administrator approval before execution."""
        if not self._conn:
            raise RuntimeError("Database connection is not open.")
        ts = now_formatted()
        user_ids_json = json.dumps(user_ids)
        try:
            async with self.transaction() as conn:
                await conn.execute(
                    """INSERT INTO pending_mass_actions (
                        action_id, guild_id, action_type, user_ids_json, reason, created_at, status
                    ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING')""",
                    (action_id, int(guild_id), action_type, user_ids_json, reason, ts),
                )
            return True
        except Exception:
            return False

    async def get_pending_mass_action(self, action_id: str) -> dict[str, Any] | None:
        """Retrieves a staged mass action by its unique identifier."""
        if not self._conn:
            raise RuntimeError("Database connection is not open.")
        cursor = await self._conn.execute(
            """SELECT action_id, guild_id, action_type, user_ids_json, reason, created_at, status, decided_by_id, decided_at
               FROM pending_mass_actions WHERE action_id = ?""",
            (action_id,),
        )
        row = await cursor.fetchone()
        return _row_to_mass_action(row) if row else None

    async def get_active_pending_mass_action_for_guild(
        self,
        guild_id: int,
        action_type: str | None = "EMAIL_POLICY_REVOCATION",
    ) -> dict[str, Any] | None:
        """Checks if there is an active PENDING mass action of the given type (any type when None) for a guild."""
        if not self._conn:
            raise RuntimeError("Database connection is not open.")
        cursor = await self._conn.execute(
            """SELECT action_id, guild_id, action_type, user_ids_json, reason, created_at, status, decided_by_id, decided_at
               FROM pending_mass_actions
               WHERE guild_id = ? AND (? IS NULL OR action_type = ?) AND status = 'PENDING'
               ORDER BY created_at DESC LIMIT 1""",
            (int(guild_id), action_type, action_type),
        )
        row = await cursor.fetchone()
        return _row_to_mass_action(row) if row else None

    async def update_pending_mass_action_status(
        self,
        action_id: str,
        status: str,
        decided_by_id: int | None = None,
    ) -> bool:
        """Atomically decides a PENDING mass action (APPROVED, REJECTED, EXPIRED); False if already decided."""
        if not self._conn:
            raise RuntimeError("Database connection is not open.")
        ts = now_formatted()
        async with self.transaction() as conn:
            cursor = await conn.execute(
                """UPDATE pending_mass_actions
                   SET status = ?, decided_by_id = ?, decided_at = ?
                   WHERE action_id = ? AND status = 'PENDING'""",
                (status, decided_by_id, ts, action_id),
            )
            return cursor.rowcount > 0

    async def list_pending_mass_actions(
        self,
        guild_id: int | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Lists pending mass actions, optionally filtered by guild and/or status."""
        if not self._conn:
            raise RuntimeError("Database connection is not open.")

        conditions = []
        params: list[Any] = []

        if guild_id is not None:
            conditions.append("guild_id = ?")
            params.append(int(guild_id))

        if status is not None:
            conditions.append("status = ?")
            params.append(status)

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        query = f"""SELECT action_id, guild_id, action_type, user_ids_json, reason, created_at, status, decided_by_id, decided_at
                    FROM pending_mass_actions
                    {where_clause}
                    ORDER BY created_at DESC LIMIT ?"""
        params.append(limit)

        cursor = await self._conn.execute(query, tuple(params))
        return [_row_to_mass_action(row) for row in await cursor.fetchall()]

    async def record_bounced_email(
        self,
        email_hash: str,
        email_encrypted: str | None = None,
        bounce_code: int | None = None,
        bounce_reason: str | None = None,
    ) -> None:
        """Records or updates a bounced email address."""
        ts = now_formatted()
        async with self.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO bounced_emails (email_hash, email_encrypted, bounce_code, bounce_reason, detected_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(email_hash) DO UPDATE SET
                    email_encrypted = COALESCE(excluded.email_encrypted, bounced_emails.email_encrypted),
                    bounce_code = COALESCE(excluded.bounce_code, bounced_emails.bounce_code),
                    bounce_reason = COALESCE(excluded.bounce_reason, bounced_emails.bounce_reason),
                    detected_at = excluded.detected_at;
                """,
                (email_hash, email_encrypted, bounce_code, bounce_reason, ts),
            )

    async def is_email_bounced(self, email_hash: str) -> bool:
        """Checks if an email hash is recorded as bounced."""
        if not self._conn:
            raise RuntimeError("Database connection is not open.")
        cursor = await self._conn.execute(
            "SELECT 1 FROM bounced_emails WHERE email_hash = ? LIMIT 1;",
            (email_hash,),
        )
        return (await cursor.fetchone()) is not None
