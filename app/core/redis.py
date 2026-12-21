"""Redis async client lifecycle and canonical key naming helpers."""

import json
import logging
from typing import Any
from uuid import UUID

import redis.asyncio as aioredis
from redis.asyncio import ConnectionPool, Redis

from app.core.config import settings

logger = logging.getLogger(__name__)

# Canonical Redis keys (keep identical across services and workers)
RIDERS_GEO_KEY = "riders:geo"
RIDERS_LAST_SEEN_KEY = "riders:last_seen"
RIDERS_ONLINE_KEY = "riders:online"
DISPATCH_QUEUE_KEY = "dispatch:queue"
OFFERS_EXPIRATIONS_KEY = "offers:expirations"


def rider_meta_key(rider_id: str | UUID) -> str:
    """Hash storing latest rider telemetry (lat, lng, speed_kmh, heading, updated_at)."""
    return f"rider:meta:{rider_id}"


def rider_active_orders_key(rider_id: str | UUID) -> str:
    """Set storing currently assigned active order IDs for ETA fan-out."""
    return f"rider:active_orders:{rider_id}"


def order_events_channel(order_id: str | UUID) -> str:
    """Pub/Sub channel carrying live order events to SSE subscribers."""
    return f"order:{order_id}:events"


def zone_bucket(lat: float, lng: float) -> str:
    """Compute a ~2 km geohash-like grid bucket key from coordinates."""
    return f"{round(lat, 2)}:{round(lng, 2)}"


def zone_demand_key(bucket: str) -> str:
    """Set of pending/READY order IDs in a zone bucket."""
    return f"zone:demand:{bucket}"


def zone_supply_key(bucket: str) -> str:
    """Set of online rider IDs in a zone bucket."""
    return f"zone:supply:{bucket}"


def rate_limit_key(scope: str, actor_id: str) -> str:
    """ZSET holding sliding-window request timestamps for rate limiting."""
    return f"rl:{scope}:{actor_id}"


_pool: ConnectionPool | None = None
_client: Redis | None = None


async def init_redis(redis_url: str | None = None) -> Redis:
    """Initialize the shared async Redis connection pool."""
    global _pool, _client
    if _client is not None:
        return _client
    _pool = ConnectionPool.from_url(
        redis_url or settings.REDIS_URL,
        decode_responses=True,
        max_connections=100,
    )
    _client = aioredis.Redis(connection_pool=_pool)
    return _client


async def close_redis() -> None:
    """Gracefully close the Redis client and connection pool."""
    global _pool, _client
    if _client is not None:
        await _client.aclose()
        _client = None
    if _pool is not None:
        await _pool.disconnect()
        _pool = None


def get_redis_client() -> Redis:
    """Return the active Redis client, raising if not initialized."""
    if _client is None:
        raise RuntimeError("Redis client is not initialized; call init_redis() first.")
    return _client


async def get_redis() -> Redis:
    """FastAPI dependency returning the initialized async Redis client."""
    return get_redis_client()


async def publish_order_event(
    client: Redis,
    order_id: str | UUID,
    event: dict[str, Any],
) -> None:
    """Publish a JSON-encoded event onto an order's Pub/Sub channel.

    Failures are logged rather than aborting already-committed database writes.
    """
    channel = order_events_channel(order_id)
    try:
        payload = json.dumps(event, default=str)
        await client.publish(channel, payload)
    except Exception:
        logger.exception("Failed to publish event to Redis channel %s", channel)
