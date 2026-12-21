"""Payment webhook response schema."""

from pydantic import BaseModel


class PaymentWebhookResponse(BaseModel):
    """Response envelope returned by POST /api/payments/webhook."""

    status: str
    event_id: str | None = None
    order_id: str | None = None
    order_status: str | None = None
