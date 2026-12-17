from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from app.db.database import Database


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def tmp_db(tmp_path: Path) -> Database:
    from app.db.database import Database

    db = Database(tmp_path / "workbench.db")
    db.init_schema()
    return db
