"""Dispatch candidate search, surge scoring, route batching, and atomic offer resolution."""

from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any
from uuid import UUID, uuid4

from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError
from app.core.redis import (
    DISPATCH_QUEUE_KEY,
    OFFERS_EXPIRATIONS_KEY,
    RIDERS_GEO_KEY,
    publish_order_event,
    rider_active_orders_key,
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
    OrderEvent,
    OrderStatus,
    Rider,
)
from app.schemas.rider import OfferAcceptResponse, OfferItem, OfferRejectResponse
from app.services.location_service import (
    bearing_degrees,
    calculate_order_eta_seconds,
    get_rider_location_from_redis,
    haversine_km,
)

logger = logging.getLogger(__name__)

RADIUS_TIERS_KM = (3, 7, 15, 30)
SURGE_RADIUS_TIERS_KM = (7, 15, 30)
SURGE_THRESHOLD = 1.5
BATCH_PICKUP_MAX_KM = 1.5
BATCH_BEARING_MAX_DEG = 45.0
NO_CANDIDATE_BACKOFF_SECONDS = 2.0


def _angular_diff_degrees(angle_a: float, angle_b: float) -> float:
    """Smallest angular separation between two compass bearings in [0, 180]."""
    diff = abs(angle_a - angle_b) % 360.0
    return min(diff, 360.0 - diff)


async def calculate_surge_multiplier(
    redis_client: Redis,
    lat: float,
    lng: float,
) -> dict[str, Any]:
    """Compute demand/supply surge multiplier for the ~2 km zone bucket."""
    bucket = zone_bucket(lat, lng)
    pipe = redis_client.pipeline(transaction=False)
    pipe.scard(zone_demand_key(bucket))
    pipe.scard(zone_supply_key(bucket))
    demand, supply = await pipe.execute()

    demand_i = int(demand or 0)
    supply_i = int(supply or 0)
    if supply_i == 0:
        multiplier = 2.0 if demand_i > 0 else 1.0
    else:
        ratio = demand_i / supply_i
        multiplier = round(min(3.0, max(1.0, ratio)), 2)

    return {
        "bucket": bucket,
        "demand": demand_i,
        "supply": supply_i,
        "surge_multiplier": multiplier,
    }


async def find_best_candidate_rider(
    db: AsyncSession,
    redis_client: Redis,
    order: Order,
) -> tuple[UUID, float, bool] | None:
    """Find the best dispatchable rider using tiered Redis GEO search and route batching.

    Returns `(rider_id, distance_meters, is_batched)` or `None` if no rider is eligible.
    """
    surge = await calculate_surge_multiplier(redis_client, order.pickup_lat, order.pickup_lng)
    radius_tiers = (
        SURGE_RADIUS_TIERS_KM
        if surge["surge_multiplier"] > SURGE_THRESHOLD
        else RADIUS_TIERS_KM
    )

    new_bearing = bearing_degrees(
        order.pickup_lat,
        order.pickup_lng,
        order.dropoff_lat,
        order.dropoff_lng,
    )

    for radius_km in radius_tiers:
        raw_candidates = await redis_client.geosearch(
            RIDERS_GEO_KEY,
            longitude=order.pickup_lng,
            latitude=order.pickup_lat,
            radius=radius_km,
            unit="km",
            sort="ASC",
            count=30,
            withdist=True,
        )
        if not raw_candidates:
            continue

        distance_by_id: dict[UUID, float] = {}
        ordered_ids: list[UUID] = []
        for entry in raw_candidates:
            member, dist_km = entry[0], entry[1]
            try:
                rid = UUID(str(member))
            except ValueError:
                continue
            if rid not in distance_by_id:
                distance_by_id[rid] = float(dist_km) * 1000.0
                ordered_ids.append(rid)

        if not ordered_ids:
            continue

        # Single DB query filtering online status, capacity, and prior offer exclusions.
        excluded_offer_exists = (
            select(DispatchOffer.id)
            .where(
                DispatchOffer.order_id == order.id,
                DispatchOffer.rider_id == Rider.id,
                DispatchOffer.status.in_((OfferStatus.EXPIRED, OfferStatus.REJECTED)),
            )
            .exists()
        )
        eligible_stmt = select(Rider.id, Rider.active_order_count, Rider.capacity).where(
            Rider.id.in_(ordered_ids),
            Rider.is_online.is_(True),
            Rider.active_order_count < Rider.capacity,
            ~excluded_offer_exists,
        )
        eligible_rows = (await db.execute(eligible_stmt)).all()
        if not eligible_rows:
            continue

        eligible_map = {row[0]: (row[1], row[2]) for row in eligible_rows}

        # 1. Prefer nearest idle rider (active_order_count == 0).
        batch_candidates: list[UUID] = []
        for rid in ordered_ids:
            info = eligible_map.get(rid)
            if info is None:
                continue
            active_count, _capacity = info
            if active_count == 0:
                return rid, distance_by_id[rid], False
            if active_count == 1:
                batch_candidates.append(rid)

        # 2. Route batching fallback: rider with 1 active order on a compatible heading.
        if batch_candidates:
            active_stmt = (
                select(
                    OrderAssignment.rider_id,
                    Order.pickup_lat,
                    Order.pickup_lng,
                    Order.dropoff_lat,
                    Order.dropoff_lng,
                )
                .join(Order, OrderAssignment.order_id == Order.id)
                .where(
                    OrderAssignment.rider_id.in_(batch_candidates),
                    OrderAssignment.status == AssignmentStatus.ACTIVE,
                )
            )
            active_by_rider: dict[UUID, tuple[float, float, float, float]] = {}
            for row in (await db.execute(active_stmt)).all():
                active_by_rider[row[0]] = (row[1], row[2], row[3], row[4])

            for rid in batch_candidates:
                active_coords = active_by_rider.get(rid)
                if active_coords is None:
                    continue
                act_plat, act_plng, act_dlat, act_dlng = active_coords
                pickup_dist_km = haversine_km(
                    order.pickup_lat,
                    order.pickup_lng,
                    act_plat,
                    act_plng,
                )
                if pickup_dist_km > BATCH_PICKUP_MAX_KM:
                    continue
                active_bearing = bearing_degrees(act_plat, act_plng, act_dlat, act_dlng)
                if _angular_diff_degrees(new_bearing, active_bearing) <= BATCH_BEARING_MAX_DEG:
                    return rid, distance_by_id[rid], True

    return None


async def dispatch_single_order(
    db: AsyncSession,
    redis_client: Redis,
    order_id: UUID,
    offer_timeout_seconds: int | None = None,
) -> str:
    """Attempt to extend one PENDING offer for a READY unassigned order.

    Returns one of: `"offered"`, `"skipped"`, `"already_offered"`, `"requeued"`.
    """
    order_stmt = (
        select(Order)
        .where(
            Order.id == order_id,
            Order.status == OrderStatus.READY,
            Order.assigned_rider_id.is_(None),
        )
        .with_for_update(skip_locked=True)
    )
    order = (await db.execute(order_stmt)).scalar_one_or_none()
    if order is None:
        return "skipped"

    existing_pending = (
        await db.execute(
            select(DispatchOffer.id).where(
                DispatchOffer.order_id == order.id,
                DispatchOffer.status == OfferStatus.PENDING,
            )
        )
    ).scalar_one_or_none()
    if existing_pending is not None:
        return "already_offered"

    candidate = await find_best_candidate_rider(db=db, redis_client=redis_client, order=order)
    if candidate is None:
        await db.rollback()
        await redis_client.zadd(
            DISPATCH_QUEUE_KEY,
            {str(order.id): time.time() + NO_CANDIDATE_BACKOFF_SECONDS},
        )
        return "requeued"

    rider_id, distance_meters, is_batched = candidate
    timeout = (
        offer_timeout_seconds
        if offer_timeout_seconds is not None
        else settings.OFFER_TIMEOUT_SECONDS
    )
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=timeout)
    offer = DispatchOffer(
        id=uuid4(),
        order_id=order.id,
        rider_id=rider_id,
        status=OfferStatus.PENDING,
        offered_at=now,
        expires_at=expires_at,
        distance_meters=distance_meters,
    )
    db.add(offer)

    try:
        await db.commit()
    except IntegrityError:
        # Partial unique index uq_pending_offer_per_order prevented duplicate PENDING offer.
        await db.rollback()
        return "already_offered"

    expires_unix = expires_at.timestamp()
    await redis_client.zadd(OFFERS_EXPIRATIONS_KEY, {str(offer.id): expires_unix})
    await publish_order_event(
        redis_client,
        order.id,
        {
            "event": "offer_created",
            "order_id": str(order.id),
            "offer_id": str(offer.id),
            "rider_id": str(rider_id),
            "distance_meters": round(distance_meters, 1),
            "is_batched": is_batched,
            "expires_at": expires_at.isoformat(),
            "timestamp": now.isoformat(),
        },
    )
    return "offered"


async def get_pending_offers_for_rider(
    db: AsyncSession,
    rider_id: UUID,
) -> list[OfferItem]:
    """Return active, unexpired PENDING offers assigned to the given rider."""
    stmt = (
        select(DispatchOffer.id, DispatchOffer.order_id)
        .where(
            DispatchOffer.rider_id == rider_id,
            DispatchOffer.status == OfferStatus.PENDING,
            DispatchOffer.expires_at > func.now(),
        )
        .order_by(DispatchOffer.offered_at.asc())
    )
    rows = (await db.execute(stmt)).all()
    return [OfferItem(offer_id=row[0], order_id=row[1]) for row in rows]


async def _diagnose_unresolved_offer(
    db: AsyncSession,
    offer_id: UUID,
    rider_id: UUID,
) -> AppError:
    """Return the exact domain error when an atomic offer claim matches 0 rows."""
    stmt = select(
        DispatchOffer.rider_id,
        DispatchOffer.status,
        DispatchOffer.expires_at,
        func.now().label("db_now"),
    ).where(DispatchOffer.id == offer_id)
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        return AppError(
            status_code=404,
            code="NOT_FOUND",
            message="Dispatch offer not found",
            details={"offer_id": str(offer_id)},
        )
    owner_id, offer_status, expires_at, db_now = row
    if owner_id != rider_id:
        return AppError(
            status_code=403,
            code="FORBIDDEN",
            message="Dispatch offer does not belong to this rider",
        )
    if offer_status == OfferStatus.EXPIRED or (
        offer_status == OfferStatus.PENDING and expires_at <= db_now
    ):
        return AppError(
            status_code=409,
            code="OFFER_EXPIRED",
            message="Dispatch offer has expired and can no longer be accepted or rejected",
            details={"offer_id": str(offer_id)},
        )
    return AppError(
        status_code=409,
        code="OFFER_ALREADY_RESOLVED",
        message=f"Dispatch offer is already resolved with status {offer_status.value}",
        details={"offer_id": str(offer_id), "status": offer_status.value},
    )


async def accept_offer(
    db: AsyncSession,
    redis_client: Redis,
    rider_id: UUID,
    offer_id: UUID,
) -> OfferAcceptResponse:
    """Atomically accept a dispatch offer inside ONE strictly ordered DB transaction."""
    # Pre-read live Redis coordinates before opening row locks so no network I/O blocks locks.
    live_loc = await get_rider_location_from_redis(redis_client, rider_id)

    # 1. Atomically claim the offer ONLY if pending and unexpired by database clock.
    claim_stmt = (
        update(DispatchOffer)
        .where(
            DispatchOffer.id == offer_id,
            DispatchOffer.rider_id == rider_id,
            DispatchOffer.status == OfferStatus.PENDING,
            DispatchOffer.expires_at > func.now(),
        )
        .values(status=OfferStatus.ACCEPTED, responded_at=func.now())
        .returning(DispatchOffer.order_id)
    )
    order_id = (await db.execute(claim_stmt)).scalar_one_or_none()
    if order_id is None:
        err = await _diagnose_unresolved_offer(db, offer_id, rider_id)
        await db.rollback()
        raise err

    # 2. Atomically reserve rider capacity guarded by active_order_count < capacity.
    rider_stmt = (
        update(Rider)
        .where(Rider.id == rider_id, Rider.active_order_count < Rider.capacity)
        .values(active_order_count=Rider.active_order_count + 1)
        .returning(
            Rider.active_order_count,
            Rider.last_lat,
            Rider.last_lng,
            Rider.last_speed_kmh,
        )
    )
    rider_row = (await db.execute(rider_stmt)).one_or_none()
    if rider_row is None:
        await db.rollback()
        raise AppError(
            status_code=409,
            code="RIDER_AT_CAPACITY",
            message="Rider has reached maximum active order capacity",
            details={"rider_id": str(rider_id)},
        )

    new_active_count, db_lat, db_lng, db_speed = rider_row
    is_batched = int(new_active_count) > 1

    # 3. Insert active assignment (protected by partial unique index uq_active_assignment_per_order).
    assignment_id = uuid4()
    db.add(
        OrderAssignment(
            id=assignment_id,
            order_id=order_id,
            rider_id=rider_id,
            offer_id=offer_id,
            status=AssignmentStatus.ACTIVE,
            is_batched=is_batched,
        )
    )
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            status_code=409,
            code="ORDER_ALREADY_ASSIGNED",
            message="Order already has an active rider assignment",
            details={"order_id": str(order_id)},
        ) from exc

    # 4. Update order assignment fields and append immutable audit event.
    order_stmt = select(Order).where(Order.id == order_id).with_for_update()
    order = (await db.execute(order_stmt)).scalar_one_or_none()
    if order is None or order.status != OrderStatus.READY or order.assigned_rider_id is not None:
        await db.rollback()
        raise AppError(
            status_code=409,
            code="ORDER_ALREADY_ASSIGNED"
            if (order is not None and order.assigned_rider_id is not None)
            else "INVALID_STATE_TRANSITION",
            message="Order is no longer available for rider assignment",
            details={"order_id": str(order_id)},
        )

    lat = live_loc["lat"] if live_loc is not None else db_lat
    lng = live_loc["lng"] if live_loc is not None else db_lng
    speed_kmh = live_loc["speed_kmh"] if live_loc is not None else float(db_speed or 24.0)

    eta_seconds: int | None = None
    if lat is not None and lng is not None:
        eta_seconds = calculate_order_eta_seconds(
            order=order,
            rider_lat=float(lat),
            rider_lng=float(lng),
            speed_kmh=speed_kmh,
        )

    now = datetime.now(timezone.utc)
    order.assigned_rider_id = rider_id
    order.is_batched = is_batched
    order.eta_seconds = eta_seconds
    order.updated_at = now

    db.add(
        OrderEvent(
            order_id=order.id,
            from_status=order.status.value,
            to_status=order.status.value,
            actor_id=str(rider_id),
            actor_role="rider",
            event_metadata={
                "event": "rider_assigned",
                "offer_id": str(offer_id),
                "assignment_id": str(assignment_id),
                "rider_id": str(rider_id),
                "is_batched": is_batched,
                "eta_seconds": eta_seconds,
            },
        )
    )

    await db.commit()

    # Post-commit Redis synchronization and SSE event emission.
    try:
        pipe = redis_client.pipeline(transaction=False)
        pipe.zrem(OFFERS_EXPIRATIONS_KEY, str(offer_id))
        pipe.zrem(DISPATCH_QUEUE_KEY, str(order_id))
        pipe.sadd(rider_active_orders_key(rider_id), str(order_id))
        await pipe.execute()
    except Exception:
        logger.exception("Post-commit Redis sync failed after accepting offer %s", offer_id)

    await publish_order_event(
        redis_client,
        order_id,
        {
            "event": "rider_assigned",
            "order_id": str(order_id),
            "rider_id": str(rider_id),
            "offer_id": str(offer_id),
            "assignment_id": str(assignment_id),
            "is_batched": is_batched,
            "eta_seconds": eta_seconds,
            "timestamp": now.isoformat(),
        },
    )

    return OfferAcceptResponse(
        offer_id=offer_id,
        order_id=order_id,
        rider_id=rider_id,
        assignment_id=assignment_id,
        is_batched=is_batched,
        eta_seconds=eta_seconds,
    )


async def reject_offer(
    db: AsyncSession,
    redis_client: Redis,
    rider_id: UUID,
    offer_id: UUID,
) -> OfferRejectResponse:
    """Reject a pending offer and immediately re-enqueue the order with boosted priority."""
    stmt = (
        update(DispatchOffer)
        .where(
            DispatchOffer.id == offer_id,
            DispatchOffer.rider_id == rider_id,
            DispatchOffer.status == OfferStatus.PENDING,
            DispatchOffer.expires_at > func.now(),
        )
        .values(status=OfferStatus.REJECTED, responded_at=func.now())
        .returning(DispatchOffer.order_id)
    )
    order_id = (await db.execute(stmt)).scalar_one_or_none()
    if order_id is None:
        err = await _diagnose_unresolved_offer(db, offer_id, rider_id)
        await db.rollback()
        raise err

    await db.commit()

    # Remove expired/rejected offer tracking and boost order priority for immediate re-offer.
    pipe = redis_client.pipeline(transaction=False)
    pipe.zrem(OFFERS_EXPIRATIONS_KEY, str(offer_id))
    pipe.zadd(DISPATCH_QUEUE_KEY, {str(order_id): time.time() - 10.0})
    await pipe.execute()

    await publish_order_event(
        redis_client,
        order_id,
        {
            "event": "offer_rejected",
            "order_id": str(order_id),
            "offer_id": str(offer_id),
            "rider_id": str(rider_id),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )

    return OfferRejectResponse(offer_id=offer_id, order_id=order_id)
