"""Offline rider sweeper evicting riders silent beyond RIDER_OFFLINE_SECONDS."""

import asyncio
import logging
import time
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.redis import (
    RIDERS_GEO_KEY,
    RIDERS_LAST_SEEN_KEY,
    RIDERS_ONLINE_KEY,
    rider_meta_key,
    zone_bucket,
    zone_supply_key,
)
from app.models.entities import Rider

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 5.0


async def sweep_offline_riders(
    redis_client: Redis,
    session_factory: async_sessionmaker[AsyncSession],
    offline_seconds: int | None = None,
) -> list[str]:
    """Remove riders silent past the cutoff from Redis GEO/online sets and mark DB offline."""
    threshold = offline_seconds if offline_seconds is not None else settings.RIDER_OFFLINE_SECONDS
    cutoff = time.time() - threshold

    stale_rider_ids: list[str] = await redis_client.zrangebyscore(
        RIDERS_LAST_SEEN_KEY,
        "-inf",
        cutoff,
    )
    if not stale_rider_ids:
        return []

    # Fetch last known coordinates to remove swept riders from zone:supply buckets cleanly.
    meta_pipe = redis_client.pipeline(transaction=False)
    for rider_id in stale_rider_ids:
        meta_pipe.hmget(rider_meta_key(rider_id), "lat", "lng")
    meta_results = await meta_pipe.execute()

    cleanup_pipe = redis_client.pipeline(transaction=False)
    cleanup_pipe.zrem(RIDERS_GEO_KEY, *stale_rider_ids)
    cleanup_pipe.srem(RIDERS_ONLINE_KEY, *stale_rider_ids)
    cleanup_pipe.zrem(RIDERS_LAST_SEEN_KEY, *stale_rider_ids)

    valid_uuids: list[UUID] = []
    for rider_id, coords in zip(stale_rider_ids, meta_results):
        if coords and coords[0] is not None and coords[1] is not None:
            try:
                bucket = zone_bucket(float(coords[0]), float(coords[1]))
                cleanup_pipe.srem(zone_supply_key(bucket), rider_id)
            except ValueError:
                logger.warning("Skipping invalid cached coords for rider %s", rider_id)
        try:
            valid_uuids.append(UUID(rider_id))
        except ValueError:
            logger.warning("Skipping malformed rider UUID in riders:last_seen: %s", rider_id)

    await cleanup_pipe.execute()

    if valid_uuids:
        async with session_factory() as session:
            await session.execute(
                update(Rider)
                .where(Rider.id.in_(valid_uuids))
                .values(is_online=False)
            )
            await session.commit()

    logger.info("Swept %d offline rider(s) silent >%ds", len(stale_rider_ids), threshold)
    return stale_rider_ids


async def run_offline_sweeper(
    redis_client: Redis,
    session_factory: async_sessionmaker[AsyncSession],
    stop_event: asyncio.Event | None = None,
    interval_seconds: float = SWEEP_INTERVAL_SECONDS,
) -> None:
    """Continuously run the offline rider sweeper until stopped or cancelled."""
    logger.info(
        "Offline sweeper started (interval=%.1fs, threshold=%ds)",
        interval_seconds,
        settings.RIDER_OFFLINE_SECONDS,
    )
    while True:
        if stop_event is not None and stop_event.is_set():
            break
        try:
            await sweep_offline_riders(redis_client, session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error during offline rider sweep cycle")

        if stop_event is None:
            await asyncio.sleep(interval_seconds)
        else:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
                break
            except TimeoutError:
                continue
    logger.info("Offline sweeper stopped")
