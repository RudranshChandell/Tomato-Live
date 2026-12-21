"""Raw-body HMAC-SHA256 payment webhook verification, replay deduplication, and PLACED->ACCEPTED."""

from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import time
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError
from app.core.redis import publish_order_event
from app.models.entities import Order, OrderEvent, OrderStatus, PaymentEvent, PaymentStatus
from app.schemas.payment import PaymentWebhookResponse

logger = logging.getLogger(__name__)


def _parse_signature_header(signature_header: str | None) -> tuple[int, str]:
    """Parse `X-Signature: t=<unix_seconds>,v1=<hex>` header strictly."""
    if not signature_header or not signature_header.strip():
        raise AppError(
            status_code=401,
            code="INVALID_SIGNATURE",
            message="Missing X-Signature webhook header",
        )

    parts: dict[str, str] = {}
    for segment in signature_header.split(","):
        if "=" not in segment:
            continue
        key, value = segment.split("=", 1)
        parts[key.strip()] = value.strip()

    raw_ts = parts.get("t")
    signature_v1 = parts.get("v1")
    if not raw_ts or not signature_v1 or not raw_ts.isdigit():
        raise AppError(
            status_code=401,
            code="INVALID_SIGNATURE",
            message="Malformed X-Signature header; expected t=<unix_seconds>,v1=<hex>",
        )

    return int(raw_ts), signature_v1


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    secret: str | None = None,
    now_ts: int | None = None,
) -> int:
    """Validate webhook timestamp freshness and constant-time HMAC-SHA256 signature."""
    timestamp, provided_v1 = _parse_signature_header(signature_header)
    current_ts = int(now_ts if now_ts is not None else time.time())

    if abs(current_ts - timestamp) > settings.WEBHOOK_TOLERANCE_SECONDS:
        raise AppError(
            status_code=401,
            code="STALE_WEBHOOK_TIMESTAMP",
            message="Webhook timestamp is outside the allowed replay tolerance window",
            details={
                "tolerance_seconds": settings.WEBHOOK_TOLERANCE_SECONDS,
                "skew_seconds": abs(current_ts - timestamp),
            },
        )

    signing_secret = secret if secret is not None else settings.PAYMENT_WEBHOOK_SECRET
    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    expected_v1 = hmac.new(
        signing_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_v1.lower(), provided_v1.lower()):
        raise AppError(
            status_code=401,
            code="INVALID_SIGNATURE",
            message="Webhook HMAC-SHA256 signature verification failed",
        )

    return timestamp


def compute_webhook_signature(
    raw_body: bytes,
    timestamp: int,
    secret: str | None = None,
) -> str:
    """Generate a valid `t=...,v1=...` webhook header (used by tests and simulators)."""
    signing_secret = secret if secret is not None else settings.PAYMENT_WEBHOOK_SECRET
    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    digest = hmac.new(
        signing_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    return f"t={timestamp},v1={digest}"


def _extract_order_id(payload: dict[str, Any]) -> UUID | None:
    """Extract order_id from nested provider payloads or flat event bodies."""
    candidate: Any = None
    data = payload.get("data")
    if isinstance(data, dict):
        obj = data.get("object")
        if isinstance(obj, dict) and obj.get("order_id"):
            candidate = obj.get("order_id")
        elif data.get("order_id"):
            candidate = data.get("order_id")
    if candidate is None:
        candidate = payload.get("order_id")

    if candidate is None:
        return None
    try:
        return UUID(str(candidate))
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Webhook order_id must be a valid UUID",
            details={"order_id": str(candidate)},
        ) from exc


async def process_payment_webhook(
    db: AsyncSession,
    redis_client: Redis,
    raw_body: bytes,
    signature_header: str | None,
) -> PaymentWebhookResponse:
    """Verify HMAC signature, deduplicate by event_id, and transition PLACED -> ACCEPTED."""
    verify_webhook_signature(raw_body=raw_body, signature_header=signature_header)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Webhook body must be valid UTF-8 JSON",
        ) from exc

    if not isinstance(payload, dict):
        raise AppError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Webhook JSON body must be an object",
        )

    event_id = payload.get("id")
    event_type = payload.get("type")
    if not isinstance(event_id, str) or not event_id.strip():
        raise AppError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Webhook payload is missing required string field 'id'",
        )
    if not isinstance(event_type, str) or not event_type.strip():
        raise AppError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Webhook payload is missing required string field 'type'",
        )

    event_id = event_id.strip()
    event_type = event_type.strip()
    order_id = _extract_order_id(payload)

    # Atomic replay deduplication via PostgreSQL unique constraint on event_id.
    dedupe_stmt = (
        pg_insert(PaymentEvent)
        .values(
            event_id=event_id,
            event_type=event_type,
            order_id=order_id,
            payload_json=payload,
        )
        .on_conflict_do_nothing(index_elements=["event_id"])
        .returning(PaymentEvent.id)
    )
    inserted_id = (await db.execute(dedupe_stmt)).scalar_one_or_none()
    if inserted_id is None:
        await db.rollback()
        return PaymentWebhookResponse(
            status="already_processed",
            event_id=event_id,
            order_id=str(order_id) if order_id else None,
        )

    now = datetime.now(timezone.utc)
    event_to_publish: dict[str, Any] | None = None
    resulting_order_status: str | None = None

    if event_type == "payment.succeeded":
        if order_id is None:
            await db.rollback()
            raise AppError(
                status_code=422,
                code="VALIDATION_ERROR",
                message="payment.succeeded event is missing 'order_id'",
            )

        order_stmt = select(Order).where(Order.id == order_id).with_for_update()
        order = (await db.execute(order_stmt)).scalar_one_or_none()
        if order is None:
            await db.rollback()
            raise AppError(
                status_code=404,
                code="NOT_FOUND",
                message="Order referenced by payment webhook not found",
                details={"order_id": str(order_id)},
            )

        order.payment_status = PaymentStatus.SUCCEEDED
        order.updated_at = now
        resulting_order_status = order.status.value

        if order.status == OrderStatus.PLACED:
            order.status = OrderStatus.ACCEPTED
            resulting_order_status = OrderStatus.ACCEPTED.value
            db.add(
                OrderEvent(
                    order_id=order.id,
                    from_status=OrderStatus.PLACED.value,
                    to_status=OrderStatus.ACCEPTED.value,
                    actor_id=event_id,
                    actor_role="payment_webhook",
                    event_metadata={
                        "event_id": event_id,
                        "event_type": event_type,
                    },
                )
            )
            event_to_publish = {
                "event": "status_update",
                "order_id": str(order.id),
                "from_status": OrderStatus.PLACED.value,
                "to_status": OrderStatus.ACCEPTED.value,
                "status": OrderStatus.ACCEPTED.value,
                "payment_status": PaymentStatus.SUCCEEDED.value,
                "event_id": event_id,
                "timestamp": now.isoformat(),
            }

    elif event_type == "payment.failed" and order_id is not None:
        order_stmt = select(Order).where(Order.id == order_id).with_for_update()
        order = (await db.execute(order_stmt)).scalar_one_or_none()
        if order is not None and order.status == OrderStatus.PLACED:
            order.payment_status = PaymentStatus.FAILED
            order.updated_at = now
            resulting_order_status = order.status.value
            db.add(
                OrderEvent(
                    order_id=order.id,
                    from_status=order.status.value,
                    to_status=order.status.value,
                    actor_id=event_id,
                    actor_role="payment_webhook",
                    event_metadata={
                        "event_id": event_id,
                        "event_type": event_type,
                        "payment_status": PaymentStatus.FAILED.value,
                    },
                )
            )

    await db.commit()

    if event_to_publish is not None and order_id is not None:
        await publish_order_event(redis_client, order_id, event_to_publish)

    return PaymentWebhookResponse(
        status="processed" if event_type in ("payment.succeeded", "payment.failed") else "ignored",
        event_id=event_id,
        order_id=str(order_id) if order_id else None,
        order_status=resulting_order_status,
    )
