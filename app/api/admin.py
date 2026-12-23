"""Health and administrative observability endpoints."""

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.errors import AppError
from app.core.redis import get_redis
from app.core.security import bearer_scheme, decode_access_token
from app.models.entities import UserRole
from app.services.dispatch_service import calculate_surge_multiplier
from app.services.invariants_service import check_system_invariants, get_system_metrics

router = APIRouter(tags=["admin"])


@router.get("/health")
async def health_check(
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> JSONResponse:
    """Check live connectivity to PostgreSQL (`SELECT 1`) and Redis (`PING`)."""
    checks: dict[str, str] = {}
    healthy = True

    try:
        await db.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as exc:
        healthy = False
        checks["postgres"] = f"error: {type(exc).__name__}"

    try:
        pong = await redis_client.ping()
        checks["redis"] = "ok" if pong else "error: unexpected ping response"
        if not pong:
            healthy = False
    except Exception as exc:
        healthy = False
        checks["redis"] = f"error: {type(exc).__name__}"

    return JSONResponse(
        status_code=200 if healthy else 503,
        content={
            "status": "ok" if healthy else "degraded",
            "checks": checks,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        },
    )


def _authorize_admin_or_eval(
    credentials: HTTPAuthorizationCredentials | None,
    resource_label: str,
) -> None:
    """Allow access when ENABLE_EVAL_HOOKS=true or caller presents an admin JWT."""
    if settings.ENABLE_EVAL_HOOKS:
        return
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AppError(
            status_code=401,
            code="UNAUTHORIZED",
            message="Missing or invalid Bearer authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = decode_access_token(credentials.credentials)
    if user.role != UserRole.ADMIN.value:
        raise AppError(
            status_code=403,
            code="FORBIDDEN",
            message=f"Admin role is required to inspect {resource_label}",
        )


@router.get("/api/admin/invariants")
async def get_invariants(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Run live SQL integrity checks (accessible to admins or when ENABLE_EVAL_HOOKS=true)."""
    _authorize_admin_or_eval(credentials, "system invariants")
    return await check_system_invariants(db)


@router.get("/api/admin/metrics")
async def get_metrics(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> dict[str, Any]:
    """Return read-only live operational metrics (admin or ENABLE_EVAL_HOOKS=true)."""
    _authorize_admin_or_eval(credentials, "system metrics")
    return await get_system_metrics(db=db, redis_client=redis_client)


@router.get("/api/dispatch/surge")
async def get_dispatch_surge(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lng: float = Query(..., ge=-180.0, le=180.0),
    redis_client: Redis = Depends(get_redis),
) -> dict[str, Any]:
    """Return live demand/supply surge multiplier for the ~2 km zone bucket."""
    return await calculate_surge_multiplier(redis_client=redis_client, lat=lat, lng=lng)
