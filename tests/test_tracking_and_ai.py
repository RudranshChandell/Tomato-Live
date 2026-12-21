"""Tests for SSE live tracking streams, AI support tools, delay classifier, and LLM fallback."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import time
from uuid import UUID, uuid4

import httpx
from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.redis import (
    publish_order_event,
    rider_meta_key,
)
from app.models.entities import (
    DispatchOffer,
    OfferStatus,
    Order,
    OrderStatus,
    PaymentStatus,
)
from app.services.payment_service import compute_webhook_signature
from app.services.tracking_service import stream_order_tracking_events
from tests.conftest import assert_error_envelope

_USED_ANCHORS: set[tuple[float, float]] = set()


def _isolated_anchor() -> dict[str, float]:
    while True:
        token = uuid4().int
        lat = float((token % 80) - 40)
        lng = float(((token // 80) % 280) - 140)
        if (lat, lng) not in _USED_ANCHORS:
            _USED_ANCHORS.add((lat, lng))
            return {"lat": lat, "lng": lng}


async def _seed_order_bundle(
    client: AsyncClient,
    anchor: dict[str, float] | None = None,
    paid: bool = False,
) -> tuple[str, dict, dict, dict, dict]:
    area = anchor or _isolated_anchor()
    actors = await client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 2,
            "near": area,
            "rider_capacity": 2,
        },
    )
    assert actors.status_code == 200
    data = actors.json()
    customer = data["customers"][0]
    other_customer = data["customers"][1]
    restaurant = data["restaurants"][0]
    rider = data["riders"][0]

    created = await client.post(
        "/api/orders",
        headers={
            "Authorization": f"Bearer {customer['token']}",
            "Idempotency-Key": f"trk-{uuid4().hex}",
        },
        json={
            "restaurant_id": restaurant["id"],
            "total": 220.0,
            "dropoff_lat": area["lat"] + 0.015,
            "dropoff_lng": area["lng"] + 0.015,
        },
    )
    assert created.status_code == 201
    order_id = created.json()["id"]

    if paid:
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

    return order_id, customer, other_customer, restaurant, rider


async def test_sse_auth_and_authorization(client: AsyncClient) -> None:
    order_id, _customer, other_customer, _restaurant, _rider = await _seed_order_bundle(client)

    missing = await client.get(f"/api/orders/{order_id}/track")
    assert_error_envelope(missing, 401, "UNAUTHORIZED")

    invalid = await client.get(f"/api/orders/{order_id}/track?token=bad.jwt.token")
    assert_error_envelope(invalid, 401, "UNAUTHORIZED")

    forbidden = await client.get(f"/api/orders/{order_id}/track?token={other_customer['token']}")
    assert_error_envelope(forbidden, 403, "FORBIDDEN")


async def test_sse_initial_snapshot_live_pubsub_and_heartbeat(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client,
) -> None:
    anchor = _isolated_anchor()
    order_id, _customer, _other, _restaurant, rider = await _seed_order_bundle(
        client,
        anchor=anchor,
        paid=True,
    )
    order_uuid = UUID(order_id)
    order = await db_session.get(Order, order_uuid)
    assert order is not None
    order.assigned_rider_id = UUID(rider["id"])
    order.status = OrderStatus.PICKED_UP
    await db_session.commit()

    await redis_client.hset(
        rider_meta_key(rider["id"]),
        mapping={
            "lat": str(anchor["lat"] + 0.005),
            "lng": str(anchor["lng"] + 0.005),
            "speed_kmh": "24.0",
            "heading": "45.0",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    )

    disconnected = False

    async def _is_disconnected() -> bool:
        return disconnected

    gen = stream_order_tracking_events(
        order=order,
        redis_client=redis_client,
        is_disconnected=_is_disconnected,
        heartbeat_interval_seconds=0.35,
        poll_slice_seconds=0.1,
    )

    try:
        # 1. Initial snapshot frame emitted immediately with live rider coordinates & dynamic ETA.
        first_frame = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        assert first_frame.startswith("event: initial_snapshot\ndata: ")
        snapshot = json.loads(first_frame.split("data: ", 1)[1].strip())
        assert snapshot["order_id"] == order_id
        assert snapshot["status"] == "PICKED_UP"
        assert snapshot["rider_location"] is not None
        assert isinstance(snapshot["eta_seconds"], int) and snapshot["eta_seconds"] > 0

        # 2. Live Redis Pub/Sub event streams immediately.
        await publish_order_event(
            redis_client,
            order_id,
            {
                "event": "location_update",
                "order_id": order_id,
                "rider_id": rider["id"],
                "lat": anchor["lat"] + 0.008,
                "lng": anchor["lng"] + 0.008,
                "eta_seconds": 180,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )
        live_frame = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        assert live_frame.startswith("event: location_update\ndata: ")
        live_data = json.loads(live_frame.split("data: ", 1)[1].strip())
        assert live_data["eta_seconds"] == 180

        # 3. Idle heartbeat emitted when quiet past heartbeat interval.
        heartbeat_frame = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        assert heartbeat_frame == ": heartbeat\n\n"
    finally:
        disconnected = True
        await gen.aclose()


async def test_ai_support_all_delay_classifications_deterministic(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    anchor = _isolated_anchor()
    order_id, customer, other_customer, _restaurant, rider = await _seed_order_bundle(
        client,
        anchor=anchor,
        paid=False,
    )
    headers = {"Authorization": f"Bearer {customer['token']}"}
    order = await db_session.get(Order, UUID(order_id))
    assert order is not None

    # Cross-customer access must be rejected.
    denied = await client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {other_customer['token']}"},
        json={"order_id": order_id, "question": "Where is my order?"},
    )
    assert_error_envelope(denied, 403, "FORBIDDEN")

    async def _ask_and_assert(expected_reason: str) -> dict:
        resp = await client.post(
            "/api/support/ask",
            headers=headers,
            json={"order_id": order_id, "question": "Why is my order delayed?"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert set(body.keys()) == {
            "answer",
            "order_status",
            "delay_reason",
            "delay_minutes",
            "eta_seconds",
            "tools_called",
            "grounded",
        }
        assert body["grounded"] is True
        assert body["delay_reason"] == expected_reason
        assert set(body["tools_called"]) >= {
            "get_order",
            "get_order_events",
            "get_rider_location",
            "classify_delay",
        }
        return body

    # 1. PAYMENT_PENDING
    await _ask_and_assert("PAYMENT_PENDING")

    # 2. ON_TRACK (fresh ACCEPTED)
    order.payment_status = PaymentStatus.SUCCEEDED
    order.status = OrderStatus.ACCEPTED
    order.created_at = datetime.now(timezone.utc) - timedelta(minutes=3)
    await db_session.commit()
    await _ask_and_assert("ON_TRACK")

    # 3. RESTAURANT_SLOW (ACCEPTED > 15m)
    order.created_at = datetime.now(timezone.utc) - timedelta(minutes=25)
    await db_session.commit()
    slow = await _ask_and_assert("RESTAURANT_SLOW")
    assert slow["delay_minutes"] >= 9

    # 4. NO_RIDER_AVAILABLE (READY, unassigned, no expired offers)
    order.status = OrderStatus.READY
    order.assigned_rider_id = None
    order.ready_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    await db_session.commit()
    await _ask_and_assert("NO_RIDER_AVAILABLE")

    # 5. OFFER_TIMEOUTS (READY, unassigned, >=1 expired offer)
    db_session.add(
        DispatchOffer(
            id=uuid4(),
            order_id=order.id,
            rider_id=UUID(rider["id"]),
            status=OfferStatus.EXPIRED,
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=2),
            responded_at=datetime.now(timezone.utc) - timedelta(minutes=2),
        )
    )
    await db_session.commit()
    await _ask_and_assert("OFFER_TIMEOUTS")

    # 6. RIDER_FAR (rider > 5 km away)
    order.assigned_rider_id = UUID(rider["id"])
    order.status = OrderStatus.PICKED_UP
    await db_session.commit()
    await redis_client.hset(
        rider_meta_key(rider["id"]),
        mapping={
            "lat": str(anchor["lat"] + 0.12),  # ~13 km away
            "lng": str(anchor["lng"]),
            "speed_kmh": "20.0",
            "heading": "180.0",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    far = await _ask_and_assert("RIDER_FAR")
    assert far["eta_seconds"] is not None and far["eta_seconds"] > 1800

    # 7. DELIVERED
    order.status = OrderStatus.DELIVERED
    order.delivered_at = datetime.now(timezone.utc)
    await db_session.commit()
    await _ask_and_assert("DELIVERED")

    # 8. CANCELLED
    order.status = OrderStatus.CANCELLED
    await db_session.commit()
    await _ask_and_assert("CANCELLED")


async def test_ai_support_llm_timeout_falls_back_gracefully(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "LLM_API_KEY", "fake-key-triggers-timeout")
    order_id, customer, _other, _restaurant, _rider = await _seed_order_bundle(client, paid=False)

    original_post = httpx.AsyncClient.post

    async def _timeout_only_llm(self, url, *args, **kwargs):
        if "chat/completions" in str(url):
            raise httpx.TimeoutException("Simulated LLM timeout")
        return await original_post(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", _timeout_only_llm)

    resp = await client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {customer['token']}"},
        json={"order_id": order_id, "question": "Is my payment done?"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["grounded"] is True
    assert body["delay_reason"] == "PAYMENT_PENDING"
    assert "payment" in body["answer"].lower()
    assert set(body["tools_called"]) == {
        "get_order",
        "get_order_events",
        "get_rider_location",
        "classify_delay",
    }
