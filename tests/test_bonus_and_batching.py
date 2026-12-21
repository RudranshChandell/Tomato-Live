"""Tests for Redis sliding-window rate limiting, /api/dispatch/surge, and route batching."""

from datetime import datetime, timezone
import json
import time
from uuid import UUID, uuid4

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.redis import (
    RIDERS_GEO_KEY,
    RIDERS_ONLINE_KEY,
    zone_bucket,
    zone_demand_key,
    zone_supply_key,
)
from app.models.entities import (
    AssignmentStatus,
    DispatchOffer,
    OfferStatus,
    Order,
    OrderAssignment,
    OrderStatus,
    PaymentStatus,
    Rider,
)
from app.services.dispatch_service import find_best_candidate_rider
from app.services.payment_service import compute_webhook_signature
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


async def _create_ready_order(
    client: AsyncClient,
    customer_token: str,
    restaurant_id: str,
    restaurant_token: str,
    dropoff_lat: float,
    dropoff_lng: float,
) -> str:
    created = await client.post(
        "/api/orders",
        headers={
            "Authorization": f"Bearer {customer_token}",
            "Idempotency-Key": f"bonus-{uuid4().hex}",
        },
        json={
            "restaurant_id": restaurant_id,
            "total": 120.0,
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


async def test_rate_limiter_sliding_window_and_eval_exemption(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_DEFAULT_PER_MIN", 3)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOCATION_PER_MIN", 50)

    actors = await client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 0,
            "customers": 2,
            "near": _isolated_anchor(),
            "rider_capacity": 2,
        },
    )
    assert actors.status_code == 200
    cust_a = actors.json()["customers"][0]
    cust_b = actors.json()["customers"][1]
    rider = actors.json()["riders"][0]

    # Actor A gets 3 requests allowed, 4th returns unified 429 RATE_LIMITED with Retry-After.
    headers_a = {"Authorization": f"Bearer {cust_a['token']}"}
    for i in range(3):
        resp = await client.get("/api/auth/me", headers=headers_a)
        assert resp.status_code == 200, f"Request {i + 1} failed: {resp.text}"
        assert resp.headers["X-RateLimit-Limit"] == "3"

    blocked = await client.get("/api/auth/me", headers=headers_a)
    assert_error_envelope(blocked, 429, "RATE_LIMITED")
    assert "Retry-After" in blocked.headers

    # Actor B maintains an independent sliding-window bucket.
    other = await client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {cust_b['token']}"},
    )
    assert other.status_code == 200

    # Eval hook stays exempt even under tight limits.
    eval_again = await client.post(
        "/api/eval/actors",
        json={
            "riders": 0,
            "restaurants": 0,
            "customers": 1,
            "near": _isolated_anchor(),
            "rider_capacity": 2,
        },
    )
    assert eval_again.status_code == 200

    # Location endpoint uses its own higher-limit bucket.
    ping = await client.post(
        f"/api/riders/{rider['id']}/location",
        headers={"Authorization": f"Bearer {rider['token']}"},
        json={"lat": 12.97, "lng": 77.59, "speed_kmh": 25.0, "heading": 90.0},
    )
    assert ping.status_code == 200
    assert ping.headers["X-RateLimit-Limit"] == "50"


async def test_dispatch_surge_endpoint_scales_with_demand(
    client: AsyncClient,
    redis_client,
) -> None:
    anchor = _isolated_anchor()
    lat, lng = anchor["lat"], anchor["lng"]
    bucket = zone_bucket(lat, lng)

    # Ensure clean zone sets for this isolated bucket.
    await redis_client.delete(zone_demand_key(bucket), zone_supply_key(bucket))
    await redis_client.sadd(zone_supply_key(bucket), "r1", "r2")
    await redis_client.sadd(zone_demand_key(bucket), "o1", "o2", "o3", "o4")

    resp = await client.get(f"/api/dispatch/surge?lat={lat}&lng={lng}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body.keys()) == {"bucket", "demand", "supply", "surge_multiplier"}
    assert body["bucket"] == bucket
    assert body["demand"] == 4
    assert body["supply"] == 2
    assert body["surge_multiplier"] == 2.0

    # Zero supply with active demand returns surge > 1.5 so dispatch widens radius tier.
    await redis_client.delete(zone_supply_key(bucket))
    resp_zero_supply = await client.get(f"/api/dispatch/surge?lat={lat}&lng={lng}")
    assert resp_zero_supply.status_code == 200
    assert resp_zero_supply.json()["surge_multiplier"] > 1.5

    await redis_client.delete(zone_demand_key(bucket), zone_supply_key(bucket))


async def test_route_batching_compatible_vs_opposite_heading(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client,
) -> None:
    # --- Scenario 1: Compatible heading (<= 45 deg delta, same restaurant pickup) ---
    anchor_ok = _isolated_anchor()
    actors_ok = await client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 1,
            "near": anchor_ok,
            "rider_capacity": 2,
        },
    )
    assert actors_ok.status_code == 200
    rider_ok = actors_ok.json()["riders"][0]
    rest_ok = actors_ok.json()["restaurants"][0]
    cust_ok = actors_ok.json()["customers"][0]

    # Create Order A heading NE (~45 deg) and assign directly to rider (active_order_count = 1).
    order_a_id = await _create_ready_order(
        client,
        cust_ok["token"],
        rest_ok["id"],
        rest_ok["token"],
        dropoff_lat=anchor_ok["lat"] + 0.020,
        dropoff_lng=anchor_ok["lng"] + 0.020,
    )
    offer_a = DispatchOffer(
        id=uuid4(),
        order_id=UUID(order_a_id),
        rider_id=UUID(rider_ok["id"]),
        status=OfferStatus.ACCEPTED,
        expires_at=datetime.now(timezone.utc),
        responded_at=datetime.now(timezone.utc),
    )
    db_session.add(offer_a)
    await db_session.flush()
    db_session.add(
        OrderAssignment(
            id=uuid4(),
            order_id=UUID(order_a_id),
            rider_id=UUID(rider_ok["id"]),
            offer_id=offer_a.id,
            status=AssignmentStatus.ACTIVE,
            is_batched=False,
        )
    )
    order_a = await db_session.get(Order, UUID(order_a_id))
    rider_row = await db_session.get(Rider, UUID(rider_ok["id"]))
    assert order_a is not None and rider_row is not None
    order_a.assigned_rider_id = rider_row.id
    rider_row.active_order_count = 1
    await db_session.commit()

    # Order B starts at the same restaurant and heads nearly the same NE direction (~42 deg).
    order_b = Order(
        id=uuid4(),
        customer_id=UUID(cust_ok["id"]),
        restaurant_id=UUID(rest_ok["id"]),
        status=OrderStatus.READY,
        total=150,
        items=[],
        pickup_lat=order_a.pickup_lat,
        pickup_lng=order_a.pickup_lng,
        dropoff_lat=order_a.pickup_lat + 0.022,
        dropoff_lng=order_a.pickup_lng + 0.019,
        payment_status=PaymentStatus.SUCCEEDED,
    )
    db_session.add(order_b)
    await db_session.commit()

    candidate_ok = await find_best_candidate_rider(db_session, redis_client, order_b)
    assert candidate_ok is not None
    cand_rider_id, _dist_m, is_batched = candidate_ok
    assert str(cand_rider_id) == rider_ok["id"]
    assert is_batched is True

    # Ensure Redis GEO keeps this rider discoverable cleanly.
    assert await redis_client.sismember(RIDERS_ONLINE_KEY, rider_ok["id"])
    assert await redis_client.geopos(RIDERS_GEO_KEY, rider_ok["id"])

    # --- Scenario 2: Opposite heading (~180 deg delta) must NOT batch ---
    anchor_bad = _isolated_anchor()
    actors_bad = await client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 1,
            "near": anchor_bad,
            "rider_capacity": 2,
        },
    )
    assert actors_bad.status_code == 200
    rider_bad = actors_bad.json()["riders"][0]
    rest_bad = actors_bad.json()["restaurants"][0]
    cust_bad = actors_bad.json()["customers"][0]

    order_x_id = await _create_ready_order(
        client,
        cust_bad["token"],
        rest_bad["id"],
        rest_bad["token"],
        dropoff_lat=anchor_bad["lat"] + 0.020,
        dropoff_lng=anchor_bad["lng"] + 0.020,
    )
    offer_x = DispatchOffer(
        id=uuid4(),
        order_id=UUID(order_x_id),
        rider_id=UUID(rider_bad["id"]),
        status=OfferStatus.ACCEPTED,
        expires_at=datetime.now(timezone.utc),
        responded_at=datetime.now(timezone.utc),
    )
    db_session.add(offer_x)
    await db_session.flush()
    db_session.add(
        OrderAssignment(
            id=uuid4(),
            order_id=UUID(order_x_id),
            rider_id=UUID(rider_bad["id"]),
            offer_id=offer_x.id,
            status=AssignmentStatus.ACTIVE,
            is_batched=False,
        )
    )
    order_x = await db_session.get(Order, UUID(order_x_id))
    rider_bad_row = await db_session.get(Rider, UUID(rider_bad["id"]))
    assert order_x is not None and rider_bad_row is not None
    order_x.assigned_rider_id = rider_bad_row.id
    rider_bad_row.active_order_count = 1
    await db_session.commit()

    # Order Y heads SW (opposite direction, delta ~180 deg > 45 deg).
    order_y = Order(
        id=uuid4(),
        customer_id=UUID(cust_bad["id"]),
        restaurant_id=UUID(rest_bad["id"]),
        status=OrderStatus.READY,
        total=150,
        items=[],
        pickup_lat=order_x.pickup_lat,
        pickup_lng=order_x.pickup_lng,
        dropoff_lat=order_x.pickup_lat - 0.020,
        dropoff_lng=order_x.pickup_lng - 0.020,
        payment_status=PaymentStatus.SUCCEEDED,
    )
    db_session.add(order_y)
    await db_session.commit()

    candidate_bad = await find_best_candidate_rider(db_session, redis_client, order_y)
    assert candidate_bad is None
