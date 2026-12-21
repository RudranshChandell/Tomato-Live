"""Rider location ingestion request and response schemas."""

from uuid import UUID

from pydantic import BaseModel, Field


class RiderLocationUpdateRequest(BaseModel):
    """Telemetry ping payload for POST /api/riders/{id}/location."""

    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)
    speed_kmh: float | None = Field(default=None, gt=0.0, le=200.0)
    heading: float | None = Field(default=None, ge=0.0, le=360.0)


class RiderLocationUpdateResponse(BaseModel):
    """Acknowledgement returned after pipelining rider telemetry to Redis."""

    rider_id: UUID
    lat: float
    lng: float
    speed_kmh: float
    heading: float
    updated_at: str
    active_orders_notified: int
