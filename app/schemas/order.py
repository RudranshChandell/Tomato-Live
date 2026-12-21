"""Order request and response schemas."""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.models.entities import OrderStatus, PaymentStatus


class OrderCreateRequest(BaseModel):
    """Payload for idempotent order creation (POST /api/orders)."""

    restaurant_id: UUID
    items: list[dict[str, Any]] = Field(default_factory=list)
    total: Decimal | None = Field(default=None, ge=Decimal("0"))
    dropoff_lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    dropoff_lng: float | None = Field(default=None, ge=-180.0, le=180.0)

    @field_validator("items")
    @classmethod
    def validate_items_are_objects(cls, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Ensure each item entry is a JSON object."""
        if not isinstance(value, list):
            raise ValueError("items must be a list of objects")
        return value


class OrderStatusUpdateRequest(BaseModel):
    """Payload for POST /api/orders/{id}/status.

    ACCEPTED is accepted by the schema so that calling this endpoint for
    PLACED -> ACCEPTED returns 409 PAYMENT_REQUIRED per specification.
    """

    status: OrderStatus
    reason: str | None = Field(default=None, max_length=500)


class OrderResponse(BaseModel):
    """Serialized order representation returned by order endpoints."""

    id: UUID
    customer_id: UUID
    restaurant_id: UUID
    assigned_rider_id: UUID | None = None
    status: OrderStatus
    total: float
    items: list[dict[str, Any]]
    pickup_lat: float
    pickup_lng: float
    dropoff_lat: float
    dropoff_lng: float
    payment_status: PaymentStatus
    eta_seconds: int | None = None
    is_batched: bool = False
    ready_at: datetime | None = None
    picked_up_at: datetime | None = None
    delivered_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
