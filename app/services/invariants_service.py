"""Live SQL integrity checks powering GET /api/admin/invariants."""

from datetime import datetime, timezone
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import RIDERS_ONLINE_KEY

_ORDER_STATUSES = (
    "PLACED",
    "ACCEPTED",
    "READY",
    "PICKED_UP",
    "DELIVERED",
    "CANCELLED",
)


async def check_system_invariants(db: AsyncSession) -> dict[str, Any]:
    """Run authoritative PostgreSQL queries proving core dispatch invariants hold."""
    double_assigned_sql = text(
        """
        SELECT COUNT(*) FROM (
            SELECT order_id
            FROM order_assignments
            WHERE status = 'ACTIVE'
            GROUP BY order_id
            HAVING COUNT(*) > 1
        ) AS duplicates
        """
    )

    over_capacity_sql = text(
        """
        SELECT COUNT(*) FROM riders
        WHERE active_order_count > capacity OR active_order_count < 0
        """
    )

    unpaid_accepted_sql = text(
        """
        SELECT COUNT(*) FROM orders
        WHERE status IN ('ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED')
          AND payment_status <> 'SUCCEEDED'
        """
    )

    stuck_expired_offers_sql = text(
        """
        SELECT COUNT(*) FROM dispatch_offers
        WHERE status = 'PENDING'
          AND expires_at < NOW() - INTERVAL '5 seconds'
        """
    )

    double_assigned = int((await db.execute(double_assigned_sql)).scalar_one())
    over_capacity = int((await db.execute(over_capacity_sql)).scalar_one())
    unpaid_accepted = int((await db.execute(unpaid_accepted_sql)).scalar_one())
    stuck_expired = int((await db.execute(stuck_expired_offers_sql)).scalar_one())

    checks = {
        "double_assigned_orders": double_assigned,
        "over_capacity_riders": over_capacity,
        "unpaid_accepted_orders": unpaid_accepted,
        "stuck_expired_offers": stuck_expired,
    }
    healthy = all(value == 0 for value in checks.values())

    return {
        "healthy": healthy,
        "checks": checks,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


async def get_system_metrics(db: AsyncSession, redis_client: Redis) -> dict[str, Any]:
    """Return read-only live operational counts across Postgres and Redis."""
    orders_sql = text(
        """
        SELECT status::text, COUNT(*)
        FROM orders
        GROUP BY status
        """
    )
    pending_offers_sql = text(
        """
        SELECT COUNT(*)
        FROM dispatch_offers
        WHERE status = 'PENDING'
          AND expires_at > NOW()
        """
    )
    active_assignments_sql = text(
        """
        SELECT COUNT(*)
        FROM order_assignments
        WHERE status = 'ACTIVE'
        """
    )

    orders_by_status: dict[str, int] = {status: 0 for status in _ORDER_STATUSES}
    for status_name, count in (await db.execute(orders_sql)).all():
        if status_name in orders_by_status:
            orders_by_status[status_name] = int(count)

    pending_offers = int((await db.execute(pending_offers_sql)).scalar_one())
    active_assignments = int((await db.execute(active_assignments_sql)).scalar_one())

    try:
        riders_online = int(await redis_client.scard(RIDERS_ONLINE_KEY))
    except Exception:
        riders_online_sql = text("SELECT COUNT(*) FROM riders WHERE is_online = true")
        riders_online = int((await db.execute(riders_online_sql)).scalar_one())

    return {
        "orders_by_status": orders_by_status,
        "riders_online": riders_online,
        "pending_offers": pending_offers,
        "active_assignments": active_assignments,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
