"""Standalone CLI entrypoint running all Tomato Live background workers.

Usage:
    python -m app.workers.run_all
"""

import asyncio
import logging
import signal

from app.core.database import async_session_factory, dispose_engine
from app.core.redis import close_redis, init_redis
from app.workers.dispatch_worker import run_dispatch_worker
from app.workers.offer_sweeper import run_offer_sweeper
from app.workers.offline_sweeper import run_offline_sweeper

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


async def main() -> None:
    """Initialize shared pools and run dispatch, offer, and offline workers concurrently."""
    redis_client = await init_redis()
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            # Windows event loops do not support add_signal_handler for SIGTERM.
            signal.signal(sig, lambda *_args: stop_event.set())

    logger.info("Starting Tomato Live standalone worker suite")
    try:
        await asyncio.gather(
            run_dispatch_worker(redis_client, async_session_factory, stop_event=stop_event),
            run_offer_sweeper(redis_client, async_session_factory, stop_event=stop_event),
            run_offline_sweeper(redis_client, async_session_factory, stop_event=stop_event),
        )
    finally:
        logger.info("Shutting down standalone worker suite")
        await close_redis()
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
