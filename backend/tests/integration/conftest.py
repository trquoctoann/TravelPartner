from __future__ import annotations

import os

import pytest

DEFAULT_LOCAL_APP_DB_URL = (
    "postgresql+psycopg://tp_app:tp_app_local_dev@127.0.0.1:5432/travel_partner"
)
DEFAULT_LOCAL_MIGRATOR_DB_URL = (
    "postgresql+psycopg://tp_migrator:tp_migrator_local_dev@127.0.0.1:5432/travel_partner"
)


@pytest.fixture(scope="session")
def app_db_url() -> str:
    return os.environ.get("TP_TEST_DATABASE_URL", DEFAULT_LOCAL_APP_DB_URL)


@pytest.fixture(scope="session")
def migrator_db_url() -> str:
    return os.environ.get("TP_TEST_MIGRATOR_URL", DEFAULT_LOCAL_MIGRATOR_DB_URL)
