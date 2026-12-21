"""Server-Sent Events (SSE) live order tracking backed by Redis Pub/Sub."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import datetime, timezone
import json
import logging
import time
from typing import Any

from redis.asyncio import Redis

from app.core.redis import order_events_channel
from app.models.entities import Order, OrderStatus
from app.services.location_service import (
    calculate_order_eta_seconds,
    get_rider_location_from_redis,
)

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_SECONDS = 15.0
POLL_SLICE_SECONDS = 1.0


def format_sse_event(event_name: str, data: dict[str, Any]) -> str:
    """Format a named Server-Sent Event frame with JSON data."""
    return f"event: {event_name}\ndata: {json.dumps(data, default=str)}\n\n"


async def build_initial_snapshot(
    order: Order,
    redis_client: Redis,
) -> dict[str, Any]:
    """Build the authoritative initial tracking snapshot combining Postgres and Redis."""
    rider_location: dict[str, Any] | None = None
    eta_seconds = order.eta_seconds

    if order.assigned_rider_id is not None:
        rider_location = await get_rider_location_from_redis(
            redis_client,
            order.assigned_rider_id,
        )
        if (
            rider_location is not None
            and order.status not in (OrderStatus.DELIVERED, OrderStatus.CANCELLED)
        ):
            eta_seconds = calculate_order_eta_seconds(
                order=order,
                rider_lat=rider_location["lat"],
                rider_lng=rider_location["lng"],
                speed_kmh=rider_location.get("speed_kmh", 24.0),
            )

    return {
        "event": "initial_snapshot",
        "order_id": str(order.id),
        "status": order.status.value,
        "payment_status": order.payment_status.value,
        "assigned_rider_id": str(order.assigned_rider_id) if order.assigned_rider_id else None,
        "is_batched": order.is_batched,
        "pickup_lat": order.pickup_lat,
        "pickup_lng": order.pickup_lng,
        "dropoff_lat": order.dropoff_lat,
        "dropoff_lng": order.dropoff_lng,
        "rider_location": rider_location,
        "eta_seconds": eta_seconds,
        "ready_at": order.ready_at.isoformat() if order.ready_at else None,
        "picked_up_at": order.picked_up_at.isoformat() if order.picked_up_at else None,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


async def stream_order_tracking_events(
    order: Order,
    redis_client: Redis,
    is_disconnected: Callable[[], Awaitable[bool]],
    heartbeat_interval_seconds: float = HEARTBEAT_INTERVAL_SECONDS,
    poll_slice_seconds: float = POLL_SLICE_SECONDS,
) -> AsyncGenerator[str, None]:
    """Yield initial snapshot, live Pub/Sub order events, and periodic SSE heartbeats.

    Subscribes to Redis BEFORE building the initial snapshot so no event emitted
    concurrently with the snapshot read is silently dropped.
    """
    channel = order_events_channel(order.id)
    pubsub = redis_client.pubsub()
    await pubsub.subscribe(channel)

    try:
        snapshot = await build_initial_snapshot(order, redis_client)
        yield format_sse_event("initial_snapshot", snapshot)

        last_emit = time.monotonic()
        effective_poll = min(poll_slice_seconds, heartbeat_interval_seconds)

        while True:
            if await is_disconnected():
                logger.info("SSE client disconnected from order %s", order.id)
                break

            try:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=effective_poll,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Redis Pub/Sub read error on channel %s", channel)
                await asyncio.sleep(0.5)
                continue

            if message is not None and message.get("type") == "message":
                raw_data = message.get("data")
                try:
                    payload = (
                        json.loads(raw_data)
                        if isinstance(raw_data, (str, bytes))
                        else dict(raw_data)
                    )
                except (TypeError, ValueError, json.JSONDecodeError):
                    payload = {"event": "order_event", "raw": str(raw_data)}

                event_name = str(payload.get("event", "order_event"))
                yield format_sse_event(event_name, payload)
                last_emit = time.monotonic()
                continue

            if (time.monotonic() - last_emit) >= heartbeat_interval_seconds:
                yield ": heartbeat\n\n"
                last_emit = time.monotonic()
    finally:
        try:
            await pubsub.unsubscribe(channel)
        except Exception:
            logger.debug("Ignoring unsubscribe error on channel %s", channel)
        try:
            await pubsub.aclose()
        except Exception:
            logger.debug("Ignoring pubsub close error on channel %s", channel)
