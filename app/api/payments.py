"""Payment webhook endpoint secured by raw-body HMAC-SHA256 signatures."""

from fastapi import APIRouter, Depends, Header, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import get_redis
from app.schemas.payment import PaymentWebhookResponse
from app.services.payment_service import process_payment_webhook

router = APIRouter(prefix="/api/payments", tags=["payments"])


@router.post("/webhook", response_model=PaymentWebhookResponse)
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> PaymentWebhookResponse:
    """Verify raw-body HMAC-SHA256 signature, deduplicate event_id, and accept paid orders."""
    # Read exact raw bytes before any JSON parsing so HMAC matches byte-for-byte.
    raw_body = await request.body()
    return await process_payment_webhook(
        db=db,
        redis_client=redis_client,
        raw_body=raw_body,
        signature_header=x_signature,
    )
