"""Build an explicitly configured application for tests that control startup themselves."""

from config import Settings
from database import MongoStore
from main import Runtime, create_app


def make_test_app():
    settings = Settings.from_env()
    runtime = Runtime(settings, MongoStore(settings.mongo))
    runtime.mongo.readiness.m01 = "ready"
    runtime.mongo.readiness.m03 = "ready"
    return create_app(runtime=runtime)


def mock_document_registry():
    """Isolate persistence in unit tests that already stub chunk writes."""
    from unittest.mock import AsyncMock, MagicMock

    return MagicMock(
        name="document_registry",
        create_index=AsyncMock(),
        insert_one=AsyncMock(),
        find_one=AsyncMock(return_value=None),
        distinct=AsyncMock(return_value=[]),
        update_one=AsyncMock(return_value=MagicMock(matched_count=1)),
    )
