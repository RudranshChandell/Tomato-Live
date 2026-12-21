"""High-concurrency dispatch race tests, 300-order stress test, and timeout re-offer checks.

Each test seeds its actors inside a unique >85 km-isolated geographic cell so
concurrent runs and live background workers in the API container never cross-contaminate
candidate pools across tests or previous executions.
"""

import asyncio
from datetime import timedelta
import json
import time
from uuid import UUID, uuid4

from httpx import AsyncClient
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import async_session_factory
from app.core.redis import OFFERS_EXPIRATIONS_KEY
from app.models.entities import (
    AssignmentStatus,
    DispatchOffer,
    OfferStatus,
    OrderAssignment,
)
from app.services.dispatch_service import dispatch_single_order
from app.services.payment_service import compute_webhook_signature
from app.workers.dispatch_worker import process_dispatch_batch
from app.workers.offer_sweeper import sweep_expired_offers
from tests.conftest import assert_error_envelope

_USED_ANCHORS: set[tuple[float, float]] = set()


def _isolated_anchor() -> dict[str, float]:
    """Return a unique 1-degree grid anchor (>=85 km from any other cell, well past 30 km GEO tier)."""
    while True:
        token = uuid4().int
        lat = float((token % 80) - 40)  # [-40, 39]
        lng = float(((token // 80) % 280) - 140)  # [-140, 139]
        pair = (lat, lng)
        if pair not in _USED_ANCHORS:
            _USED_ANCHORS.add(pair)
            return {"lat": lat, "lng": lng}


async def _make_order_ready(
    client: AsyncClient,
    customer_token: str,
    restaurant_id: str,
    restaurant_token: str,
    dropoff_lat: float,
    dropoff_lng: float,
) -> str:
    """Create order, verify HMAC payment webhook (PLACED->ACCEPTED), and mark READY."""
    created = await client.post(
        "/api/orders",
        headers={
            "Authorization": f"Bearer {customer_token}",
            "Idempotency-Key": f"disp-{uuid4().hex}",
        },
        json={
            "restaurant_id": restaurant_id,
            "total": 180.0,
            "dropoff_lat": dropoff_lat,
            "dropoff_lng": dropoff_lng,
        },
    )
    assert created.status_code == 201, created.text
    order_id = created.json()["id"]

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
    assert pay_resp.status_code == 200, pay_resp.text

    ready_resp = await client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {restaurant_token}"},
        json={"status": "READY"},
    )
    assert ready_resp.status_code == 200, ready_resp.text
    return order_id


async def _ensure_offer_created(
    redis_client,
    db_session: AsyncSession,
    order_id: str,
    offer_timeout_seconds: int | None = None,
) -> DispatchOffer:
    """Ensure a PENDING offer exists for `order_id`, tolerating the live container worker."""
    order_uuid = UUID(order_id)
    last_outcome = "unknown"

    for _attempt in range(10):
        existing = (
            await db_session.execute(
                select(DispatchOffer).where(
                    DispatchOffer.order_id == order_uuid,
                    DispatchOffer.status == OfferStatus.PENDING,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing

        async with async_session_factory() as session:
            last_outcome = await dispatch_single_order(
                session,
                redis_client,
                order_uuid,
                offer_timeout_seconds=offer_timeout_seconds,
            )

        if last_outcome in ("offered", "already_offered", "skipped"):
            offer = (
                await db_session.execute(
                    select(DispatchOffer).where(
                        DispatchOffer.order_id == order_uuid,
                        DispatchOffer.status == OfferStatus.PENDING,
                    )
                )
            ).scalar_one_or_none()
            if offer is not None:
                return offer

        # Wait briefly for a competing in-container worker commit (SKIP LOCKED / backoff).
        await asyncio.sleep(0.1)

    raise AssertionError(
        f"No PENDING offer found for order {order_id} after retries (last_outcome={last_outcome})"
    )


async def test_50_parallel_accepts_same_offer(
    client: AsyncClient,
    redis_client,
    db_session: AsyncSession,
) -> None:
    """50 concurrent accepts on the same offer MUST yield exactly 1x 200 and 49x 409."""
    anchor = _isolated_anchor()
    actors = await client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 1,
            "near": anchor,
            "rider_capacity": 2,
        },
    )
    assert actors.status_code == 200
    rider = actors.json()["riders"][0]
    restaurant = actors.json()["restaurants"][0]
    customer = actors.json()["customers"][0]

    order_id = await _make_order_ready(
        client,
        customer["token"],
        restaurant["id"],
        restaurant["token"],
        dropoff_lat=anchor["lat"] + 0.01,
        dropoff_lng=anchor["lng"] + 0.01,
    )

    offer = await _ensure_offer_created(redis_client, db_session, order_id)
    assert str(offer.rider_id) == rider["id"]

    offers: list[dict] = []
    for _ in range(10):
        offers_resp = await client.get(
            f"/api/riders/{rider['id']}/offers",
            headers={"Authorization": f"Bearer {rider['token']}"},
        )
        assert offers_resp.status_code == 200
        offers = offers_resp.json()["offers"]
        if offers:
            break
        await asyncio.sleep(0.1)

    assert len(offers) == 1, f"Expected 1 offer for rider {rider['id']}, got {offers}"
    assert set(offers[0].keys()) == {"offer_id", "order_id"}
    offer_id = offers[0]["offer_id"]

    headers = {"Authorization": f"Bearer {rider['token']}"}
    responses = await asyncio.gather(
        *[
            client.post(f"/api/riders/{rider['id']}/offers/{offer_id}/accept", headers=headers)
            for _ in range(50)
        ]
    )

    status_codes = [r.status_code for r in responses]
    assert status_codes.count(200) == 1, f"Expected 1x200, got: {status_codes}"
    assert status_codes.count(409) == 49, f"Expected 49x409, got: {status_codes}"

    inv = await client.get("/api/admin/invariants")
    assert inv.status_code == 200
    assert inv.json()["checks"]["double_assigned_orders"] == 0
    assert inv.json()["checks"]["over_capacity_riders"] == 0


async def test_300_orders_100_riders_concurrent_dispatch(
    client: AsyncClient,
    redis_client,
    db_session: AsyncSession,
) -> None:
    """Stress test: 300 orders against 100 riders with zero double-assignment or over-capacity."""
    anchor = _isolated_anchor()
    actors = await client.post(
        "/api/eval/actors",
        json={
            "riders": 100,
            "restaurants": 5,
            "customers": 20,
            "near": anchor,
            "rider_capacity": 4,
        },
    )
    assert actors.status_code == 200
    riders = actors.json()["riders"]
    restaurants = actors.json()["restaurants"]
    customers = actors.json()["customers"]

    order_sem = asyncio.Semaphore(20)

    async def _prepare(idx: int) -> str:
        async with order_sem:
            cust = customers[idx % len(customers)]
            rest = restaurants[idx % len(restaurants)]
            return await _make_order_ready(
                client,
                cust["token"],
                rest["id"],
                rest["token"],
                dropoff_lat=anchor["lat"] + 0.01 + (idx % 10) * 0.001,
                dropoff_lng=anchor["lng"] + 0.01 + (idx % 10) * 0.001,
            )

    order_ids = await asyncio.gather(*[_prepare(i) for i in range(300)])
    assert len(order_ids) == 300
    order_uuid_set = {UUID(oid) for oid in order_ids}

    accept_sem = asyncio.Semaphore(20)

    async def _accept_rider_offers(rider: dict) -> int:
        accepted = 0
        async with accept_sem:
            resp = await client.get(
                f"/api/riders/{rider['id']}/offers",
                headers={"Authorization": f"Bearer {rider['token']}"},
            )
            if resp.status_code != 200:
                return 0
            for offer in resp.json()["offers"]:
                acc = await client.post(
                    f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",
                    headers={"Authorization": f"Bearer {rider['token']}"},
                )
                if acc.status_code == 200:
                    accepted += 1
        return accepted

    total_accepted = 0
    for _round in range(25):
        await asyncio.gather(
            process_dispatch_batch(redis_client, async_session_factory, batch_size=20),
            process_dispatch_batch(redis_client, async_session_factory, batch_size=20),
            process_dispatch_batch(redis_client, async_session_factory, batch_size=20),
        )
        results = await asyncio.gather(*[_accept_rider_offers(r) for r in riders])
        total_accepted += sum(results)

        assigned_count = int(
            (
                await db_session.execute(
                    select(func.count(OrderAssignment.id)).where(
                        OrderAssignment.order_id.in_(order_uuid_set),
                        OrderAssignment.status == AssignmentStatus.ACTIVE,
                    )
                )
            ).scalar_one()
        )
        if assigned_count >= 300:
            break

    inv = await client.get("/api/admin/invariants")
    assert inv.status_code == 200
    checks = inv.json()["checks"]
    assert checks["double_assigned_orders"] == 0, checks
    assert checks["over_capacity_riders"] == 0, checks
    assert checks["unpaid_accepted_orders"] == 0, checks
    assert total_accepted > 0


async def test_late_accept_after_timeout_reoffers_next_rider(
    client: AsyncClient,
    redis_client,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Late accept after OFFER_TIMEOUT_SECONDS returns 409 OFFER_EXPIRED and re-offers next rider."""
    monkeypatch.setattr(settings, "OFFER_TIMEOUT_SECONDS", 2)
    anchor = _isolated_anchor()

    actors = await client.post(
        "/api/eval/actors",
        json={
            "riders": 2,
            "restaurants": 1,
            "customers": 1,
            "near": anchor,
            "rider_capacity": 2,
        },
    )
    assert actors.status_code == 200
    riders = actors.json()["riders"]
    restaurant = actors.json()["restaurants"][0]
    customer = actors.json()["customers"][0]

    order_id = await _make_order_ready(
        client,
        customer["token"],
        restaurant["id"],
        restaurant["token"],
        dropoff_lat=anchor["lat"] + 0.01,
        dropoff_lng=anchor["lng"] + 0.01,
    )

    first_offer = await _ensure_offer_created(
        redis_client,
        db_session,
        order_id,
        offer_timeout_seconds=2,
    )

    # Guarantee 2s expiry even if the live container worker (30s default) claimed the order first.
    await db_session.execute(
        update(DispatchOffer)
        .where(DispatchOffer.id == first_offer.id, DispatchOffer.status == OfferStatus.PENDING)
        .values(expires_at=func.now() + timedelta(seconds=2))
    )
    await db_session.commit()
    await redis_client.zadd(OFFERS_EXPIRATIONS_KEY, {str(first_offer.id): time.time() + 2.0})

    first_rider = next(r for r in riders if UUID(r["id"]) == first_offer.rider_id)
    second_rider = next(r for r in riders if UUID(r["id"]) != first_offer.rider_id)

    # Wait until past OFFER_TIMEOUT_SECONDS.
    await asyncio.sleep(2.4)

    # Late accept must fail strictly with 409 OFFER_EXPIRED.
    late = await client.post(
        f"/api/riders/{first_rider['id']}/offers/{first_offer.id}/accept",
        headers={"Authorization": f"Bearer {first_rider['token']}"},
    )
    assert_error_envelope(late, 409, "OFFER_EXPIRED")

    # Ensure offer is expired (either our sweeper or the live container's 1s sweeper).
    expired_ids = await sweep_expired_offers(redis_client, async_session_factory)
    await db_session.refresh(first_offer)
    assert first_offer.status == OfferStatus.EXPIRED or str(first_offer.id) in expired_ids

    # Next dispatch automatically offers the order to the second rider (excluding first).
    second_offer = await _ensure_offer_created(redis_client, db_session, order_id)
    assert str(second_offer.rider_id) == second_rider["id"]

    second_offers = await client.get(
        f"/api/riders/{second_rider['id']}/offers",
        headers={"Authorization": f"Bearer {second_rider['token']}"},
    )
    assert second_offers.status_code == 200
    offer_order_ids = [o["order_id"] for o in second_offers.json()["offers"]]
    assert order_id in offer_order_ids


async def test_reject_offer_requeues_and_excludes_rider(
    client: AsyncClient,
    redis_client,
    db_session: AsyncSession,
) -> None:
    """Rejecting an offer immediately re-enqueues the order and skips the rejecting rider."""
    anchor = _isolated_anchor()
    actors = await client.post(
        "/api/eval/actors",
        json={
            "riders": 2,
            "restaurants": 1,
            "customers": 1,
            "near": anchor,
            "rider_capacity": 2,
        },
    )
    assert actors.status_code == 200
    riders = actors.json()["riders"]
    restaurant = actors.json()["restaurants"][0]
    customer = actors.json()["customers"][0]

    order_id = await _make_order_ready(
        client,
        customer["token"],
        restaurant["id"],
        restaurant["token"],
        dropoff_lat=anchor["lat"] + 0.01,
        dropoff_lng=anchor["lng"] + 0.01,
    )

    first_offer = await _ensure_offer_created(redis_client, db_session, order_id)
    first_rider = next(r for r in riders if UUID(r["id"]) == first_offer.rider_id)
    second_rider = next(r for r in riders if UUID(r["id"]) != first_offer.rider_id)

    reject = await client.post(
        f"/api/riders/{first_rider['id']}/offers/{first_offer.id}/reject",
        headers={"Authorization": f"Bearer {first_rider['token']}"},
    )
    assert reject.status_code == 200
    assert reject.json()["status"] == "rejected"

    second_offer = await _ensure_offer_created(redis_client, db_session, order_id)
    assert str(second_offer.rider_id) == second_rider["id"]

    second_offers = await client.get(
        f"/api/riders/{second_rider['id']}/offers",
        headers={"Authorization": f"Bearer {second_rider['token']}"},
    )
    assert second_offers.status_code == 200
    assert order_id in [o["order_id"] for o in second_offers.json()["offers"]]
