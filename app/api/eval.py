"""Evaluation harness seeding hook (gated strictly by ENABLE_EVAL_HOOKS)."""

from datetime import datetime, timezone
import random
import secrets
import time
from uuid import uuid4

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.errors import AppError
from app.core.redis import (
    RIDERS_GEO_KEY,
    RIDERS_LAST_SEEN_KEY,
    RIDERS_ONLINE_KEY,
    get_redis,
    rider_meta_key,
    zone_bucket,
    zone_supply_key,
)
from app.core.security import create_access_token, hash_password
from app.models.entities import Restaurant, Rider, User, UserRole
from app.schemas.eval import (
    EvalActorsRequest,
    EvalActorsResponse,
    EvalRiderActor,
    EvalSimpleActor,
)

router = APIRouter(prefix="/api/eval", tags=["eval"])

_JITTER_RANGE_DEG = 0.003


@router.post("/actors", response_model=EvalActorsResponse)
async def seed_eval_actors(
    payload: EvalActorsRequest,
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> EvalActorsResponse:
    """Seed riders, restaurants, and customers near `near` with valid JWTs and Redis GEO entries."""
    if not settings.ENABLE_EVAL_HOOKS:
        raise AppError(
            status_code=404,
            code="NOT_FOUND",
            message="Evaluation hooks are disabled",
        )

    now_dt = datetime.now(timezone.utc)
    now_ts = time.time()
    now_iso = now_dt.isoformat()
    rng = random.Random()

    # Eval actors authenticate solely via minted JWTs. Hashing a single CSPRNG secret
    # once per batch keeps seeding 100+ actors sub-second while storing a valid bcrypt hash.
    batch_password_hash = hash_password(secrets.token_urlsafe(32))

    riders_out: list[EvalRiderActor] = []
    restaurants_out: list[EvalSimpleActor] = []
    customers_out: list[EvalSimpleActor] = []
    redis_riders: list[tuple[str, float, float]] = []

    for idx in range(payload.riders):
        actor_id = uuid4()
        lat = payload.near.lat + rng.uniform(-_JITTER_RANGE_DEG, _JITTER_RANGE_DEG)
        lng = payload.near.lng + rng.uniform(-_JITTER_RANGE_DEG, _JITTER_RANGE_DEG)
        email = f"eval-rider-{actor_id}@tomato.local"

        db.add(
            User(
                id=actor_id,
                email=email,
                password_hash=batch_password_hash,
                role=UserRole.RIDER,
                created_at=now_dt,
            )
        )
        db.add(
            Rider(
                id=actor_id,
                user_id=actor_id,
                capacity=payload.rider_capacity,
                active_order_count=0,
                is_online=True,
                last_lat=lat,
                last_lng=lng,
                last_speed_kmh=24.0,
                last_seen_at=now_dt,
            )
        )
        token = create_access_token(subject=actor_id, role=UserRole.RIDER.value, email=email)
        riders_out.append(EvalRiderActor(id=actor_id, token=token, capacity=payload.rider_capacity))
        redis_riders.append((str(actor_id), lat, lng))

    for idx in range(payload.restaurants):
        actor_id = uuid4()
        lat = payload.near.lat + rng.uniform(-_JITTER_RANGE_DEG, _JITTER_RANGE_DEG)
        lng = payload.near.lng + rng.uniform(-_JITTER_RANGE_DEG, _JITTER_RANGE_DEG)
        email = f"eval-restaurant-{actor_id}@tomato.local"

        db.add(
            User(
                id=actor_id,
                email=email,
                password_hash=batch_password_hash,
                role=UserRole.RESTAURANT,
                created_at=now_dt,
            )
        )
        db.add(
            Restaurant(
                id=actor_id,
                owner_user_id=actor_id,
                name=f"Eval Kitchen {idx + 1}",
                lat=lat,
                lng=lng,
            )
        )
        token = create_access_token(
            subject=actor_id,
            role=UserRole.RESTAURANT.value,
            email=email,
        )
        restaurants_out.append(EvalSimpleActor(id=actor_id, token=token))

    for _idx in range(payload.customers):
        actor_id = uuid4()
        email = f"eval-customer-{actor_id}@tomato.local"

        db.add(
            User(
                id=actor_id,
                email=email,
                password_hash=batch_password_hash,
                role=UserRole.CUSTOMER,
                created_at=now_dt,
            )
        )
        token = create_access_token(subject=actor_id, role=UserRole.CUSTOMER.value, email=email)
        customers_out.append(EvalSimpleActor(id=actor_id, token=token))

    await db.commit()

    # Pipeline all seeded riders into Redis so they are immediately dispatchable.
    if redis_riders:
        pipe = redis_client.pipeline(transaction=False)
        for rider_id, lat, lng in redis_riders:
            pipe.geoadd(RIDERS_GEO_KEY, (lng, lat, rider_id))
            pipe.zadd(RIDERS_LAST_SEEN_KEY, {rider_id: now_ts})
            pipe.sadd(RIDERS_ONLINE_KEY, rider_id)
            pipe.hset(
                rider_meta_key(rider_id),
                mapping={
                    "lat": str(lat),
                    "lng": str(lng),
                    "speed_kmh": "24.0",
                    "heading": "0.0",
                    "updated_at": now_iso,
                },
            )
            pipe.sadd(zone_supply_key(zone_bucket(lat, lng)), rider_id)
        await pipe.execute()

    return EvalActorsResponse(
        riders=riders_out,
        restaurants=restaurants_out,
        customers=customers_out,
    )
