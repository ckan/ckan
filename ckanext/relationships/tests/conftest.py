from __future__ import annotations

from typing import Any
import pytest

import ckan.plugins as p
from ckan import types


@pytest.fixture
def clean_db(reset_db: types.FixtureResetDb, migrate_db_for: Any):
    reset_db()
    migrate_db_for("relationships", load_plugin=not p.plugin_loaded("relationships"))
