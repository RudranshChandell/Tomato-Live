"""FastAPI application entrypoint for Tomato Live."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.eval import router as eval_router
from app.api.orders import router as orders_router
from app.api.payments import router as payments_router
from app.api.riders import router as riders_router
from app.api.support import router as support_router
from app.core.config import settings
from app.core.database import async_session_factory, dispose_engine
from app.core.errors import register_exception_handlers
from app.core.rate_limit import RateLimitMiddleware
from app.core.redis import close_redis, init_redis
from app.workers.dispatch_worker import run_dispatch_worker
from app.workers.offer_sweeper import run_offer_sweeper
from app.workers.offline_sweeper import run_offline_sweeper

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage Redis and database connection pool lifecycles."""
    logger.info("Starting Tomato Live API")
    redis_client = await init_redis()
    stop_event = asyncio.Event()
    worker_tasks: list[asyncio.Task[None]] = []

    if settings.RUN_WORKERS_IN_PROCESS:
        worker_tasks.extend(
            [
                asyncio.create_task(
                    run_dispatch_worker(
                        redis_client=redis_client,
                        session_factory=async_session_factory,
                        stop_event=stop_event,
                    ),
                    name="dispatch_worker",
                ),
                asyncio.create_task(
                    run_offer_sweeper(
                        redis_client=redis_client,
                        session_factory=async_session_factory,
                        stop_event=stop_event,
                    ),
                    name="offer_sweeper",
                ),
                asyncio.create_task(
                    run_offline_sweeper(
                        redis_client=redis_client,
                        session_factory=async_session_factory,
                        stop_event=stop_event,
                    ),
                    name="offline_sweeper",
                ),
            ]
        )

    try:
        yield
    finally:
        logger.info("Shutting down Tomato Live API")
        stop_event.set()
        for task in worker_tasks:
            task.cancel()
        for task in worker_tasks:
            with suppress(asyncio.CancelledError):
                await task
        await close_redis()
        await dispose_engine()


def create_app() -> FastAPI:
    """Build and configure the FastAPI application instance."""
    app = FastAPI(
        title="Tomato Live",
        description="Production-grade order dispatch and live tracking backend.",
        version="0.1.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_exception_handlers(app)

    app.include_router(admin_router)
    app.include_router(auth_router)
    app.include_router(eval_router)
    app.include_router(orders_router)
    app.include_router(riders_router)
    app.include_router(payments_router)
    app.include_router(support_router)

    return app


app = create_app()
