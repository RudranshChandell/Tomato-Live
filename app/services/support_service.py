"""Grounded AI support service with real tools, deterministic delay classifier, and LLM fallback."""

from datetime import datetime, timezone
import json
import logging
from typing import Any
from uuid import UUID

import httpx
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.entities import (
    DispatchOffer,
    OfferStatus,
    Order,
    OrderEvent,
    OrderStatus,
    PaymentStatus,
    Rider,
)
from app.schemas.support import DelayReason, SupportAskResponse
from app.services.location_service import (
    calculate_order_eta_seconds,
    get_rider_location_from_redis,
    haversine_km,
)

logger = logging.getLogger(__name__)

LLM_TIMEOUT_SECONDS = 5.0
RESTAURANT_SLOW_MINUTES = 15.0
RIDER_FAR_ETA_SECONDS = 1800
RIDER_FAR_DISTANCE_KM = 5.0

_SYSTEM_PROMPT = (
    "You are Tomato Live's order support assistant. "
    "You MUST ground every statement strictly in the tool outputs provided to you. "
    "Never invent order statuses, ETAs, rider positions, or delay reasons. "
    "Keep answers concise (2-3 sentences), empathetic, and factual."
)

_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_order",
            "description": "Fetch authoritative order status, payment status, timestamps, and ETA.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_order_events",
            "description": "Fetch chronological audit log events for the order.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_rider_location",
            "description": "Fetch the assigned rider's live Redis coordinates, distance, and ETA.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "classify_delay",
            "description": "Deterministically classify order delay reason, minutes delayed, and evidence.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
]


def _minutes_since(ts: datetime | None, now: datetime) -> int:
    if ts is None:
        return 0
    delta = (now - ts).total_seconds()
    return max(0, int(delta // 60))


async def tool_get_order(db: AsyncSession, order_id: UUID) -> dict[str, Any]:
    """Tool 1: Return authoritative order record fields from PostgreSQL."""
    order = await db.get(Order, order_id)
    if order is None:
        return {"found": False, "order_id": str(order_id)}
    return {
        "found": True,
        "order_id": str(order.id),
        "status": order.status.value,
        "payment_status": order.payment_status.value,
        "assigned_rider_id": str(order.assigned_rider_id) if order.assigned_rider_id else None,
        "is_batched": order.is_batched,
        "eta_seconds": order.eta_seconds,
        "pickup_lat": order.pickup_lat,
        "pickup_lng": order.pickup_lng,
        "dropoff_lat": order.dropoff_lat,
        "dropoff_lng": order.dropoff_lng,
        "ready_at": order.ready_at.isoformat() if order.ready_at else None,
        "picked_up_at": order.picked_up_at.isoformat() if order.picked_up_at else None,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "updated_at": order.updated_at.isoformat() if order.updated_at else None,
    }


async def tool_get_order_events(db: AsyncSession, order_id: UUID) -> list[dict[str, Any]]:
    """Tool 2: Return chronological order_events audit trail."""
    stmt = (
        select(OrderEvent)
        .where(OrderEvent.order_id == order_id)
        .order_by(OrderEvent.id.asc())
    )
    rows = (await db.execute(stmt)).scalars().all()
    return [
        {
            "from_status": row.from_status,
            "to_status": row.to_status,
            "actor_role": row.actor_role,
            "metadata": row.event_metadata,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


async def tool_get_rider_location(
    db: AsyncSession,
    redis_client: Redis,
    order: Order,
) -> dict[str, Any] | None:
    """Tool 3: Fetch live rider position from Redis (with DB fallback) and compute ETA."""
    if order.assigned_rider_id is None:
        return None

    loc = await get_rider_location_from_redis(redis_client, order.assigned_rider_id)
    source = "redis"
    if loc is None:
        rider = await db.get(Rider, order.assigned_rider_id)
        if rider is None or rider.last_lat is None or rider.last_lng is None:
            return None
        loc = {
            "rider_id": str(rider.id),
            "lat": rider.last_lat,
            "lng": rider.last_lng,
            "speed_kmh": float(rider.last_speed_kmh or 24.0),
            "heading": 0.0,
            "updated_at": rider.last_seen_at.isoformat() if rider.last_seen_at else None,
        }
        source = "database"

    target_lat = (
        order.dropoff_lat if order.status == OrderStatus.PICKED_UP else order.pickup_lat
    )
    target_lng = (
        order.dropoff_lng if order.status == OrderStatus.PICKED_UP else order.pickup_lng
    )
    dist_km = round(haversine_km(loc["lat"], loc["lng"], target_lat, target_lng), 2)
    eta_seconds = (
        None
        if order.status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED)
        else calculate_order_eta_seconds(
            order=order,
            rider_lat=loc["lat"],
            rider_lng=loc["lng"],
            speed_kmh=loc.get("speed_kmh", 24.0),
        )
    )
    return {
        **loc,
        "source": source,
        "distance_km_to_target": dist_km,
        "eta_seconds": eta_seconds,
    }


async def tool_classify_delay(
    db: AsyncSession,
    order: Order,
    rider_location: dict[str, Any] | None,
) -> dict[str, Any]:
    """Tool 4: Deterministic delay classifier returning exact DelayReason, minutes, and evidence."""
    now = datetime.now(timezone.utc)

    if order.status == OrderStatus.CANCELLED:
        return {
            "reason": DelayReason.CANCELLED.value,
            "delay_minutes": 0,
            "evidence": {"status": order.status.value},
        }

    if order.status == OrderStatus.DELIVERED:
        return {
            "reason": DelayReason.DELIVERED.value,
            "delay_minutes": 0,
            "evidence": {
                "status": order.status.value,
                "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
            },
        }

    if order.status == OrderStatus.PLACED or order.payment_status != PaymentStatus.SUCCEEDED:
        elapsed = _minutes_since(order.created_at, now)
        return {
            "reason": DelayReason.PAYMENT_PENDING.value,
            "delay_minutes": elapsed,
            "evidence": {
                "payment_status": order.payment_status.value,
                "minutes_since_placed": elapsed,
            },
        }

    if order.status == OrderStatus.ACCEPTED:
        elapsed = _minutes_since(order.created_at, now)
        if elapsed >= RESTAURANT_SLOW_MINUTES:
            return {
                "reason": DelayReason.RESTAURANT_SLOW.value,
                "delay_minutes": max(1, int(elapsed - RESTAURANT_SLOW_MINUTES)),
                "evidence": {
                    "minutes_since_order_created": elapsed,
                    "threshold_minutes": int(RESTAURANT_SLOW_MINUTES),
                },
            }
        return {
            "reason": DelayReason.ON_TRACK.value,
            "delay_minutes": 0,
            "evidence": {
                "minutes_since_order_created": elapsed,
                "threshold_minutes": int(RESTAURANT_SLOW_MINUTES),
            },
        }

    if order.status == OrderStatus.READY and order.assigned_rider_id is None:
        counts_stmt = (
            select(DispatchOffer.status, func.count(DispatchOffer.id))
            .where(DispatchOffer.order_id == order.id)
            .group_by(DispatchOffer.status)
        )
        counts = {row[0]: int(row[1]) for row in (await db.execute(counts_stmt)).all()}
        expired_count = counts.get(OfferStatus.EXPIRED, 0)
        rejected_count = counts.get(OfferStatus.REJECTED, 0)
        pending_count = counts.get(OfferStatus.PENDING, 0)
        wait_minutes = _minutes_since(order.ready_at or order.updated_at, now)

        if expired_count >= 1 or (expired_count + rejected_count) >= 2:
            return {
                "reason": DelayReason.OFFER_TIMEOUTS.value,
                "delay_minutes": wait_minutes,
                "evidence": {
                    "expired_offers": expired_count,
                    "rejected_offers": rejected_count,
                    "pending_offers": pending_count,
                    "minutes_waiting_since_ready": wait_minutes,
                },
            }

        return {
            "reason": DelayReason.NO_RIDER_AVAILABLE.value,
            "delay_minutes": wait_minutes,
            "evidence": {
                "expired_offers": expired_count,
                "rejected_offers": rejected_count,
                "pending_offers": pending_count,
                "minutes_waiting_since_ready": wait_minutes,
            },
        }

    # Rider is assigned (READY or PICKED_UP).
    if rider_location is not None:
        eta_seconds = rider_location.get("eta_seconds")
        dist_km = rider_location.get("distance_km_to_target", 0.0)
        if (eta_seconds is not None and eta_seconds > RIDER_FAR_ETA_SECONDS) or (
            dist_km > RIDER_FAR_DISTANCE_KM
        ):
            delay_mins = (
                max(1, int((eta_seconds - 1200) // 60))
                if eta_seconds is not None and eta_seconds > 1200
                else 1
            )
            return {
                "reason": DelayReason.RIDER_FAR.value,
                "delay_minutes": delay_mins,
                "evidence": {
                    "distance_km_to_target": dist_km,
                    "eta_seconds": eta_seconds,
                    "eta_threshold_seconds": RIDER_FAR_ETA_SECONDS,
                },
            }

    return {
        "reason": DelayReason.ON_TRACK.value,
        "delay_minutes": 0,
        "evidence": {
            "status": order.status.value,
            "eta_seconds": (
                rider_location.get("eta_seconds") if rider_location else order.eta_seconds
            ),
        },
    }


def _format_deterministic_answer(
    order: Order,
    classification: dict[str, Any],
    rider_location: dict[str, Any] | None,
) -> str:
    """Build a crisp, factual support reply grounded purely in tool outputs."""
    reason = DelayReason(classification["reason"])
    delay_minutes = int(classification["delay_minutes"])
    evidence = classification.get("evidence", {})
    eta_seconds = (
        rider_location.get("eta_seconds") if rider_location is not None else order.eta_seconds
    )
    eta_text = (
        f"Estimated arrival is about {max(1, round(eta_seconds / 60))} minute(s)."
        if isinstance(eta_seconds, int) and eta_seconds > 0
        else ""
    )

    if reason == DelayReason.DELIVERED:
        delivered_str = order.delivered_at.isoformat() if order.delivered_at else "earlier"
        return f"Your order is DELIVERED (completed at {delivered_str})."
    if reason == DelayReason.CANCELLED:
        return "Your order has been CANCELLED and no further delivery is scheduled."
    if reason == DelayReason.PAYMENT_PENDING:
        return (
            f"Your order is currently PLACED and waiting for payment confirmation "
            f"(payment_status: {order.payment_status.value}). Once confirmed, the restaurant will accept it."
        )
    if reason == DelayReason.RESTAURANT_SLOW:
        return (
            f"Your order is ACCEPTED and still being prepared by the restaurant. "
            f"It is delayed by approximately {delay_minutes} minute(s) past the {RESTAURANT_SLOW_MINUTES:.0f}-minute prep threshold."
        )
    if reason == DelayReason.OFFER_TIMEOUTS:
        expired = evidence.get("expired_offers", 0)
        rejected = evidence.get("rejected_offers", 0)
        return (
            f"Your order is READY at the restaurant, and dispatch is re-offering it after "
            f"{expired} timed-out and {rejected} rejected offer(s). Waiting {delay_minutes} minute(s) so far."
        )
    if reason == DelayReason.NO_RIDER_AVAILABLE:
        return (
            f"Your order is READY at the restaurant, and we are actively searching for an available nearby rider "
            f"(waiting {delay_minutes} minute(s))."
        )
    if reason == DelayReason.RIDER_FAR:
        dist = evidence.get("distance_km_to_target")
        dist_text = f" currently {dist:.1f} km away" if isinstance(dist, (int, float)) else ""
        return (
            f"Your order is {order.status.value} with a rider assigned{dist_text}. "
            f"Delivery is running roughly {delay_minutes} minute(s) late. {eta_text}".strip()
        )

    return f"Your order is currently {order.status.value} and ON_TRACK. {eta_text}".strip()


async def _try_llm_grounded_answer(
    question: str,
    order: Order,
    db: AsyncSession,
    redis_client: Redis,
    tool_outputs: dict[str, Any],
    tools_called: list[str],
) -> str | None:
    """Call OpenAI-compatible LLM with tool schemas and strict 5s timeout.

    Returns the grounded assistant text or `None` on any failure so callers
    transparently fall back to the deterministic response.
    """
    if not settings.LLM_API_KEY.strip():
        return None

    url = f"{settings.LLM_BASE_URL.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.LLM_API_KEY.strip()}",
        "Content-Type": "application/json",
    }
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Order ID: {order.id}\n"
                f"Customer question: {question}\n"
                "Use the available tools to inspect live state before answering."
            ),
        },
    ]

    async def _execute_tool(name: str) -> Any:
        if name not in tools_called:
            tools_called.append(name)
        if name == "get_order":
            if "get_order" not in tool_outputs:
                tool_outputs["get_order"] = await tool_get_order(db, order.id)
            return tool_outputs["get_order"]
        if name == "get_order_events":
            if "get_order_events" not in tool_outputs:
                tool_outputs["get_order_events"] = await tool_get_order_events(db, order.id)
            return tool_outputs["get_order_events"]
        if name == "get_rider_location":
            if "get_rider_location" not in tool_outputs:
                tool_outputs["get_rider_location"] = await tool_get_rider_location(
                    db,
                    redis_client,
                    order,
                )
            return tool_outputs["get_rider_location"]
        if name == "classify_delay":
            if "get_rider_location" not in tool_outputs:
                tool_outputs["get_rider_location"] = await tool_get_rider_location(
                    db,
                    redis_client,
                    order,
                )
            if "classify_delay" not in tool_outputs:
                tool_outputs["classify_delay"] = await tool_classify_delay(
                    db,
                    order,
                    tool_outputs["get_rider_location"],
                )
            return tool_outputs["classify_delay"]
        return {"error": f"Unknown tool: {name}"}

    try:
        async with httpx.AsyncClient(timeout=LLM_TIMEOUT_SECONDS) as client:
            for _round in range(2):
                body = {
                    "model": settings.LLM_MODEL,
                    "messages": messages,
                    "tools": _TOOL_SCHEMAS,
                    "tool_choice": "auto",
                    "temperature": 0.0,
                }
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                data = resp.json()
                message = data["choices"][0]["message"]
                tool_calls = message.get("tool_calls") or []

                if not tool_calls:
                    content = message.get("content")
                    if isinstance(content, str) and content.strip():
                        return content.strip()
                    return None

                messages.append(message)
                for tc in tool_calls:
                    fn_name = tc.get("function", {}).get("name", "")
                    result = await _execute_tool(fn_name)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.get("id", fn_name),
                            "content": json.dumps(result, default=str),
                        }
                    )

            # Final synthesis call without further tool invocations.
            final_resp = await client.post(
                url,
                headers=headers,
                json={
                    "model": settings.LLM_MODEL,
                    "messages": messages,
                    "temperature": 0.0,
                },
            )
            final_resp.raise_for_status()
            content = final_resp.json()["choices"][0]["message"].get("content")
            if isinstance(content, str) and content.strip():
                return content.strip()
            return None
    except Exception as exc:
        logger.warning("LLM support call failed (%s); using deterministic fallback", exc)
        return None


async def answer_support_question(
    db: AsyncSession,
    redis_client: Redis,
    order: Order,
    question: str,
) -> SupportAskResponse:
    """Answer a customer support question grounded strictly in live DB/Redis tool outputs."""
    tool_outputs: dict[str, Any] = {}
    tools_called: list[str] = []

    llm_answer = await _try_llm_grounded_answer(
        question=question,
        order=order,
        db=db,
        redis_client=redis_client,
        tool_outputs=tool_outputs,
        tools_called=tools_called,
    )

    # Always ensure all 4 authoritative tools ran so structured output fields are 100% grounded.
    if "get_order" not in tool_outputs:
        tool_outputs["get_order"] = await tool_get_order(db, order.id)
        tools_called.append("get_order")
    if "get_order_events" not in tool_outputs:
        tool_outputs["get_order_events"] = await tool_get_order_events(db, order.id)
        tools_called.append("get_order_events")
    if "get_rider_location" not in tool_outputs:
        tool_outputs["get_rider_location"] = await tool_get_rider_location(db, redis_client, order)
        tools_called.append("get_rider_location")
    if "classify_delay" not in tool_outputs:
        tool_outputs["classify_delay"] = await tool_classify_delay(
            db,
            order,
            tool_outputs["get_rider_location"],
        )
        tools_called.append("classify_delay")

    rider_loc = tool_outputs["get_rider_location"]
    classification = tool_outputs["classify_delay"]
    eta_seconds = rider_loc.get("eta_seconds") if rider_loc is not None else order.eta_seconds

    final_answer = (
        llm_answer
        if llm_answer is not None
        else _format_deterministic_answer(order, classification, rider_loc)
    )

    return SupportAskResponse(
        answer=final_answer,
        order_status=order.status.value,
        delay_reason=DelayReason(classification["reason"]),
        delay_minutes=int(classification["delay_minutes"]),
        eta_seconds=eta_seconds,
        tools_called=tools_called,
        grounded=True,
    )
