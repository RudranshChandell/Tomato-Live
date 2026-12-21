"""Pydantic schemas and delay classification enum for AI support."""

import enum
from uuid import UUID

from pydantic import BaseModel, Field


class DelayReason(str, enum.Enum):
    """Deterministic delay classifications grounded strictly in DB/Redis state."""

    ON_TRACK = "ON_TRACK"
    PAYMENT_PENDING = "PAYMENT_PENDING"
    RESTAURANT_SLOW = "RESTAURANT_SLOW"
    NO_RIDER_AVAILABLE = "NO_RIDER_AVAILABLE"
    OFFER_TIMEOUTS = "OFFER_TIMEOUTS"
    RIDER_FAR = "RIDER_FAR"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class SupportAskRequest(BaseModel):
    """Request payload for POST /api/support/ask."""

    order_id: UUID
    question: str = Field(min_length=1, max_length=1000)


class SupportAskResponse(BaseModel):
    """Exact grounded response contract for POST /api/support/ask."""

    answer: str
    order_status: str
    delay_reason: DelayReason
    delay_minutes: int
    eta_seconds: int | None = None
    tools_called: list[str]
    grounded: bool = True
