"""Pytest fixtures.

Per tech.md, integration tests use a REAL PostgreSQL database via testcontainers
(never SQLite). The `db` fixture spins up a Postgres container for the test
session and provides a clean session per test. The `client` fixture provides a
FastAPI TestClient wired to the test database with a fake PaymentProvider.

Model metadata is created directly from SQLAlchemy's Base.metadata here so the
harness works before/independently of Alembic; the Alembic migration itself is
verified separately in task 2.
"""

from __future__ import annotations

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from hypothesis import settings as hypothesis_settings
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from testcontainers.postgres import PostgresContainer

from app.core.db import Base, get_db
from app.core.ratelimit import limiter
from app.main import create_app

# Import all models so Base.metadata is fully populated (task 2 adds them).
try:  # pragma: no cover - models land in task 2
    import app.models  # noqa: F401
except Exception:  # pragma: no cover
    pass

# Property tests here talk to a real PostgreSQL, so one example's duration
# depends on the machine (a shared Codespace is slow), not on the code. Turn
# Hypothesis's per-example 200 ms deadline off; every example and assertion
# still runs. Per-test @settings (max_examples, health checks) keep applying.
hypothesis_settings.register_profile("db", deadline=None)
hypothesis_settings.load_profile("db")


@pytest.fixture(scope="session")
def pg_engine() -> Generator[Engine, None, None]:
    """Start one PostgreSQL container for the whole test session."""
    with PostgresContainer("postgres:16-alpine") as pg:
        url = pg.get_connection_url().replace("psycopg2", "psycopg")
        engine = create_engine(url, future=True)
        Base.metadata.create_all(engine)
        yield engine
        engine.dispose()


@pytest.fixture
def db(pg_engine: Engine) -> Generator[Session, None, None]:
    """Provide a clean session per test (truncate all tables between tests)."""
    maker = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False, future=True)
    session = maker()
    try:
        yield session
    finally:
        session.rollback()
        # Clean every table so tests are isolated.
        for table in reversed(Base.metadata.sorted_tables):
            session.execute(table.delete())
        session.commit()
        session.close()


@pytest.fixture(autouse=True)
def reset_rate_limiter() -> Generator[None, None, None]:
    """Clear slowapi's in-memory counters before each test.

    The ``limiter`` is a module-level singleton with in-process storage, so its
    per-key counters otherwise leak across tests in the same session. Once the
    cumulative number of logins (or public booking posts) exceeds a route's
    limit, later tests get spurious 429s (and the follow-up admin calls get 401
    because no auth cookie was set). Resetting between tests keeps each test's
    rate-limit budget independent.
    """
    try:
        limiter.reset()
    except Exception:  # pragma: no cover - storage may not support reset
        pass
    yield


@pytest.fixture(autouse=True)
def no_ambient_payment_accounts(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Keep every test on the built-in manual account unless it opts in.

    The payment configuration is read from ``.env`` and the environment, so a
    developer who has gateway keys set (for example in a Codespace) would
    otherwise turn customer bookings into online ones and break unrelated tests.
    Tests that need a gateway account build their own configuration.
    """
    from app.core import payment_config

    monkeypatch.setattr(payment_config, "_environment", lambda: {})
    payment_config.get_payment_config.cache_clear()
    yield
    payment_config.get_payment_config.cache_clear()


@pytest.fixture(autouse=True)
def no_ambient_meta_token(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Keep server events off unless a test sets a token itself.

    A developer may have META_CAPI_ACCESS_TOKEN in their .env; tests must never
    depend on it (or send anything with it).
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "META_CAPI_ACCESS_TOKEN", "")
    yield


@pytest.fixture
def client(db: Session) -> Generator[TestClient, None, None]:
    """FastAPI TestClient using the test DB session.

    The auth cookie is forced to a non-Secure, SameSite=Lax policy for the test
    app. The ambient environment (e.g. a GitHub Codespace) may set
    COOKIE_SECURE=true / COOKIE_SAMESITE=none for cross-subdomain production,
    but TestClient speaks plain ``http://testserver``, so a Secure cookie set at
    login would never be sent back on the following request (login returns 200
    yet the next admin call gets 401). Pinning the policy keeps auth flows
    deterministic across environments without touching production behavior.
    """
    from app.core.config import settings

    original_secure = settings.COOKIE_SECURE
    original_samesite = settings.COOKIE_SAMESITE
    original_cors = settings.CORS_ALLOWED_ORIGINS
    settings.COOKIE_SECURE = False
    settings.COOKIE_SAMESITE = "lax"
    # Pin the CORS allowlist so the Origin-check on write requests is
    # deterministic. Tests send Origin: http://localhost:5173, but the ambient
    # CORS_ALLOWED_ORIGINS env var (e.g. in a Codespace) may not include it,
    # which would make every write request 403 ORIGIN_NOT_ALLOWED.
    settings.CORS_ALLOWED_ORIGINS = "http://localhost:5173,http://localhost:4321"

    app = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.clear()
        settings.COOKIE_SECURE = original_secure
        settings.COOKIE_SAMESITE = original_samesite
        settings.CORS_ALLOWED_ORIGINS = original_cors
