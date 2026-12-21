"""Evaluation actor seeding request and response schemas."""

from uuid import UUID

from pydantic import BaseModel, Field


class GeoPoint(BaseModel):
    """Latitude/longitude anchor coordinate."""

    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)


class EvalActorsRequest(BaseModel):
    """Request body for POST /api/eval/actors."""

    riders: int = Field(default=0, ge=0, le=500)
    restaurants: int = Field(default=0, ge=0, le=100)
    customers: int = Field(default=0, ge=0, le=500)
    near: GeoPoint = Field(default_factory=lambda: GeoPoint(lat=12.9716, lng=77.5946))
    rider_capacity: int = Field(default=2, ge=1, le=10)


class EvalRiderActor(BaseModel):
    """Seeded rider identity, token, and capacity."""

    id: UUID
    token: str
    capacity: int


class EvalSimpleActor(BaseModel):
    """Seeded restaurant or customer identity and token."""

    id: UUID
    token: str


class EvalActorsResponse(BaseModel):
    """Exact response contract for POST /api/eval/actors."""

    riders: list[EvalRiderActor]
    restaurants: list[EvalSimpleActor]
    customers: list[EvalSimpleActor]
