"""Rider endpoints: high-frequency Redis GEO location ingestion and offer resolution."""

from uuid import UUID

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.errors import AppError
from app.core.redis import get_redis
from app.core.security import AuthenticatedUser, require_roles
from app.models.entities import UserRole
from app.schemas.rider import (
    OfferAcceptResponse,
    OfferRejectResponse,
    RiderLocationUpdateRequest,
    RiderLocationUpdateResponse,
    RiderOffersResponse,
)
from app.services.dispatch_service import (
    accept_offer,
    get_pending_offers_for_rider,
    reject_offer,
)
from app.services.location_service import ingest_rider_location

router = APIRouter(prefix="/api/riders", tags=["riders"])


def _assert_rider_access(current_user: AuthenticatedUser, rider_id: UUID) -> None:
    if current_user.role != UserRole.ADMIN.value and current_user.id != rider_id:
        raise AppError(
            status_code=403,
            code="FORBIDDEN",
            message="Riders may only access their own resources",
        )


@router.post("/{rider_id}/location", response_model=RiderLocationUpdateResponse)
async def update_rider_location(
    rider_id: UUID,
    payload: RiderLocationUpdateRequest,
    current_user: AuthenticatedUser = Depends(
        require_roles(UserRole.RIDER.value, UserRole.ADMIN.value)
    ),
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> RiderLocationUpdateResponse:
    """Ingest a rider telemetry ping directly into Redis GEO/ZSET/Hash pipelines."""
    _assert_rider_access(current_user, rider_id)
    return await ingest_rider_location(
        db=db,
        redis_client=redis_client,
        rider_id=rider_id,
        payload=payload,
    )


@router.get("/{rider_id}/offers", response_model=RiderOffersResponse)
async def list_rider_offers(
    rider_id: UUID,
    current_user: AuthenticatedUser = Depends(
        require_roles(UserRole.RIDER.value, UserRole.ADMIN.value)
    ),
    db: AsyncSession = Depends(get_db),
) -> RiderOffersResponse:
    """Return strictly unexpired PENDING offers assigned to this rider."""
    _assert_rider_access(current_user, rider_id)
    offers = await get_pending_offers_for_rider(db=db, rider_id=rider_id)
    return RiderOffersResponse(offers=offers)


@router.post("/{rider_id}/offers/{offer_id}/accept", response_model=OfferAcceptResponse)
async def accept_rider_offer(
    rider_id: UUID,
    offer_id: UUID,
    current_user: AuthenticatedUser = Depends(
        require_roles(UserRole.RIDER.value, UserRole.ADMIN.value)
    ),
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> OfferAcceptResponse:
    """Atomically accept a dispatch offer (zero double-assignment under concurrency)."""
    _assert_rider_access(current_user, rider_id)
    return await accept_offer(
        db=db,
        redis_client=redis_client,
        rider_id=rider_id,
        offer_id=offer_id,
    )


@router.post("/{rider_id}/offers/{offer_id}/reject", response_model=OfferRejectResponse)
async def reject_rider_offer(
    rider_id: UUID,
    offer_id: UUID,
    current_user: AuthenticatedUser = Depends(
        require_roles(UserRole.RIDER.value, UserRole.ADMIN.value)
    ),
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> OfferRejectResponse:
    """Reject a pending offer and immediately re-enqueue the order with boosted priority."""
    _assert_rider_access(current_user, rider_id)
    return await reject_offer(
        db=db,
        redis_client=redis_client,
        rider_id=rider_id,
        offer_id=offer_id,
    )
