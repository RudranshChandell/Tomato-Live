"""Tests for JWT authentication, RBAC, eval actor seeding, and unified error envelopes."""

from uuid import uuid4

from httpx import AsyncClient
import pytest

from app.core.config import settings
from app.core.redis import RIDERS_GEO_KEY, RIDERS_ONLINE_KEY, rider_meta_key
from tests.conftest import assert_error_envelope


async def test_health_endpoint(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"]["postgres"] == "ok"
    assert body["checks"]["redis"] == "ok"


async def test_docs_available(client: AsyncClient) -> None:
    response = await client.get("/docs")
    assert response.status_code == 200
    assert "swagger" in response.text.lower() or "openapi" in response.text.lower()


async def test_register_login_and_me_flow(client: AsyncClient) -> None:
    email = f"cust-{uuid4().hex[:10]}@example.com"
    password = "StrongPassword123!"

    reg = await client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "role": "customer"},
    )
    assert reg.status_code == 201
    reg_body = reg.json()
    assert reg_body["token_type"] == "bearer"
    assert reg_body["user"]["email"] == email
    assert reg_body["user"]["role"] == "customer"

    # Duplicate email returns unified 409 CONFLICT
    dup = await client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "role": "customer"},
    )
    assert_error_envelope(dup, 409, "CONFLICT")

    # Wrong password returns unified 401 UNAUTHORIZED
    bad_login = await client.post(
        "/api/auth/login",
        json={"email": email, "password": "WrongPassword!"},
    )
    assert_error_envelope(bad_login, 401, "UNAUTHORIZED")

    login = await client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]

    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == email


async def test_unified_error_envelopes(client: AsyncClient) -> None:
    # Missing Bearer token
    unauth = await client.get("/api/auth/me")
    assert_error_envelope(unauth, 401, "UNAUTHORIZED")

    # Invalid JWT
    bad_token = await client.get(
        "/api/auth/me",
        headers={"Authorization": "Bearer not-a-valid-jwt"},
    )
    assert_error_envelope(bad_token, 401, "UNAUTHORIZED")

    # Non-existent route
    not_found = await client.get("/api/does-not-exist")
    assert_error_envelope(not_found, 404, "NOT_FOUND")

    # Validation failure
    invalid_body = await client.post(
        "/api/auth/register",
        json={"email": "not-an-email", "password": "123"},
    )
    assert_error_envelope(invalid_body, 422, "VALIDATION_ERROR")


async def test_eval_actors_seeding_and_redis_registration(
    client: AsyncClient,
    redis_client,
) -> None:
    response = await client.post(
        "/api/eval/actors",
        json={
            "riders": 3,
            "restaurants": 2,
            "customers": 2,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 2,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["riders"]) == 3
    assert len(body["restaurants"]) == 2
    assert len(body["customers"]) == 2

    for rider in body["riders"]:
        assert set(rider.keys()) == {"id", "token", "capacity"}
        assert rider["capacity"] == 2
        assert await redis_client.sismember(RIDERS_ONLINE_KEY, rider["id"])
        pos = await redis_client.geopos(RIDERS_GEO_KEY, rider["id"])
        assert pos and pos[0] is not None
        meta = await redis_client.hgetall(rider_meta_key(rider["id"]))
        assert "lat" in meta and "lng" in meta

    for restaurant in body["restaurants"]:
        assert set(restaurant.keys()) == {"id", "token"}
    for customer in body["customers"]:
        assert set(customer.keys()) == {"id", "token"}

    # Rider role is forbidden from creating orders
    rider_token = body["riders"][0]["token"]
    rest_id = body["restaurants"][0]["id"]
    forbidden = await client.post(
        "/api/orders",
        headers={
            "Authorization": f"Bearer {rider_token}",
            "Idempotency-Key": f"idem-{uuid4().hex}",
        },
        json={"restaurant_id": rest_id, "total": 100.0},
    )
    assert_error_envelope(forbidden, 403, "FORBIDDEN")


async def test_eval_actors_disabled_returns_404(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "ENABLE_EVAL_HOOKS", False)
    response = await client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 2,
        },
    )
    assert_error_envelope(response, 404, "NOT_FOUND")
