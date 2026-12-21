"""Async dispatch worker consuming dispatch:queue and creating PENDING rider offers."""

import asyncio
import logging
import time
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.redis import DISPATCH_QUEUE_KEY
from app.services.dispatch_service import dispatch_single_order

logger = logging.getLogger(__name__)

BATCH_SIZE = 20
POLL_INTERVAL_SECONDS = 0.1

# Atomic Lua script pops up to ARGV[2] due orders (score <= ARGV[1]) so:
# 1. Parallel dispatch workers never pop the same order simultaneously.
# 2. Orders requeued with future backoff scores stay untouched until due.
_POP_DUE_ORDERS_LUA = """
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, ARGV[2])
if #due > 0 then
    redis.call('ZREM', KEYS[1], unpack(due))
end
return due
"""


async def pop_due_dispatch_orders(
    redis_client: Redis,
    batch_size: int = BATCH_SIZE,
    now_ts: float | None = None,
) -> list[str]:
    """Atomically pop up to `batch_size` order IDs whose priority score <= now."""
    cutoff = now_ts if now_ts is not None else time.time()
    result = await redis_client.eval(
        _POP_DUE_ORDERS_LUA,
        1,
        DISPATCH_QUEUE_KEY,
        str(cutoff),
        str(batch_size),
    )
    return [str(item) for item in (result or [])]


async def process_dispatch_batch(
    redis_client: Redis,
    session_factory: async_sessionmaker[AsyncSession],
    batch_size: int = BATCH_SIZE,
) -> dict[str, int]:
    """Pop one batch of due orders and attempt to create PENDING offers for each."""
    order_ids = await pop_due_dispatch_orders(redis_client, batch_size=batch_size)
    counts = {"offered": 0, "skipped": 0, "already_offered": 0, "requeued": 0, "errors": 0}
    if not order_ids:
        return counts

    for raw_order_id in order_ids:
        try:
            order_uuid = UUID(raw_order_id)
        except ValueError:
            logger.warning("Ignoring malformed order ID in dispatch:queue: %s", raw_order_id)
            counts["skipped"] += 1
            continue

        try:
            async with session_factory() as session:
                outcome = await dispatch_single_order(
                    db=session,
                    redis_client=redis_client,
                    order_id=order_uuid,
                )
            counts[outcome] = counts.get(outcome, 0) + 1
        except Exception:
            logger.exception("Dispatch failed for order %s; re-enqueueing with backoff", raw_order_id)
            counts["errors"] += 1
            await redis_client.zadd(DISPATCH_QUEUE_KEY, {raw_order_id: time.time() + 2.0})

    return counts


async def run_dispatch_worker(
    redis_client: Redis,
    session_factory: async_sessionmaker[AsyncSession],
    stop_event: asyncio.Event | None = None,
    poll_interval_seconds: float = POLL_INTERVAL_SECONDS,
) -> None:
    """Continuously consume dispatch:queue until stopped or cancelled."""
    logger.info("Dispatch worker started (batch_size=%d, poll=%.2fs)", BATCH_SIZE, poll_interval_seconds)
    while True:
        if stop_event is not None and stop_event.is_set():
            break
        try:
            counts = await process_dispatch_batch(redis_client, session_factory)
            processed = sum(counts.values())
            if processed >= BATCH_SIZE:
                # Drain immediately when a full batch was consumed to keep p95 latency low.
                await asyncio.sleep(0)
                continue
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error during dispatch worker cycle")

        if stop_event is None:
            await asyncio.sleep(poll_interval_seconds)
        else:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=poll_interval_seconds)
                break
            except TimeoutError:
                continue
    logger.info("Dispatch worker stopped")
