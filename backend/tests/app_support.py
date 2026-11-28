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
