"""Tests for idempotent order creation and strict transactional state transitions."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import time
from uuid import UUID, uuid4

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import DISPATCH_QUEUE_KEY
from app.models.entities import (
    AssignmentStatus,
    DispatchOffer,
    OfferStatus,
    Order,
    OrderAssignment,
    OrderEvent,
    Rider,
)
from app.services.payment_service import compute_webhook_signature
from tests.conftest import assert_error_envelope


async def _seed_actors(client: AsyncClient) -> tuple[dict, dict, dict]:
    resp = await client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 2,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    return data["customers"][0], data["restaurants"][0], data["riders"][0]


async def test_order_idempotency_and_conflict(client: AsyncClient) -> None:
    customer, restaurant, _rider = await _seed_actors(client)
    auth_headers = {"Authorization": f"Bearer {customer['token']}"}

    # Missing Idempotency-Key -> 400
    missing = await client.post(
        "/api/orders",
        headers=auth_headers,
        json={"restaurant_id": restaurant["id"], "total": 250.0},
    )
    assert_error_envelope(missing, 400, "IDEMPOTENCY_KEY_MISSING")

    idem_key = f"idem-{uuid4().hex}"
    payload = {
        "restaurant_id": restaurant["id"],
        "items": [{"name": "Margherita", "price": 150, "quantity": 2}],
    }

    created = await client.post(
        "/api/orders",
        headers={**auth_headers, "Idempotency-Key": idem_key},
        json=payload,
    )
    assert created.status_code == 201
    order_body = created.json()
    assert order_body["status"] == "PLACED"
    assert order_body["total"] == 300.0
    order_id = order_body["id"]

    # Same key + same payload -> 200 replay with identical order ID
    replay = await client.post(
        "/api/orders",
        headers={**auth_headers, "Idempotency-Key": idem_key},
        json=payload,
    )
    assert replay.status_code == 200
    assert replay.json()["id"] == order_id

    # Same key + different payload -> 409 conflict
    conflict = await client.post(
        "/api/orders",
        headers={**auth_headers, "Idempotency-Key": idem_key},
        json={
            "restaurant_id": restaurant["id"],
            "items": [{"name": "Margherita", "price": 150, "quantity": 3}],
        },
    )
    assert_error_envelope(conflict, 409, "IDEMPOTENCY_KEY_CONFLICT")


async def test_concurrent_idempotent_order_creation(client: AsyncClient) -> None:
    customer, restaurant, _rider = await _seed_actors(client)
    idem_key = f"race-{uuid4().hex}"
    headers = {
        "Authorization": f"Bearer {customer['token']}",
        "Idempotency-Key": idem_key,
    }
    payload = {"restaurant_id": restaurant["id"], "total": 42.5}

    responses = await asyncio.gather(
        *[client.post("/api/orders", headers=headers, json=payload) for _ in range(10)]
    )
    status_codes = [r.status_code for r in responses]
    assert all(code in (200, 201) for code in status_codes)
    order_ids = {r.json()["id"] for r in responses}
    assert len(order_ids) == 1


async def test_strict_state_machine_and_capacity_release(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client,
) -> None:
    customer, restaurant, rider = await _seed_actors(client)

    created = await client.post(
        "/api/orders",
        headers={
            "Authorization": f"Bearer {customer['token']}",
            "Idempotency-Key": f"sm-{uuid4().hex}",
        },
        json={"restaurant_id": restaurant["id"], "total": 199.0},
    )
    assert created.status_code == 201
    order_id = created.json()["id"]
    order_uuid = UUID(order_id)

    # PLACED -> ACCEPTED via status endpoint is strictly forbidden (409 PAYMENT_REQUIRED)
    direct_accept = await client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {restaurant['token']}"},
        json={"status": "ACCEPTED"},
    )
    assert_error_envelope(direct_accept, 409, "PAYMENT_REQUIRED")

    # Accept order via the verified HMAC-SHA256 payment webhook
    pay_body = json.dumps(
        {
            "id": f"evt_{uuid4().hex}",
            "type": "payment.succeeded",
            "data": {"object": {"order_id": order_id}},
        }
    ).encode("utf-8")
    sig = compute_webhook_signature(pay_body, timestamp=int(time.time()))
    pay_resp = await client.post(
        "/api/payments/webhook",
        content=pay_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert pay_resp.status_code == 200

    # Customer cannot mark order READY -> 403
    cust_ready = await client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {customer['token']}"},
        json={"status": "READY"},
    )
    assert_error_envelope(cust_ready, 403, "FORBIDDEN")

    # Restaurant marks ACCEPTED -> READY and enqueues order into Redis dispatch:queue
    rest_ready = await client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {restaurant['token']}"},
        json={"status": "READY"},
    )
    assert rest_ready.status_code == 200
    assert rest_ready.json()["status"] == "READY"
    assert rest_ready.json()["ready_at"] is not None
    assert await redis_client.zscore(DISPATCH_QUEUE_KEY, order_id) is not None

    # Simulate rider assignment (atomic accept endpoint lands in M3)
    offer = DispatchOffer(
        id=uuid4(),
        order_id=order_uuid,
        rider_id=UUID(rider["id"]),
        status=OfferStatus.ACCEPTED,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        responded_at=datetime.now(timezone.utc),
    )
    db_session.add(offer)
    await db_session.flush()
    assignment = OrderAssignment(
        id=uuid4(),
        order_id=order_uuid,
        rider_id=UUID(rider["id"]),
        offer_id=offer.id,
        status=AssignmentStatus.ACTIVE,
    )
    db_session.add(assignment)
    order_row = await db_session.get(Order, order_uuid)
    rider_row = await db_session.get(Rider, UUID(rider["id"]))
    assert order_row is not None and rider_row is not None
    order_row.assigned_rider_id = rider_row.id
    rider_row.active_order_count = 1
    await db_session.commit()

    # Rider marks READY -> PICKED_UP
    picked_up = await client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rider['token']}"},
        json={"status": "PICKED_UP"},
    )
    assert picked_up.status_code == 200
    assert picked_up.json()["status"] == "PICKED_UP"
    assert picked_up.json()["picked_up_at"] is not None

    # Cancelling after PICKED_UP is strictly forbidden
    bad_cancel = await client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {customer['token']}"},
        json={"status": "CANCELLED"},
    )
    assert_error_envelope(bad_cancel, 409, "INVALID_STATE_TRANSITION")

    # Rider marks PICKED_UP -> DELIVERED; releases rider capacity & completes assignment
    delivered = await client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rider['token']}"},
        json={"status": "DELIVERED"},
    )
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "DELIVERED"
    assert delivered.json()["delivered_at"] is not None

    await db_session.refresh(rider_row)
    await db_session.refresh(assignment)
    assert rider_row.active_order_count == 0
    assert assignment.status == AssignmentStatus.COMPLETED

    events_result = await db_session.execute(
        select(OrderEvent).where(OrderEvent.order_id == order_uuid).order_by(OrderEvent.id)
    )
    statuses = [ev.to_status for ev in events_result.scalars().all()]
    assert statuses == ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED"]
