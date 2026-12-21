"""FastAPI application entrypoint for Tomato Live."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.eval import router as eval_router
from app.api.orders import router as orders_router
from app.core.database import dispose_engine
from app.core.errors import register_exception_handlers
from app.core.redis import close_redis, init_redis

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage Redis and database connection pool lifecycles."""
    logger.info("Starting Tomato Live API")
    await init_redis()
    try:
        yield
    finally:
        logger.info("Shutting down Tomato Live API")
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

    return app


app = create_app()
