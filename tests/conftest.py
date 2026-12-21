"""Shared pytest fixtures for Tomato Live async integration tests."""

from collections.abc import AsyncGenerator
import os

from httpx import ASGITransport, AsyncClient
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory, dispose_engine
from app.core.redis import close_redis, init_redis
from app.main import app


@pytest_asyncio.fixture(scope="session")
async def redis_client():
    """Initialize Redis once per test session and close cleanly afterward."""
    client = await init_redis(os.getenv("REDIS_URL"))
    try:
        yield client
    finally:
        await close_redis()
        await dispose_engine()


@pytest_asyncio.fixture()
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """Provide a fresh async SQLAlchemy session for test assertions and setup."""
    async with async_session_factory() as session:
        try:
            yield session
        finally:
            await session.rollback()


@pytest_asyncio.fixture()
async def client(redis_client) -> AsyncGenerator[AsyncClient, None]:
    """Async HTTPX client mounted directly against the FastAPI ASGI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client


def assert_error_envelope(response, expected_status: int, expected_code: str) -> dict:
    """Assert that an HTTP response strictly follows the unified error contract."""
    assert response.status_code == expected_status, (
        f"Expected status {expected_status}, got {response.status_code}: {response.text}"
    )
    body = response.json()
    assert "error" in body, f"Missing 'error' wrapper: {body}"
    err = body["error"]
    assert err["code"] == expected_code, f"Expected code {expected_code}, got {err}"
    assert isinstance(err["message"], str) and err["message"]
    assert isinstance(err["details"], dict)
    return err
