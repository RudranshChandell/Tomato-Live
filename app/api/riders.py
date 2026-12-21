"""Rider endpoints: high-frequency Redis GEO location ingestion."""

from uuid import UUID

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.errors import AppError
from app.core.redis import get_redis
from app.core.security import AuthenticatedUser, require_roles
from app.models.entities import UserRole
from app.schemas.rider import RiderLocationUpdateRequest, RiderLocationUpdateResponse
from app.services.location_service import ingest_rider_location

router = APIRouter(prefix="/api/riders", tags=["riders"])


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
    if current_user.role != UserRole.ADMIN.value and current_user.id != rider_id:
        raise AppError(
            status_code=403,
            code="FORBIDDEN",
            message="Riders may only update their own location",
        )

    return await ingest_rider_location(
        db=db,
        redis_client=redis_client,
        rider_id=rider_id,
        payload=payload,
    )
