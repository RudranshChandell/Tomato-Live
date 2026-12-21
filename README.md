# Tomato Live

Production-grade async order dispatch and live tracking backend engineered for a city processing **50,000 orders/day**, built with **FastAPI**, **PostgreSQL 16 (SQLAlchemy 2.0 asyncpg + Alembic)**, and **Redis 7 (GEO, ZSET, Hash, Pub/Sub, Lua)**.

---

## Key Highlights

- **Zero Double-Assignment Guaranteed at the Database Layer:** Partial unique indexes (`uq_pending_offer_per_order`, `uq_active_assignment_per_order`), `CHECK` constraints (`0 <= active_order_count <= capacity`), row locks (`FOR UPDATE SKIP LOCKED`), and a strictly ordered atomic accept transaction.
- **Hot-Path Location Scaling:** Rider telemetry pings (`POST /api/riders/{id}/location`) execute in a single Redis pipeline (`GEOADD`, `ZADD`, `SADD`, `HSET`, zone bucket migration) with **zero PostgreSQL writes**.
- **Strict State Machine & Payment Gate:** `PLACED -> ACCEPTED` is forbidden on `/api/orders/{id}/status` (`409 PAYMENT_REQUIRED`) and allowed exclusively via raw-body HMAC-SHA256 verified, replay-deduplicated `/api/payments/webhook`.
- **Real-Time SSE Live Tracking:** Subscribes to Redis Pub/Sub *before* reading the initial snapshot to prevent missed events, streams dynamic Haversine + road-factor ETAs, emits 15s `: heartbeat` frames, and supports both `Bearer` and `?token=` auth.
- **Grounded AI Support:** 4 real DB/Redis tool functions (`get_order`, `get_order_events`, `get_rider_location`, `classify_delay`), deterministic delay classification across 8 enums, OpenAI-compatible LLM tool calling (5s timeout), and zero-failure deterministic fallback.
- **Operational Extras:** Redis Lua sliding-window rate limiting, live zone surge multiplier (`/api/dispatch/surge`), route batching (`<= 1.5 km` pickup, `<= 45°` heading delta), live SQL invariant auditing (`/api/admin/invariants`), and standalone worker CLI (`python -m app.workers.run_all`).

---

## Quick Start (Docker Compose)

> **Host Port Mapping:** `docker-compose.yml` exposes PostgreSQL on **`5433`** (`5433:5432`) and Redis on **`6380`** (`6380:6379`) to avoid colliding with local services. Inside the Docker network, the `api` container connects to `postgres:5432` and `redis:6379`.

```powershell
cp .env.example .env
docker compose up --build -d
```

Once healthy:
- **OpenAPI / Swagger UI:** `http://localhost:8000/docs`
- **Health Check:** `http://localhost:8000/health`
- **Live SQL Invariants:** `http://localhost:8000/api/admin/invariants`

### Standalone Worker Mode (Optional)

By default `RUN_WORKERS_IN_PROCESS=true` runs the dispatch worker, 1s offer sweeper, and 5s offline rider sweeper inside the FastAPI lifespan. For horizontal production scaling, set `RUN_WORKERS_IN_PROCESS=false` on the API replicas and run workers separately:

```bash
python -m app.workers.run_all
```

### Local Host Python Setup (Optional)

```bash
python -m venv .venv
source .venv/bin/activate  # or .venv\Scripts\Activate.ps1 on Windows
pip install -r requirements.txt
# Set DATABASE_URL port to 5433 and REDIS_URL port to 6380 in .env
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

---

## Environment Variables (`.env.example`)

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+asyncpg://postgres:postgres@localhost:5432/tomato` | Async SQLAlchemy DSN (use port `5433` from host against Compose) |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis 7 connection URL (use port `6380` from host against Compose) |
| `JWT_SECRET` | `change_me_in_production_super_secret` | HS256 signing secret |
| `JWT_EXPIRE_MINUTES` | `1440` | JWT TTL in minutes |
| `PAYMENT_WEBHOOK_SECRET` | `whsec_aiopen_r2_test` | HMAC-SHA256 webhook verification secret |
| `ENABLE_EVAL_HOOKS` | `true` | Enables `POST /api/eval/actors` and unauthenticated `/api/admin/invariants` |
| `RUN_WORKERS_IN_PROCESS` | `true` | Runs background workers inside FastAPI lifespan |
| `OFFER_TIMEOUT_SECONDS` | `30` | Expiry duration for `PENDING` dispatch offers |
| `RIDER_OFFLINE_SECONDS` | `60` | Silence cutoff before riders are swept offline |
| `RATE_LIMIT_ENABLED` | `true` | Toggles Redis sliding-window rate limiter |
| `RATE_LIMIT_DEFAULT_PER_MIN` | `300` | Per-actor limit for general endpoints |
| `RATE_LIMIT_LOCATION_PER_MIN` | `1200` | Per-actor limit for `POST /api/riders/{id}/location` |
| `LLM_API_KEY` | `""` | Optional OpenAI-compatible LLM key (blank = deterministic fallback) |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai` | OpenAI-compatible chat completions base URL |
| `LLM_MODEL` | `gemini-2.5-flash` | Model identifier for tool-calling support responses |

---

## Test Logins & Actor Seeding

There are no hardcoded production passwords. Create accounts via either:

1. **Standard Auth Flow:**
   - `POST /api/auth/register` with `{"email", "password", "role": "customer" | "restaurant" | "rider" | "admin", "lat", "lng", "capacity"}`
   - `POST /api/auth/login` with `{"email", "password"}`
   - `GET /api/auth/me` with `Authorization: Bearer <access_token>`

2. **Evaluation / Load Harness Seeding** (active when `ENABLE_EVAL_HOOKS=true`, rate-limit exempt):
   ```bash
   curl -X POST http://localhost:8000/api/eval/actors \
     -H "Content-Type: application/json" \
     -d '{"riders": 5, "restaurants": 2, "customers": 2, "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 2}'
   ```
   Seeds Postgres rows, registers all riders immediately into Redis `riders:geo` / `riders:last_seen` / `riders:online` / `rider:meta:{id}` / `zone:supply:{bucket}`, and returns signed JWTs.

---

## API Endpoint Reference

| Method | Path | Auth / Role | Purpose |
| --- | --- | --- | --- |
| `GET` | `/health` | Public | Checks Postgres `SELECT 1` and Redis `PING` (`200` / `503`) |
| `POST` | `/api/auth/register` | Public | Register user & role profile (`201` / `409 CONFLICT`) |
| `POST` | `/api/auth/login` | Public | Issue HS256 JWT (`200` / `401 UNAUTHORIZED`) |
| `GET` | `/api/auth/me` | Any JWT | Return authenticated user profile |
| `POST` | `/api/eval/actors` | `ENABLE_EVAL_HOOKS=true` | Seed riders/restaurants/customers with JWTs & Redis GEO entries |
| `POST` | `/api/orders` | `customer`, `admin` + `Idempotency-Key` | Idempotent creation (`201` new, `200` replay, `400` missing key, `409` payload conflict) |
| `GET` | `/api/orders/{id}` | Owner / assigned / pending rider / `admin` | Fetch order details |
| `POST` | `/api/orders/{id}/status` | Role-checked per transition | Strict state machine (`PLACED->ACCEPTED` returns `409 PAYMENT_REQUIRED`) |
| `GET` | `/api/orders/{id}/track` | `Bearer` or `?token=` | SSE stream: `initial_snapshot`, live Pub/Sub events, 15s `: heartbeat` |
| `POST` | `/api/payments/webhook` | HMAC `X-Signature: t=...,v1=...` | Raw-body verification, 300s replay window, idempotent `PLACED->ACCEPTED` |
| `POST` | `/api/riders/{id}/location` | Matching `rider`, `admin` | Redis GEO/ZSET/Hash pipeline + ETA Pub/Sub fan-out (zero DB writes) |
| `GET` | `/api/riders/{id}/offers` | Matching `rider`, `admin` | Active unexpired `PENDING` offers: `{"offers": [{"offer_id", "order_id"}]}` |
| `POST` | `/api/riders/{id}/offers/{offerId}/accept` | Matching `rider`, `admin` | Atomic offer claim, capacity reservation, and assignment (`200` / `409`) |
| `POST` | `/api/riders/{id}/offers/{offerId}/reject` | Matching `rider`, `admin` | Mark offer `REJECTED` and re-enqueue order with boosted priority |
| `POST` | `/api/support/ask` | Authorized order actor | Tool-grounded Q&A + deterministic delay classifier + LLM fallback |
| `GET` | `/api/admin/invariants` | `admin` or `ENABLE_EVAL_HOOKS=true` | Live SQL invariant checks (`healthy`, `checks`, `checked_at`) |
| `GET` | `/api/dispatch/surge?lat=&lng=` | Public | Zone demand/supply ratio & surge multiplier |

### Unified Error Contract

Every error (`AppError`, HTTP exceptions, Pydantic validation errors, and unhandled `500`s) returns:

```json
{
  "error": {
    "code": "INVALID_STATE_TRANSITION",
    "message": "Cannot transition order from PICKED_UP to CANCELLED",
    "details": {}
  }
}
```

---

## Feature Checklist

- [x] **M1:** Project scaffold, `docker-compose.yml`, SQLAlchemy 2.0 schema + Alembic migration with partial unique indexes, unified error handlers, JWT auth & RBAC, `/api/eval/actors`, idempotent `POST /api/orders`, `GET /api/orders/:id`, `POST /api/orders/:id/status`, `/docs`
- [x] **M2:** Redis GEO location ingestion (zero DB writes on hot path), ETA calculator (Haversine + `1.35×` road factor), 60s offline sweeper, raw-body HMAC-SHA256 replay-safe `/api/payments/webhook`
- [x] **M3:** Async Lua-pop dispatch worker, tiered `GEOSEARCH`, `GET /api/riders/:id/offers`, atomic accept/reject transaction, 30s offer timeout sweeper, `/api/admin/invariants`, standalone `app.workers.run_all`
- [x] **M4:** SSE live tracking (`/api/orders/:id/track`) with `initial_snapshot` + dynamic ETA + 15s heartbeats, AI support (`/api/support/ask`) with 4 real tools + deterministic delay classifier + 5s-timeout LLM fallback
- [x] **M5:** Redis sliding-window rate limiter middleware, `/api/dispatch/surge`, route batching (`<= 1.5 km` pickup, `<= 45°` heading), full race test suite, async 200-order/100-rider simulator
- [x] **M6:** Hardened non-root `Dockerfile`, `render.yaml`, `fly.toml`, `README.md`, `ARCHITECTURE.md`

---

## Verification & Benchmarks

### Automated Test Suite

```powershell
docker compose exec api pytest -v
```

| Suite | Verified Result |
| --- | --- |
| `tests/test_dispatch_races.py` (50 parallel accepts, 300 orders / 100 riders stress test, late-accept timeout + re-offer, reject exclusion) | **4/4 passed** (56.35s) |
| `tests/test_bonus_and_batching.py` (sliding-window rate limiter, `/api/dispatch/surge`, compatible vs opposite route batching) | **3/3 passed** (1.36s) |
| `tests/test_auth_and_errors.py`, `tests/test_state_and_idempotency.py`, `tests/test_payment_webhook.py`, `tests/test_location_and_sweeper.py`, `tests/test_tracking_and_ai.py` | Verified per milestone (M1–M4) |

### Live 200-Order / 100-Moving-Rider Simulator

```powershell
docker compose exec api python scripts/simulate.py --base-url http://127.0.0.1:8000 --orders 200 --riders 100
```

**Measured Output:**

```text
Delivered:          200 / 200
Failed:             0
Elapsed:            120.17s (1.66 delivered/s)
Dispatch Latency:   p50=28930.0ms | p95=91518.2ms | avg=36667.5ms | max=111287.0ms
Invariants Healthy: true
{
  "healthy": true,
  "checks": {
    "double_assigned_orders": 0,
    "over_capacity_riders": 0,
    "unpaid_accepted_orders": 0,
    "stuck_expired_offers": 0
  }
}
```

> **Note on Dispatch Latency Profile:** All 200 orders completed with **0 failures** and **0 invariant violations**. The elevated p50/p95 queue wait (`28.9s` / `91.5s`) reflects running **100 polling riders + 200 instant-burst orders + a single in-process `dispatch_worker`** sharing one container and DB pool (`pool_size=20`). Because the worker processes one batch of 20 orders per cycle while riders continuously issue location pings and offer polls, tail orders wait in `dispatch:queue` until earlier offers resolve. In production, deploying dedicated worker replicas via `python -m app.workers.run_all` (`RUN_WORKERS_IN_PROCESS=false`) and increasing `DB_POOL_SIZE` / Redis Pub/Sub push notifications for riders dramatically reduces queue wait latency.

---

## Deployment

- **Docker:** Multi-stage-ready hardened [Dockerfile](file:///d:/Project/Tomato%20Live/Dockerfile) running as non-root `appuser` with built-in `/health` check and `${PORT:-8000}` binding.
- **Render:** [render.yaml](file:///d:/Project/Tomato%20Live/render.yaml) separates `tomato-live-api` (`RUN_WORKERS_IN_PROCESS=false`) from `tomato-live-workers` (`python -m app.workers.run_all`) with managed PostgreSQL 16 and Redis. *(Ensure `DATABASE_URL` uses the `postgresql+asyncpg://` driver scheme if your provider emits `postgres://` or `postgresql://`.)*
- **Fly.io:** [fly.toml](file:///d:/Project/Tomato%20Live/fly.toml) runs `alembic upgrade head` in `release_command`, keeps `min_machines_running = 1` so in-process workers remain active, and configures HTTP health checks on `/health`.

---

## AI Usage Log

| Area | How AI Assisted | Human Verification |
| --- | --- | --- |
| Scaffold, ORM & Alembic | Generated SQLAlchemy 2.0 schema, partial unique indexes, and initial migration (`0001_initial_schema.py`) | Adjusted Compose host ports (`5433`, `6380`), `pytest.ini` loop scopes, and verified migrations live |
| Core Services & Workers | Implemented idempotency, HMAC webhook verification, Redis GEO pipeline, Lua dispatch pop, atomic accept, sweepers, SSE, AI support, rate limiter | Executed all milestone pytest suites inside Docker and verified zero invariant violations |
| Race Test Hardening | Diagnosed shared Redis/Postgres interference from live background workers and isolated each test into `>= 85 km`-separated cells | Rebuilt Docker image and verified `test_dispatch_races.py` (4/4 passed in 56.35s) |
| Load Simulation & Docs | Authored `scripts/simulate.py`, deployment manifests (`render.yaml`, `fly.toml`, non-root `Dockerfile`), `README.md`, and `ARCHITECTURE.md` | Executed live 200-order / 100-rider simulation (`200/200` delivered, `0` failed, all invariants `0`) |
