"""Order API endpoints: idempotent creation, retrieval, and state transitions."""

from uuid import UUID

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.errors import AppError
from app.core.redis import get_redis
from app.core.security import AuthenticatedUser, get_current_user, require_roles
from app.models.entities import UserRole
from app.schemas.order import OrderCreateRequest, OrderResponse, OrderStatusUpdateRequest
from app.services.order_service import (
    create_order_idempotent,
    get_order_for_actor,
    transition_order_status,
)

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post(
    "",
    response_model=OrderResponse,
    responses={200: {"model": OrderResponse, "description": "Idempotent replay"}},
)
async def create_order(
    payload: OrderCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: AuthenticatedUser = Depends(
        require_roles(UserRole.CUSTOMER.value, UserRole.ADMIN.value)
    ),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """Create a new order idempotently using the required `Idempotency-Key` header."""
    if not idempotency_key or not idempotency_key.strip():
        raise AppError(
            status_code=400,
            code="IDEMPOTENCY_KEY_MISSING",
            message="Header 'Idempotency-Key' is required for order creation",
        )

    order_data, created = await create_order_idempotent(
        db=db,
        actor=current_user,
        idempotency_key=idempotency_key.strip(),
        request=payload,
    )
    return JSONResponse(status_code=201 if created else 200, content=order_data)


@router.get("/{order_id}", response_model=OrderResponse)
async def get_order(
    order_id: UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Fetch a single order if authorized for the authenticated principal."""
    return await get_order_for_actor(db=db, order_id=order_id, actor=current_user)


@router.post("/{order_id}/status", response_model=OrderResponse)
async def update_order_status(
    order_id: UUID,
    payload: OrderStatusUpdateRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> dict:
    """Transition an order through its strict lifecycle state machine."""
    return await transition_order_status(
        db=db,
        redis_client=redis_client,
        order_id=order_id,
        target_status=payload.status,
        actor=current_user,
        reason=payload.reason,
    )
