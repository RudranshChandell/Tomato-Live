"""Redis GEO rider telemetry ingestion, Haversine ETA calculator, and Pub/Sub fan-out."""

from datetime import datetime, timezone
import logging
import math
import time
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import (
    RIDERS_GEO_KEY,
    RIDERS_LAST_SEEN_KEY,
    RIDERS_ONLINE_KEY,
    publish_order_event,
    rider_active_orders_key,
    rider_meta_key,
    zone_bucket,
    zone_supply_key,
)
from app.models.entities import Order, OrderStatus
from app.schemas.rider import RiderLocationUpdateRequest, RiderLocationUpdateResponse

logger = logging.getLogger(__name__)

EARTH_RADIUS_KM = 6371.0
URBAN_ROAD_FACTOR = 1.35
DEFAULT_SPEED_KMH = 24.0
MIN_EFFECTIVE_SPEED_KMH = 5.0
ARRIVAL_THRESHOLD_KM = 0.02  # 20 meters


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in meters between two WGS84 points."""
    return haversine_km(lat1, lng1, lat2, lng2) * 1000.0


def bearing_degrees(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute initial forward azimuth bearing in degrees [0, 360)."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_lambda = math.radians(lng2 - lng1)

    y = math.sin(delta_lambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - (
        math.sin(phi1) * math.cos(phi2) * math.cos(delta_lambda)
    )
    theta = math.atan2(y, x)
    return (math.degrees(theta) + 360.0) % 360.0


def calculate_eta_seconds(
    from_lat: float,
    from_lng: float,
    to_lat: float,
    to_lng: float,
    speed_kmh: float = DEFAULT_SPEED_KMH,
    road_factor: float = URBAN_ROAD_FACTOR,
) -> int:
    """Estimate travel time in seconds using Haversine distance times urban road factor."""
    straight_km = haversine_km(from_lat, from_lng, to_lat, to_lng)
    if straight_km < ARRIVAL_THRESHOLD_KM:
        return 0
    road_km = straight_km * road_factor
    effective_speed = max(speed_kmh, MIN_EFFECTIVE_SPEED_KMH)
    return max(15, int(round((road_km / effective_speed) * 3600.0)))


def calculate_order_eta_seconds(
    order: Order,
    rider_lat: float,
    rider_lng: float,
    speed_kmh: float = DEFAULT_SPEED_KMH,
) -> int:
    """Compute remaining ETA for an order based on whether it has been picked up."""
    if order.status == OrderStatus.PICKED_UP:
        return calculate_eta_seconds(
            rider_lat,
            rider_lng,
            order.dropoff_lat,
            order.dropoff_lng,
            speed_kmh=speed_kmh,
        )

    leg_to_pickup = calculate_eta_seconds(
        rider_lat,
        rider_lng,
        order.pickup_lat,
        order.pickup_lng,
        speed_kmh=speed_kmh,
    )
    leg_to_dropoff = calculate_eta_seconds(
        order.pickup_lat,
        order.pickup_lng,
        order.dropoff_lat,
        order.dropoff_lng,
        speed_kmh=speed_kmh,
    )
    return leg_to_pickup + leg_to_dropoff


async def get_rider_location_from_redis(
    redis_client: Redis,
    rider_id: str | UUID,
) -> dict[str, Any] | None:
    """Read a rider's latest telemetry snapshot from Redis `rider:meta:{rider_id}`."""
    meta = await redis_client.hgetall(rider_meta_key(rider_id))
    if not meta or "lat" not in meta or "lng" not in meta:
        return None
    try:
        return {
            "rider_id": str(rider_id),
            "lat": float(meta["lat"]),
            "lng": float(meta["lng"]),
            "speed_kmh": float(meta.get("speed_kmh", DEFAULT_SPEED_KMH)),
            "heading": float(meta.get("heading", 0.0)),
            "updated_at": meta.get("updated_at"),
        }
    except (TypeError, ValueError):
        return None


def _safe_parse_uuids(raw_ids: set[str]) -> list[UUID]:
    parsed: list[UUID] = []
    for raw in raw_ids:
        try:
            parsed.append(UUID(raw))
        except ValueError:
            logger.warning("Ignoring malformed order ID in active_orders set: %s", raw)
    return parsed


async def ingest_rider_location(
    db: AsyncSession,
    redis_client: Redis,
    rider_id: UUID,
    payload: RiderLocationUpdateRequest,
) -> RiderLocationUpdateResponse:
    """Persist rider telemetry in a single Redis pipeline (zero Postgres writes on hot path)
    and fan out ETA updates over Pub/Sub for every active order assigned to this rider.
    """
    rider_id_str = str(rider_id)
    now_dt = datetime.now(timezone.utc)
    now_ts = time.time()
    now_iso = now_dt.isoformat()
    speed_kmh = payload.speed_kmh if payload.speed_kmh is not None else DEFAULT_SPEED_KMH
    heading = payload.heading if payload.heading is not None else 0.0
    new_bucket = zone_bucket(payload.lat, payload.lng)

    # Read previous coordinates only to keep zone:supply sets accurate when crossing cells.
    prev_coords = await redis_client.hmget(rider_meta_key(rider_id_str), "lat", "lng")
    old_bucket: str | None = None
    if prev_coords and prev_coords[0] is not None and prev_coords[1] is not None:
        try:
            old_bucket = zone_bucket(float(prev_coords[0]), float(prev_coords[1]))
        except ValueError:
            old_bucket = None

    pipe = redis_client.pipeline(transaction=False)
    pipe.geoadd(RIDERS_GEO_KEY, (payload.lng, payload.lat, rider_id_str))
    pipe.zadd(RIDERS_LAST_SEEN_KEY, {rider_id_str: now_ts})
    pipe.sadd(RIDERS_ONLINE_KEY, rider_id_str)
    pipe.hset(
        rider_meta_key(rider_id_str),
        mapping={
            "lat": str(payload.lat),
            "lng": str(payload.lng),
            "speed_kmh": str(speed_kmh),
            "heading": str(heading),
            "updated_at": now_iso,
        },
    )
    if old_bucket is not None and old_bucket != new_bucket:
        pipe.srem(zone_supply_key(old_bucket), rider_id_str)
    pipe.sadd(zone_supply_key(new_bucket), rider_id_str)
    pipe.smembers(rider_active_orders_key(rider_id_str))
    results = await pipe.execute()

    raw_active_order_ids: set[str] = results[-1] or set()
    notified = 0

    if raw_active_order_ids:
        active_order_uuids = _safe_parse_uuids(raw_active_order_ids)
        if active_order_uuids:
            # Read-only lookup for active order coordinates; hot path performs zero DB writes.
            orders_result = await db.execute(
                select(Order).where(Order.id.in_(active_order_uuids))
            )
            orders = orders_result.scalars().all()
            for order in orders:
                if order.status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
                    await redis_client.srem(rider_active_orders_key(rider_id_str), str(order.id))
                    continue
                eta_seconds = calculate_order_eta_seconds(
                    order=order,
                    rider_lat=payload.lat,
                    rider_lng=payload.lng,
                    speed_kmh=speed_kmh,
                )
                await publish_order_event(
                    redis_client,
                    order.id,
                    {
                        "event": "location_update",
                        "order_id": str(order.id),
                        "rider_id": rider_id_str,
                        "lat": payload.lat,
                        "lng": payload.lng,
                        "speed_kmh": speed_kmh,
                        "heading": heading,
                        "eta_seconds": eta_seconds,
                        "timestamp": now_iso,
                    },
                )
                notified += 1

    return RiderLocationUpdateResponse(
        rider_id=rider_id,
        lat=payload.lat,
        lng=payload.lng,
        speed_kmh=speed_kmh,
        heading=heading,
        updated_at=now_iso,
        active_orders_notified=notified,
    )
