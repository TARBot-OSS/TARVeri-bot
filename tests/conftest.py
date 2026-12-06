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
