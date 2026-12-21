"""Live SQL integrity checks powering GET /api/admin/invariants."""

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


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
