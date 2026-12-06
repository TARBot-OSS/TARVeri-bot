from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from tarveri.database import Database


@pytest.fixture
async def db(tmp_path):
    """Connected throwaway database; closed even when the test fails."""
    database = Database(str(tmp_path / "test.db"))
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


def make_interaction(guild=None, user=None):
    """Interaction mock with awaitable defer and followup.send."""
    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = guild
    interaction.user = user
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


def make_role(name, position=0):
    """Role mock with a name and position."""
    role = MagicMock(spec=discord.Role)
    role.name = name
    role.position = position
    return role
