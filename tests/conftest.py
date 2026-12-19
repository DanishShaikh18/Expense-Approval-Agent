from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from backend.database.engine import database


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[sa.Engine]:
    engine = database(tmp_path / "test.sqlite")
    try:
        with engine.connect() as conn:
            cfg = Config("alembic.ini", attributes={"connection": conn})
            command.upgrade(cfg, "head")
        yield engine
    finally:
        engine.dispose()
