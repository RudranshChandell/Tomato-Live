"""Tests for raw-body HMAC-SHA256 payment webhook verification and replay deduplication."""

import asyncio
import json
import time
from uuid import UUID, uuid4

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import order_events_channel
from app.models.entities import Order, OrderEvent, OrderStatus, PaymentStatus
from app.services.payment_service import compute_webhook_signature
from tests.conftest import assert_error_envelope


async def _create_placed_order(client: AsyncClient) -> tuple[str, dict, dict]:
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
    data = actors.json()
    customer = data["customers"][0]
    restaurant = data["restaurants"][0]

    order_resp = await client.post(
        "/api/orders",
        headers={
            "Authorization": f"Bearer {customer['token']}",
            "Idempotency-Key": f"pay-{uuid4().hex}",
        },
        json={"restaurant_id": restaurant["id"], "total": 149.5},
    )
    assert order_resp.status_code == 201
    return order_resp.json()["id"], customer, restaurant


async def test_webhook_signature_validation_and_staleness(client: AsyncClient) -> None:
    order_id, _customer, _restaurant = await _create_placed_order(client)
    body = json.dumps(
        {
            "id": f"evt_{uuid4().hex}",
            "type": "payment.succeeded",
            "data": {"object": {"order_id": order_id}},
        }
    ).encode("utf-8")

    # Missing signature header -> 401 INVALID_SIGNATURE
    missing = await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json"},
    )
    assert_error_envelope(missing, 401, "INVALID_SIGNATURE")

    # Malformed signature header -> 401 INVALID_SIGNATURE
    malformed = await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": "bad-header"},
    )
    assert_error_envelope(malformed, 401, "INVALID_SIGNATURE")

    # Stale timestamp (>300s old) -> 401 STALE_WEBHOOK_TIMESTAMP
    stale_ts = int(time.time()) - 600
    stale_sig = compute_webhook_signature(body, timestamp=stale_ts)
    stale = await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": stale_sig},
    )
    assert_error_envelope(stale, 401, "STALE_WEBHOOK_TIMESTAMP")

    # Wrong HMAC secret -> 401 INVALID_SIGNATURE
    now_ts = int(time.time())
    wrong_sig = compute_webhook_signature(body, timestamp=now_ts, secret="wrong_secret")
    bad_hmac = await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": wrong_sig},
    )
    assert_error_envelope(bad_hmac, 401, "INVALID_SIGNATURE")

    # Tampered raw body (whitespace difference invalidates HMAC) -> 401 INVALID_SIGNATURE
    valid_sig = compute_webhook_signature(body, timestamp=now_ts)
    tampered = await client.post(
        "/api/payments/webhook",
        content=body + b" ",
        headers={"Content-Type": "application/json", "X-Signature": valid_sig},
    )
    assert_error_envelope(tampered, 401, "INVALID_SIGNATURE")


async def test_webhook_accepts_order_publishes_event_and_deduplicates_replay(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client,
) -> None:
    order_id, _customer, _restaurant = await _create_placed_order(client)
    event_id = f"evt_{uuid4().hex}"
    body = json.dumps(
        {
            "id": event_id,
            "type": "payment.succeeded",
            "data": {"object": {"order_id": order_id}},
        }
    ).encode("utf-8")
    sig = compute_webhook_signature(body, timestamp=int(time.time()))

    pubsub = redis_client.pubsub()
    await pubsub.subscribe(order_events_channel(order_id))
    # Drain initial subscribe acknowledgement message
    await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)

    try:
        resp = await client.post(
            "/api/payments/webhook",
            content=body,
            headers={"Content-Type": "application/json", "X-Signature": sig},
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "processed"
        assert resp.json()["order_status"] == "ACCEPTED"

        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=2.0)
        assert msg is not None
        event_payload = json.loads(msg["data"])
        assert event_payload["event"] == "status_update"
        assert event_payload["from_status"] == "PLACED"
        assert event_payload["to_status"] == "ACCEPTED"

        # Replay exact same event_id -> 200 already_processed with zero extra side effects
        replay = await client.post(
            "/api/payments/webhook",
            content=body,
            headers={"Content-Type": "application/json", "X-Signature": sig},
        )
        assert replay.status_code == 200
        assert replay.json()["status"] == "already_processed"
    finally:
        await pubsub.unsubscribe(order_events_channel(order_id))
        await pubsub.aclose()

    order_row = await db_session.get(Order, UUID(order_id))
    assert order_row is not None
    assert order_row.status == OrderStatus.ACCEPTED
    assert order_row.payment_status == PaymentStatus.SUCCEEDED

    events = (
        await db_session.execute(
            select(OrderEvent).where(
                OrderEvent.order_id == UUID(order_id),
                OrderEvent.to_status == "ACCEPTED",
            )
        )
    ).scalars().all()
    assert len(events) == 1


async def test_webhook_concurrent_replay_is_exactly_once(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    order_id, _customer, _restaurant = await _create_placed_order(client)
    event_id = f"evt_race_{uuid4().hex}"
    body = json.dumps(
        {
            "id": event_id,
            "type": "payment.succeeded",
            "data": {"object": {"order_id": order_id}},
        }
    ).encode("utf-8")
    sig = compute_webhook_signature(body, timestamp=int(time.time()))
    headers = {"Content-Type": "application/json", "X-Signature": sig}

    responses = await asyncio.gather(
        *[client.post("/api/payments/webhook", content=body, headers=headers) for _ in range(10)]
    )
    assert all(r.status_code == 200 for r in responses)
    statuses = [r.json()["status"] for r in responses]
    assert statuses.count("processed") == 1
    assert statuses.count("already_processed") == 9

    events = (
        await db_session.execute(
            select(OrderEvent).where(
                OrderEvent.order_id == UUID(order_id),
                OrderEvent.to_status == "ACCEPTED",
            )
        )
    ).scalars().all()
    assert len(events) == 1
