"""Tests for read-only operational metrics endpoint GET /api/admin/metrics."""

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token
from app.models.entities import (
    AssignmentStatus,
    DispatchOffer,
    OfferStatus,
    OrderAssignment,
)
from tests.conftest import assert_error_envelope

EXPECTED_STATUS_KEYS = {
    "PLACED",
    "ACCEPTED",
    "READY",
    "PICKED_UP",
    "DELIVERED",
    "CANCELLED",
}


async def test_admin_metrics_returns_expected_keys_and_accurate_counts(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    baseline_resp = await client.get("/api/admin/metrics")
    assert baseline_resp.status_code == 200, baseline_resp.text
    baseline = baseline_resp.json()

    assert set(baseline.keys()) == {
        "orders_by_status",
        "riders_online",
        "pending_offers",
        "active_assignments",
        "timestamp",
    }
    assert set(baseline["orders_by_status"].keys()) == EXPECTED_STATUS_KEYS
    assert all(isinstance(v, int) and v >= 0 for v in baseline["orders_by_status"].values())
    assert isinstance(baseline["riders_online"], int) and baseline["riders_online"] >= 0
    assert isinstance(baseline["pending_offers"], int) and baseline["pending_offers"] >= 0
    assert isinstance(baseline["active_assignments"], int) and baseline["active_assignments"] >= 0
    # Ensure timestamp is a valid ISO 8601 UTC string.
    parsed_ts = datetime.fromisoformat(baseline["timestamp"])
    assert parsed_ts.tzinfo is not None

    # Seed 1 online rider, 1 restaurant, 1 customer and create 1 PLACED order.
    actors = await client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 2,
        },
    )
    assert actors.status_code == 200
    rider = actors.json()["riders"][0]
    restaurant = actors.json()["restaurants"][0]
    customer = actors.json()["customers"][0]

    order_resp = await client.post(
        "/api/orders",
        headers={
            "Authorization": f"Bearer {customer['token']}",
            "Idempotency-Key": f"metrics-{uuid4().hex}",
        },
        json={"restaurant_id": restaurant["id"], "total": 110.0},
    )
    assert order_resp.status_code == 201
    order_uuid = UUID(order_resp.json()["id"])

    # Insert one unexpired PENDING offer to verify pending_offers increments accurately.
    pending_offer = DispatchOffer(
        id=uuid4(),
        order_id=order_uuid,
        rider_id=UUID(rider["id"]),
        status=OfferStatus.PENDING,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=60),
    )
    db_session.add(pending_offer)
    await db_session.commit()

    # Create a second order with an ACTIVE assignment to verify active_assignments increments.
    order_resp_2 = await client.post(
        "/api/orders",
        headers={
            "Authorization": f"Bearer {customer['token']}",
            "Idempotency-Key": f"metrics-assign-{uuid4().hex}",
        },
        json={"restaurant_id": restaurant["id"], "total": 75.0},
    )
    assert order_resp_2.status_code == 201
    order_uuid_2 = UUID(order_resp_2.json()["id"])

    accepted_offer = DispatchOffer(
        id=uuid4(),
        order_id=order_uuid_2,
        rider_id=UUID(rider["id"]),
        status=OfferStatus.ACCEPTED,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=60),
        responded_at=datetime.now(timezone.utc),
    )
    db_session.add(accepted_offer)
    await db_session.flush()
    db_session.add(
        OrderAssignment(
            id=uuid4(),
            order_id=order_uuid_2,
            rider_id=UUID(rider["id"]),
            offer_id=accepted_offer.id,
            status=AssignmentStatus.ACTIVE,
        )
    )
    await db_session.commit()

    after_resp = await client.get("/api/admin/metrics")
    assert after_resp.status_code == 200, after_resp.text
    after = after_resp.json()

    assert after["orders_by_status"]["PLACED"] >= baseline["orders_by_status"]["PLACED"] + 2
    assert after["riders_online"] >= baseline["riders_online"] + 1
    assert after["pending_offers"] >= baseline["pending_offers"] + 1
    assert after["active_assignments"] >= baseline["active_assignments"] + 1


async def test_admin_metrics_auth_enforced_when_eval_hooks_disabled(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "ENABLE_EVAL_HOOKS", False)

    unauth = await client.get("/api/admin/metrics")
    assert_error_envelope(unauth, 401, "UNAUTHORIZED")

    cust_token = create_access_token(subject=uuid4(), role="customer")
    forbidden = await client.get(
        "/api/admin/metrics",
        headers={"Authorization": f"Bearer {cust_token}"},
    )
    assert_error_envelope(forbidden, 403, "FORBIDDEN")

    admin_token = create_access_token(subject=uuid4(), role="admin")
    allowed = await client.get(
        "/api/admin/metrics",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert allowed.status_code == 200, allowed.text
    assert set(allowed.json().keys()) == {
        "orders_by_status",
        "riders_online",
        "pending_offers",
        "active_assignments",
        "timestamp",
    }
