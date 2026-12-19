"""Offline unit tests or real PostgreSQL 16 / Redis acceptance tests.

Set both DATABASE_URL and REDIS_URL to dedicated, disposable test services.
Run alembic upgrade head before pytest in integration mode.
"""
from __future__ import annotations

import os
import time
from collections.abc import Iterator

import pytest
import redis
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.db import Base, get_db
from app.main import create_app
from app.models import ListeningProgress
from app.rate_limit import InMemoryRateLimiter, RedisRateLimiter


class FakeClock:
    def __init__(self, real: bool = False) -> None:
        self.value = 1_000.0
        self.real = real

    def now(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        if self.real:
            time.sleep(seconds)
        else:
            self.value += seconds


@pytest.fixture(scope="session")
def integration_mode() -> bool:
    database_url = os.getenv("DATABASE_URL")
    redis_url = os.getenv("REDIS_URL")
    if not database_url and not redis_url:
        return False
    if not database_url or not redis_url:
        pytest.fail("Set both DATABASE_URL and REDIS_URL for integration tests")
    url = make_url(database_url)
    if url.get_backend_name() != "postgresql" or not (url.database or "").endswith("_test"):
        pytest.fail("Use a dedicated PostgreSQL database with a name ending in _test")
    if settings.rate_limit_seconds != 10:
        pytest.fail("Acceptance tests require PROGRESS_RATE_LIMIT_SECONDS=10")
    return True


@pytest.fixture(scope="session")
def integration_engine(integration_mode):
    if not integration_mode:
        yield None
        return
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            version = conn.execute(text("SHOW server_version_num")).scalar_one()
            assert int(version) // 10000 == 16, f"PostgreSQL 16 required, got {version}"
            revision = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            assert revision == "0001_listening_progress", "Run alembic upgrade head first"
            assert conn.execute(text("SELECT count(*) FROM listening_progress")).scalar_one() == 0, "Use an empty dedicated test database"
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def redis_service(integration_mode):
    if not integration_mode:
        yield None
        return
    connection = redis.Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        assert connection.ping()
        assert connection.dbsize() == 0, "Use an empty dedicated Redis test database"
        yield connection
    finally:
        connection.close()


@pytest.fixture()
def clock(integration_mode) -> FakeClock:
    return FakeClock(real=integration_mode)


@pytest.fixture()
def db_factory(tmp_path, integration_engine) -> Iterator[sessionmaker[Session]]:
    engine = integration_engine
    if engine is None:
        engine = create_engine(
            f"sqlite+pysqlite:///{tmp_path/'test.db'}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        yield factory
    finally:
        if integration_engine is not None:
            # Only the dedicated, initially empty test database is modified.
            with engine.begin() as conn:
                conn.execute(delete(ListeningProgress))
        else:
            engine.dispose()


@pytest.fixture()
def sql_statements(db_factory):
    statements = []
    engine = db_factory.kw["bind"]

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


@pytest.fixture()
def client(db_factory, clock, integration_mode, redis_service) -> Iterator[TestClient]:
    if integration_mode:
        app = create_app()  # Exercise the actual configuration-driven RedisRateLimiter.
        assert isinstance(app.state.rate_limiter, RedisRateLimiter)
    else:
        app = create_app(rate_limiter=InMemoryRateLimiter(now=clock.now))

    def override_db() -> Iterator[Session]:
        with db_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        if redis_service is not None:
            # Dedicated test Redis: remove only this module's rate-limit keys.
            keys = list(redis_service.scan_iter("podcast:progress:rl:*"))
            if keys:
                redis_service.delete(*keys)


@pytest.fixture()
def member_headers() -> dict[str, str]:
    return {"X-User-Id": "user-001", "X-Org-Id": "org-001", "X-Site-Id": "site-001"}
