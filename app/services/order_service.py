"""Order creation (idempotent), retrieval, and strict transactional state machine."""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import logging
import time
from typing import Any
from uuid import UUID, uuid4

from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.redis import (
    DISPATCH_QUEUE_KEY,
    OFFERS_EXPIRATIONS_KEY,
    publish_order_event,
    rider_active_orders_key,
    zone_bucket,
    zone_demand_key,
)
from app.core.security import AuthenticatedUser
from app.models.entities import (
    AssignmentStatus,
    DispatchOffer,
    IdempotencyKey,
    OfferStatus,
    Order,
    OrderAssignment,
    OrderEvent,
    OrderStatus,
    PaymentStatus,
    Restaurant,
    Rider,
    UserRole,
)
from app.schemas.order import OrderCreateRequest, OrderResponse

logger = logging.getLogger(__name__)

# Allowed transitions via POST /api/orders/{id}/status.
# PLACED -> ACCEPTED is intentionally handled as a special 409 PAYMENT_REQUIRED error.
ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PLACED: frozenset({OrderStatus.CANCELLED}),
    OrderStatus.ACCEPTED: frozenset({OrderStatus.READY, OrderStatus.CANCELLED}),
    OrderStatus.READY: frozenset({OrderStatus.PICKED_UP, OrderStatus.CANCELLED}),
    OrderStatus.PICKED_UP: frozenset({OrderStatus.DELIVERED}),
    OrderStatus.DELIVERED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
}

_DEFAULT_DROPOFF_OFFSET_DEG = 0.005


def _quantize_money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _compute_order_total(request: OrderCreateRequest) -> Decimal:
    """Use explicit total when provided; otherwise sum line items safely."""
    if request.total is not None:
        return _quantize_money(request.total)

    total = Decimal("0.00")
    for item in request.items:
        raw_price = item.get("price", item.get("unit_price", 0))
        raw_qty = item.get("quantity", item.get("qty", 1))
        try:
            price = Decimal(str(raw_price))
            qty = Decimal(str(raw_qty))
        except (InvalidOperation, ValueError) as exc:
            raise AppError(
                status_code=422,
                code="VALIDATION_ERROR",
                message="Order item price and quantity must be numeric",
                details={"item": item},
            ) from exc
        if price < 0 or qty < 0:
            raise AppError(
                status_code=422,
                code="VALIDATION_ERROR",
                message="Order item price and quantity must be non-negative",
                details={"item": item},
            )
        total += price * qty
    return _quantize_money(total)


def compute_request_hash(request: OrderCreateRequest) -> str:
    """Hash canonical sorted JSON representation of an order creation payload."""
    canonical_payload: dict[str, Any] = {
        "restaurant_id": str(request.restaurant_id),
        "items": request.items,
        "total": str(_quantize_money(request.total)) if request.total is not None else None,
        "dropoff_lat": request.dropoff_lat,
        "dropoff_lng": request.dropoff_lng,
    }
    encoded = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def serialize_order(order: Order) -> dict[str, Any]:
    """Convert an Order ORM model into a JSON-serializable response dictionary."""
    response = OrderResponse(
        id=order.id,
        customer_id=order.customer_id,
        restaurant_id=order.restaurant_id,
        assigned_rider_id=order.assigned_rider_id,
        status=order.status,
        total=float(_quantize_money(Decimal(str(order.total)))),
        items=list(order.items or []),
        pickup_lat=order.pickup_lat,
        pickup_lng=order.pickup_lng,
        dropoff_lat=order.dropoff_lat,
        dropoff_lng=order.dropoff_lng,
        payment_status=order.payment_status,
        eta_seconds=order.eta_seconds,
        is_batched=order.is_batched,
        ready_at=order.ready_at,
        picked_up_at=order.picked_up_at,
        delivered_at=order.delivered_at,
        created_at=order.created_at,
        updated_at=order.updated_at,
    )
    return response.model_dump(mode="json")


async def _fetch_existing_idempotency_key(
    db: AsyncSession,
    idempotency_key: str,
    actor_id: UUID,
) -> IdempotencyKey | None:
    stmt = select(IdempotencyKey).where(
        IdempotencyKey.key == idempotency_key,
        IdempotencyKey.actor_id == actor_id,
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


def _resolve_idempotent_record(
    record: IdempotencyKey,
    request_hash: str,
) -> dict[str, Any]:
    if record.request_hash != request_hash:
        raise AppError(
            status_code=409,
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key was already used with a different request payload",
            details={"key": record.key},
        )
    return record.response_json


async def create_order_idempotent(
    db: AsyncSession,
    actor: AuthenticatedUser,
    idempotency_key: str,
    request: OrderCreateRequest,
) -> tuple[dict[str, Any], bool]:
    """Create an order idempotently inside a single DB transaction.

    Returns `(response_dict, created)` where `created` is True for a new order (201)
    and False for an idempotent replay (200).
    """
    request_hash = compute_request_hash(request)

    existing = await _fetch_existing_idempotency_key(db, idempotency_key, actor.id)
    if existing is not None:
        return _resolve_idempotent_record(existing, request_hash), False

    restaurant = await db.get(Restaurant, request.restaurant_id)
    if restaurant is None:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message="Restaurant not found",
            details={"restaurant_id": str(request.restaurant_id)},
        )

    total = _compute_order_total(request)
    dropoff_lat = (
        request.dropoff_lat
        if request.dropoff_lat is not None
        else restaurant.lat + _DEFAULT_DROPOFF_OFFSET_DEG
    )
    dropoff_lng = (
        request.dropoff_lng
        if request.dropoff_lng is not None
        else restaurant.lng + _DEFAULT_DROPOFF_OFFSET_DEG
    )

    now = datetime.now(timezone.utc)
    order = Order(
        id=uuid4(),
        customer_id=actor.id,
        restaurant_id=restaurant.id,
        status=OrderStatus.PLACED,
        total=total,
        items=request.items,
        pickup_lat=restaurant.lat,
        pickup_lng=restaurant.lng,
        dropoff_lat=dropoff_lat,
        dropoff_lng=dropoff_lng,
        payment_status=PaymentStatus.PENDING,
        created_at=now,
        updated_at=now,
    )
    db.add(order)
    await db.flush()

    response_payload = serialize_order(order)

    db.add(
        OrderEvent(
            order_id=order.id,
            from_status=None,
            to_status=OrderStatus.PLACED.value,
            actor_id=str(actor.id),
            actor_role=actor.role,
            event_metadata={"idempotency_key": idempotency_key},
        )
    )
    db.add(
        IdempotencyKey(
            id=uuid4(),
            key=idempotency_key,
            actor_id=actor.id,
            request_hash=request_hash,
            order_id=order.id,
            response_json=response_payload,
        )
    )

    try:
        await db.commit()
    except IntegrityError:
        # Handle concurrent duplicate submissions racing on uq_idempotency_key_actor.
        await db.rollback()
        raced = await _fetch_existing_idempotency_key(db, idempotency_key, actor.id)
        if raced is not None:
            return _resolve_idempotent_record(raced, request_hash), False
        raise

    return response_payload, True


async def authorize_order_access(
    db: AsyncSession,
    order_id: UUID,
    actor: AuthenticatedUser,
) -> Order:
    """Load an order and enforce role/ownership authorization."""
    order = await db.get(Order, order_id)
    if order is None:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message="Order not found",
            details={"order_id": str(order_id)},
        )

    if actor.role == UserRole.ADMIN.value:
        return order

    if actor.role == UserRole.CUSTOMER.value and order.customer_id == actor.id:
        return order

    if actor.role == UserRole.RESTAURANT.value:
        restaurant = await db.get(Restaurant, order.restaurant_id)
        if restaurant is not None and restaurant.owner_user_id == actor.id:
            return order

    if actor.role == UserRole.RIDER.value:
        if order.assigned_rider_id == actor.id:
            return order
        # Allow a rider holding an active PENDING offer for this order to inspect it.
        pending_offer_stmt = select(DispatchOffer.id).where(
            DispatchOffer.order_id == order.id,
            DispatchOffer.rider_id == actor.id,
            DispatchOffer.status == OfferStatus.PENDING,
            DispatchOffer.expires_at > datetime.now(timezone.utc),
        )
        pending_offer = (await db.execute(pending_offer_stmt)).scalar_one_or_none()
        if pending_offer is not None:
            return order

    raise AppError(
        status_code=403,
        code="FORBIDDEN",
        message="You are not authorized to view this order",
        details={"order_id": str(order_id)},
    )


async def get_order_for_actor(
    db: AsyncSession,
    order_id: UUID,
    actor: AuthenticatedUser,
) -> dict[str, Any]:
    """Fetch an order with role/ownership authorization enforcement."""
    order = await authorize_order_access(db=db, order_id=order_id, actor=actor)
    return serialize_order(order)


async def transition_order_status(
    db: AsyncSession,
    redis_client: Redis,
    order_id: UUID,
    target_status: OrderStatus,
    actor: AuthenticatedUser,
    reason: str | None = None,
) -> dict[str, Any]:
    """Apply a strict, row-locked order status transition and emit Redis side effects."""
    stmt = select(Order).where(Order.id == order_id).with_for_update()
    order = (await db.execute(stmt)).scalar_one_or_none()
    if order is None:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message="Order not found",
            details={"order_id": str(order_id)},
        )

    current_status = order.status

    # PLACED -> ACCEPTED is exclusively owned by the verified payment webhook.
    if target_status == OrderStatus.ACCEPTED:
        if current_status == OrderStatus.PLACED:
            raise AppError(
                status_code=409,
                code="PAYMENT_REQUIRED",
                message="Order must be accepted via verified payment webhook before status change",
                details={"order_id": str(order_id), "current_status": current_status.value},
            )
        raise AppError(
            status_code=409,
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot transition order from {current_status.value} to {target_status.value}",
            details={"from": current_status.value, "to": target_status.value},
        )

    if target_status not in ALLOWED_TRANSITIONS.get(current_status, frozenset()):
        raise AppError(
            status_code=409,
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot transition order from {current_status.value} to {target_status.value}",
            details={"from": current_status.value, "to": target_status.value},
        )

    now = datetime.now(timezone.utc)
    expired_offer_ids: list[str] = []
    released_rider_id: UUID | None = None
    completed_rider_id: UUID | None = None

    if target_status == OrderStatus.READY:
        if actor.role != UserRole.ADMIN.value:
            restaurant = await db.get(Restaurant, order.restaurant_id)
            if (
                actor.role != UserRole.RESTAURANT.value
                or restaurant is None
                or restaurant.owner_user_id != actor.id
            ):
                raise AppError(
                    status_code=403,
                    code="FORBIDDEN",
                    message="Only the owning restaurant or admin can mark an order READY",
                )
        order.ready_at = now

    elif target_status == OrderStatus.PICKED_UP:
        if actor.role != UserRole.ADMIN.value and (
            actor.role != UserRole.RIDER.value or order.assigned_rider_id != actor.id
        ):
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Only the assigned rider or admin can mark an order PICKED_UP",
            )
        order.picked_up_at = now

    elif target_status == OrderStatus.DELIVERED:
        if actor.role != UserRole.ADMIN.value and (
            actor.role != UserRole.RIDER.value or order.assigned_rider_id != actor.id
        ):
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Only the assigned rider or admin can mark an order DELIVERED",
            )
        order.delivered_at = now
        if order.assigned_rider_id is not None:
            completed_rider_id = order.assigned_rider_id
            await db.execute(
                update(OrderAssignment)
                .where(
                    OrderAssignment.order_id == order.id,
                    OrderAssignment.status == AssignmentStatus.ACTIVE,
                )
                .values(status=AssignmentStatus.COMPLETED, completed_at=now)
            )
            await db.execute(
                update(Rider)
                .where(Rider.id == order.assigned_rider_id)
                .values(
                    active_order_count=func.greatest(Rider.active_order_count - 1, 0),
                )
            )

    elif target_status == OrderStatus.CANCELLED:
        allowed_cancel = actor.role == UserRole.ADMIN.value
        if not allowed_cancel and actor.role == UserRole.CUSTOMER.value:
            allowed_cancel = order.customer_id == actor.id
        if not allowed_cancel and actor.role == UserRole.RESTAURANT.value:
            restaurant = await db.get(Restaurant, order.restaurant_id)
            allowed_cancel = restaurant is not None and restaurant.owner_user_id == actor.id
        if not allowed_cancel:
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="You are not authorized to cancel this order",
            )

        # Expire any PENDING offer and release active rider assignment atomically.
        pending_offers_result = await db.execute(
            update(DispatchOffer)
            .where(
                DispatchOffer.order_id == order.id,
                DispatchOffer.status == OfferStatus.PENDING,
            )
            .values(status=OfferStatus.EXPIRED, responded_at=now)
            .returning(DispatchOffer.id)
        )
        expired_offer_ids = [str(row[0]) for row in pending_offers_result.all()]

        if order.assigned_rider_id is not None:
            released_rider_id = order.assigned_rider_id
            await db.execute(
                update(OrderAssignment)
                .where(
                    OrderAssignment.order_id == order.id,
                    OrderAssignment.status == AssignmentStatus.ACTIVE,
                )
                .values(status=AssignmentStatus.CANCELLED, completed_at=now)
            )
            await db.execute(
                update(Rider)
                .where(Rider.id == released_rider_id)
                .values(
                    active_order_count=func.greatest(Rider.active_order_count - 1, 0),
                )
            )
            order.assigned_rider_id = None

    order.status = target_status
    order.updated_at = now

    event_metadata: dict[str, Any] = {}
    if reason:
        event_metadata["reason"] = reason

    db.add(
        OrderEvent(
            order_id=order.id,
            from_status=current_status.value,
            to_status=target_status.value,
            actor_id=str(actor.id),
            actor_role=actor.role,
            event_metadata=event_metadata,
        )
    )

    await db.commit()
    await db.refresh(order)

    # All Redis side effects occur STRICTLY after the Postgres commit succeeds.
    bucket = zone_bucket(order.pickup_lat, order.pickup_lng)
    try:
        pipe = redis_client.pipeline(transaction=False)
        if target_status == OrderStatus.READY:
            pipe.zadd(DISPATCH_QUEUE_KEY, {str(order.id): time.time()})
            pipe.sadd(zone_demand_key(bucket), str(order.id))
        elif target_status == OrderStatus.DELIVERED:
            pipe.srem(zone_demand_key(bucket), str(order.id))
            if completed_rider_id is not None:
                pipe.srem(rider_active_orders_key(completed_rider_id), str(order.id))
        elif target_status == OrderStatus.CANCELLED:
            pipe.zrem(DISPATCH_QUEUE_KEY, str(order.id))
            pipe.srem(zone_demand_key(bucket), str(order.id))
            if released_rider_id is not None:
                pipe.srem(rider_active_orders_key(released_rider_id), str(order.id))
            if expired_offer_ids:
                pipe.zrem(OFFERS_EXPIRATIONS_KEY, *expired_offer_ids)
        await pipe.execute()
    except Exception:
        logger.exception("Post-commit Redis sync failed for order %s", order.id)

    await publish_order_event(
        redis_client,
        order.id,
        {
            "event": "status_update",
            "order_id": str(order.id),
            "from_status": current_status.value,
            "to_status": target_status.value,
            "status": target_status.value,
            "actor_id": str(actor.id),
            "actor_role": actor.role,
            "reason": reason,
            "timestamp": now.isoformat(),
        },
    )

    return serialize_order(order)
