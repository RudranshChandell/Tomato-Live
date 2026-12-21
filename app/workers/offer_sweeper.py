"""Offer timeout sweeper expiring stale PENDING offers and re-enqueueing orders immediately."""

import asyncio
from datetime import datetime, timezone
import logging
import time
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.redis import DISPATCH_QUEUE_KEY, OFFERS_EXPIRATIONS_KEY, publish_order_event
from app.models.entities import DispatchOffer, OfferStatus, Order, OrderStatus

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 1.0
PRIORITY_BOOST_SECONDS = 10.0


async def sweep_expired_offers(
    redis_client: Redis,
    session_factory: async_sessionmaker[AsyncSession],
) -> list[str]:
    """Reconcile Redis `offers:expirations` and DB expired PENDING offers.

    Marks expired offers EXPIRED, removes them from Redis expiration tracking, and
    re-enqueues unassigned READY orders onto `dispatch:queue` with boosted priority.
    """
    now_ts = time.time()
    redis_due_ids: list[str] = await redis_client.zrangebyscore(
        OFFERS_EXPIRATIONS_KEY,
        "-inf",
        now_ts,
    )

    expired_offer_ids: list[str] = []
    requeue_order_ids: list[str] = []
    expired_events: list[tuple[UUID, str, str]] = []
    stale_redis_ids: list[str] = []

    async with session_factory() as session:
        # Authoritative DB sweep covers both Redis-tracked and any missed PENDING offers.
        due_stmt = (
            select(DispatchOffer)
            .where(
                DispatchOffer.status == OfferStatus.PENDING,
                DispatchOffer.expires_at <= func.now(),
            )
            .with_for_update(skip_locked=True)
        )
        due_offers = (await session.execute(due_stmt)).scalars().all()

        now_dt = datetime.now(timezone.utc)
        due_id_set: set[str] = set()
        affected_order_ids: set[UUID] = set()

        for offer in due_offers:
            offer.status = OfferStatus.EXPIRED
            offer.responded_at = now_dt
            oid_str = str(offer.id)
            due_id_set.add(oid_str)
            expired_offer_ids.append(oid_str)
            affected_order_ids.add(offer.order_id)
            expired_events.append((offer.order_id, oid_str, str(offer.rider_id)))

        if affected_order_ids:
            ready_orders_stmt = select(Order.id).where(
                Order.id.in_(affected_order_ids),
                Order.status == OrderStatus.READY,
                Order.assigned_rider_id.is_(None),
            )
            requeue_order_ids = [
                str(row[0]) for row in (await session.execute(ready_orders_stmt)).all()
            ]

        await session.commit()

        # Reconcile any Redis ZSET members whose DB offers are already resolved or missing.
        orphan_candidates = [rid for rid in redis_due_ids if rid not in due_id_set]
        if orphan_candidates:
            orphan_uuids: list[UUID] = []
            for raw_id in orphan_candidates:
                try:
                    orphan_uuids.append(UUID(raw_id))
                except ValueError:
                    stale_redis_ids.append(raw_id)

            if orphan_uuids:
                resolved_stmt = select(DispatchOffer.id, DispatchOffer.status).where(
                    DispatchOffer.id.in_(orphan_uuids)
                )
                db_statuses = {
                    str(row[0]): row[1]
                    for row in (await session.execute(resolved_stmt)).all()
                }
                for oid in orphan_candidates:
                    status = db_statuses.get(oid)
                    if status is None or status != OfferStatus.PENDING:
                        stale_redis_ids.append(oid)

    all_to_remove = list(dict.fromkeys(expired_offer_ids + stale_redis_ids))
    if all_to_remove or requeue_order_ids:
        pipe = redis_client.pipeline(transaction=False)
        if all_to_remove:
            pipe.zrem(OFFERS_EXPIRATIONS_KEY, *all_to_remove)
        if requeue_order_ids:
            boosted_score = time.time() - PRIORITY_BOOST_SECONDS
            pipe.zadd(DISPATCH_QUEUE_KEY, {oid: boosted_score for oid in requeue_order_ids})
        await pipe.execute()

    iso_now = datetime.now(timezone.utc).isoformat()
    for order_id, offer_id_str, rider_id_str in expired_events:
        await publish_order_event(
            redis_client,
            order_id,
            {
                "event": "offer_expired",
                "order_id": str(order_id),
                "offer_id": offer_id_str,
                "rider_id": rider_id_str,
                "timestamp": iso_now,
            },
        )

    if expired_offer_ids:
        logger.info(
            "Expired %d offer(s) and re-enqueued %d order(s) with boosted priority",
            len(expired_offer_ids),
            len(requeue_order_ids),
        )
    return expired_offer_ids


async def run_offer_sweeper(
    redis_client: Redis,
    session_factory: async_sessionmaker[AsyncSession],
    stop_event: asyncio.Event | None = None,
    interval_seconds: float = SWEEP_INTERVAL_SECONDS,
) -> None:
    """Continuously sweep expired PENDING offers until stopped or cancelled."""
    logger.info("Offer sweeper started (interval=%.1fs)", interval_seconds)
    while True:
        if stop_event is not None and stop_event.is_set():
            break
        try:
            await sweep_expired_offers(redis_client, session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error during offer expiry sweep cycle")

        if stop_event is None:
            await asyncio.sleep(interval_seconds)
        else:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
                break
            except TimeoutError:
                continue
    logger.info("Offer sweeper stopped")
