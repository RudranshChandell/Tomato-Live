"""Tests for Redis GEO location ingestion, ETA fan-out, and 60s offline sweeper."""

import json
import time
from uuid import UUID, uuid4

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.core.redis import (
    RIDERS_GEO_KEY,
    RIDERS_LAST_SEEN_KEY,
    RIDERS_ONLINE_KEY,
    order_events_channel,
    rider_active_orders_key,
    rider_meta_key,
    zone_bucket,
    zone_supply_key,
)
from app.models.entities import Rider
from app.services.location_service import calculate_eta_seconds, haversine_km
from app.services.payment_service import compute_webhook_signature
from app.workers.offline_sweeper import sweep_offline_riders
from tests.conftest import assert_error_envelope


async def test_haversine_and_eta_calculator() -> None:
    dist_km = haversine_km(12.9716, 77.5946, 12.9816, 77.5946)
    assert 1.05 <= dist_km <= 1.15
    eta = calculate_eta_seconds(12.9716, 77.5946, 12.9816, 77.5946, speed_kmh=24.0)
    assert 180 <= eta <= 270
    assert calculate_eta_seconds(12.9716, 77.5946, 12.9716, 77.5946) == 0


async def test_rider_location_pipeline_zone_migration_and_rbac(
    client: AsyncClient,
    redis_client,
) -> None:
    actors = await client.post(
        "/api/eval/actors",
        json={
            "riders": 2,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 2,
        },
    )
    assert actors.status_code == 200
    rider_a = actors.json()["riders"][0]
    rider_b = actors.json()["riders"][1]

    # Rider A cannot spoof Rider B's coordinates
    spoof = await client.post(
        f"/api/riders/{rider_b['id']}/location",
        headers={"Authorization": f"Bearer {rider_a['token']}"},
        json={"lat": 12.97, "lng": 77.59, "speed_kmh": 25.0, "heading": 90.0},
    )
    assert_error_envelope(spoof, 403, "FORBIDDEN")

    # Initial ping in cell A
    ping1 = await client.post(
        f"/api/riders/{rider_a['id']}/location",
        headers={"Authorization": f"Bearer {rider_a['token']}"},
        json={"lat": 12.97, "lng": 77.59, "speed_kmh": 28.0, "heading": 45.0},
    )
    assert ping1.status_code == 200
    old_bucket = zone_bucket(12.97, 77.59)
    assert await redis_client.sismember(RIDERS_ONLINE_KEY, rider_a["id"])
    assert await redis_client.sismember(zone_supply_key(old_bucket), rider_a["id"])
    meta = await redis_client.hgetall(rider_meta_key(rider_a["id"]))
    assert float(meta["speed_kmh"]) == 28.0
    assert float(meta["heading"]) == 45.0

    # Move into cell B and verify old zone bucket cleanup
    ping2 = await client.post(
        f"/api/riders/{rider_a['id']}/location",
        headers={"Authorization": f"Bearer {rider_a['token']}"},
        json={"lat": 13.02, "lng": 77.64, "speed_kmh": 30.0, "heading": 120.0},
    )
    assert ping2.status_code == 200
    new_bucket = zone_bucket(13.02, 77.64)
    assert not await redis_client.sismember(zone_supply_key(old_bucket), rider_a["id"])
    assert await redis_client.sismember(zone_supply_key(new_bucket), rider_a["id"])


async def test_location_ping_fans_out_eta_to_active_orders(
    client: AsyncClient,
    redis_client,
) -> None:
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
    rider = data["riders"][0]
    restaurant = data["restaurants"][0]
    customer = data["customers"][0]

    order_resp = await client.post(
        "/api/orders",
        headers={
            "Authorization": f"Bearer {customer['token']}",
            "Idempotency-Key": f"loc-{uuid4().hex}",
        },
        json={
            "restaurant_id": restaurant["id"],
            "total": 200.0,
            "dropoff_lat": 12.9916,
            "dropoff_lng": 77.6146,
        },
    )
    assert order_resp.status_code == 201
    order_id = order_resp.json()["id"]

    # Accept via signed webhook
    pay_body = json.dumps(
        {
            "id": f"evt_{uuid4().hex}",
            "type": "payment.succeeded",
            "data": {"object": {"order_id": order_id}},
        }
    ).encode("utf-8")
    sig = compute_webhook_signature(pay_body, timestamp=int(time.time()))
    assert (
        await client.post(
            "/api/payments/webhook",
            content=pay_body,
            headers={"Content-Type": "application/json", "X-Signature": sig},
        )
    ).status_code == 200

    # Register order in rider's active_orders set (dispatch accept populates this in M3)
    await redis_client.sadd(rider_active_orders_key(rider["id"]), order_id)

    pubsub = redis_client.pubsub()
    await pubsub.subscribe(order_events_channel(order_id))
    await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)

    try:
        ping = await client.post(
            f"/api/riders/{rider['id']}/location",
            headers={"Authorization": f"Bearer {rider['token']}"},
            json={"lat": 12.9750, "lng": 77.5980, "speed_kmh": 24.0, "heading": 30.0},
        )
        assert ping.status_code == 200
        assert ping.json()["active_orders_notified"] == 1

        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=2.0)
        assert msg is not None
        event = json.loads(msg["data"])
        assert event["event"] == "location_update"
        assert event["order_id"] == order_id
        assert event["rider_id"] == rider["id"]
        assert isinstance(event["eta_seconds"], int) and event["eta_seconds"] > 0
    finally:
        await pubsub.unsubscribe(order_events_channel(order_id))
        await pubsub.aclose()
        await redis_client.srem(rider_active_orders_key(rider["id"]), order_id)


async def test_offline_sweeper_evicts_stale_riders_from_redis_and_db(
    client: AsyncClient,
    db_session: AsyncSession,
    redis_client,
) -> None:
    actors = await client.post(
        "/api/eval/actors",
        json={
            "riders": 2,
            "restaurants": 0,
            "customers": 0,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 2,
        },
    )
    assert actors.status_code == 200
    stale_rider_id = actors.json()["riders"][0]["id"]
    fresh_rider_id = actors.json()["riders"][1]["id"]

    # Backdate stale rider's heartbeat beyond the 60s threshold
    await redis_client.zadd(RIDERS_LAST_SEEN_KEY, {stale_rider_id: time.time() - 120})

    swept = await sweep_offline_riders(redis_client, async_session_factory, offline_seconds=60)
    assert stale_rider_id in swept
    assert fresh_rider_id not in swept

    # Stale rider removed from Redis GEO, online set, and last_seen ZSET
    assert not await redis_client.sismember(RIDERS_ONLINE_KEY, stale_rider_id)
    assert await redis_client.zscore(RIDERS_LAST_SEEN_KEY, stale_rider_id) is None
    stale_pos = await redis_client.geopos(RIDERS_GEO_KEY, stale_rider_id)
    assert not stale_pos or stale_pos[0] is None

    # Fresh rider remains online in Redis
    assert await redis_client.sismember(RIDERS_ONLINE_KEY, fresh_rider_id)

    # DB reflects offline state for stale rider and online for fresh rider
    stale_row = await db_session.get(Rider, UUID(stale_rider_id))
    fresh_row = await db_session.get(Rider, UUID(fresh_rider_id))
    assert stale_row is not None and stale_row.is_online is False
    assert fresh_row is not None and fresh_row.is_online is True
