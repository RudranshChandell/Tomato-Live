# Tomato Live

Production-grade async order dispatch and live tracking backend engineered for a city processing **50,000 orders/day**, built with **FastAPI**, **PostgreSQL 16 (SQLAlchemy 2.0 asyncpg + Alembic)**, and **Redis 7 (GEO, ZSET, Hash, Pub/Sub, Lua)** — paired with a glassmorphic real-time Command Center frontend.

| Proof Metric | Verified Result |
| --- | --- |
| **Test Suite** | **27/27 passed** (`0` warnings) |
| **50 Parallel Accepts Race** | **1× `200 OK`** · **49× `409 Conflict`** |
| **Live Simulator (200 orders / 100 riders)** | **200/200 delivered** · **0 failed** |
| **SQL Invariants (`/api/admin/invariants`)** | **0 violations** (`double_assigned=0`, `over_capacity=0`, `unpaid=0`, `stuck=0`) |
| **AI Support Concierge** | **Zero-failure fallback** (4 real DB/Redis tools, 5s LLM timeout) |

---

## Live Demo

- **Frontend (Command Center):** https://tomato-live-pi.vercel.app/
- **Backend API (Render):** https://tomato-api-sltg.onrender.com/
- **Interactive API Docs (Swagger):** https://tomato-api-sltg.onrender.com/docs
- **Health Check:** https://tomato-api-sltg.onrender.com/health
- **Live SQL Invariants:** https://tomato-api-sltg.onrender.com/api/admin/invariants

> **Note:** The backend runs on Render's free tier, so the first request after inactivity may take ~50 seconds to wake up.

### Verified Live End-to-End Check

| Check | Result |
| --- | --- |
| `GET /health` | `200` — `postgres: ok`, `redis: ok` |
| `GET /docs` (Swagger UI) | `200` — OpenAPI 3.1 UI loaded cleanly |
| `GET /api/admin/invariants` (pre- & post-demo) | `200` — `healthy: true`, `0` violations |
| CORS & Console (Vercel → Render) | `0` console, CORS, or mixed-content errors |
| Seed & Launch Demo + SSE Live Tracking | `SSE LIVE` active (`initial_snapshot`, `offer_created`, `rider_assigned`, live `location_update` pings) |
| Lifecycle (`READY → PICKED_UP → DELIVERED`) | All transitions `200`; capacity released on delivery |
| AI Support (`POST /api/support/ask`) | `200` — grounded `DELIVERED` answer with all 4 `tools_called` |

### 5-Minute Curl Verification Script

```bash
# 1. Backend health check (PostgreSQL + Redis)
curl -s https://tomato-api-sltg.onrender.com/health | jq .
# Expected:
# {
#   "status": "ok",
#   "checks": { "postgres": "ok", "redis": "ok" },
#   "checked_at": "2026-12-23T05:20:56.561220+00:00"
# }

# 2. Live SQL invariant checks (zero violations expected)
curl -s https://tomato-api-sltg.onrender.com/api/admin/invariants | jq .
# Expected:
# {
#   "healthy": true,
#   "checks": {
#     "double_assigned_orders": 0,
#     "over_capacity_riders": 0,
#     "unpaid_accepted_orders": 0,
#     "stuck_expired_offers": 0
#   },
#   "checked_at": "2026-12-23T05:24:40.715808+00:00"
# }

# 3. Read-only live operational metrics
curl -s https://tomato-api-sltg.onrender.com/api/admin/metrics | jq .
# Expected:
# {
#   "orders_by_status": {
#     "PLACED": 0,
#     "ACCEPTED": 0,
#     "READY": 0,
#     "PICKED_UP": 0,
#     "DELIVERED": 1,
#     "CANCELLED": 0
#   },
#   "riders_online": 10,
#   "pending_offers": 0,
#   "active_assignments": 0,
#   "timestamp": "2026-12-23T05:25:00.000000+00:00"
# }
```

---

## Frontend Command Center

![Tomato Live Command Center](docs/screenshot.png)

A frosted-glass operations dashboard (`frontend/`) built with **Vite + React 18 + TypeScript + Tailwind CSS + Framer Motion + Leaflet** over OpenStreetMap dark-filtered tiles (no map API key required).

```powershell
cd frontend
Copy-Item .env.example .env
npm install
npm run dev
```

Open **`http://localhost:5173`** while the backend runs at `http://localhost:8000`.

### 60-Second Judge Demo Flow

1. **Seed & Launch Demo:** Click the top-right **Seed & Launch Demo** button to seed 10 moving riders, 3 kitchens, and 2 customers (`POST /api/eval/actors`), create an idempotent order (`POST /api/orders`), sign & send `POST /api/payments/webhook` via Web Crypto HMAC-SHA256, and activate Auto-Pilot GPS pings.
2. **Live SSE Tracking:** Watch the right drawer open on `GET /api/orders/{id}/track?token=<jwt>` with the animated state pipeline (`PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`), ticking `mm:ss` ETA countdown, pulsing rider heading arrow gliding across the dark map, and live event timeline. Step through **Mark READY → Accept Offer → Mark PICKED_UP → Mark DELIVERED**.
3. **AI Support Concierge:** Open **AI Support** (bottom-right), ask *"Where is my order?"*, and inspect the grounded response with its color-coded `DelayReason` badge, delayed minutes, ETA pill, and `tools_called` evidence chips.
4. **Live SQL Invariants:** Check the glowing emerald status dots in the top command dock — or hit `http://localhost:8000/api/admin/invariants` directly — confirming `healthy: true` with `0` violations across all four SQL checks.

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
| Full Test Suite (`pytest -v` as non-root `appuser`, `cache_dir = /tmp/pytest_cache`) | **27/27 passed** (`0` warnings) |
| `tests/test_dispatch_races.py` (50 parallel accepts, 300 orders / 100 riders stress test, late-accept timeout + re-offer, reject exclusion) | **4/4 passed** (56.35s) |
| `tests/test_bonus_and_batching.py` (sliding-window rate limiter, `/api/dispatch/surge`, compatible vs opposite route batching) | **3/3 passed** (1.36s) |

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

- **Docker:** Multi-stage-ready hardened [Dockerfile](Dockerfile) running as non-root `appuser` with built-in `/health` check and `${PORT:-8000}` binding.
- **Render:** [render.yaml](render.yaml) separates `tomato-live-api` (`RUN_WORKERS_IN_PROCESS=false`) from `tomato-live-workers` (`python -m app.workers.run_all`) with managed PostgreSQL 16 and Redis. *(Ensure `DATABASE_URL` uses the `postgresql+asyncpg://` driver scheme if your provider emits `postgres://` or `postgresql://`.)*
- **Fly.io:** [fly.toml](fly.toml) runs `alembic upgrade head` in `release_command`, keeps `min_machines_running = 1` so in-process workers remain active, and configures HTTP health checks on `/health`.

---

## AI Usage Log

| Area | How AI Assisted | Human Verification |
| --- | --- | --- |
| Scaffold, ORM & Alembic | Generated SQLAlchemy 2.0 schema, partial unique indexes, and initial migration (`0001_initial_schema.py`) | Adjusted Compose host ports (`5433`, `6380`), `pytest.ini` loop scopes, and verified migrations live |
| Core Services & Workers | Implemented idempotency, HMAC webhook verification, Redis GEO pipeline, Lua dispatch pop, atomic accept, sweepers, SSE, AI support, rate limiter | Executed all milestone pytest suites inside Docker and verified zero invariant violations |
| Race Test Hardening | Diagnosed shared Redis/Postgres interference from live background workers and isolated each test into `>= 85 km`-separated cells | Rebuilt Docker image and verified `test_dispatch_races.py` (4/4 passed in 56.35s) |
| Load Simulation & Docs | Authored `scripts/simulate.py`, deployment manifests (`render.yaml`, `fly.toml`, non-root `Dockerfile`), `README.md`, and `ARCHITECTURE.md` | Executed live 200-order / 100-rider simulation (`200/200` delivered, `0` failed, all invariants `0`) |
| Live Verification & Metrics | Audited deployed Render/Vercel stack (`openapi.json`, CORS, SSE, lifecycle, AI tools) and added read-only `GET /api/admin/metrics` + pytest coverage | Confirmed `17/17` required endpoints, `0` invariant violations pre-/post-demo, and grounded AI support responses live |
