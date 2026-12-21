"""Health and administrative observability endpoints."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import get_redis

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
