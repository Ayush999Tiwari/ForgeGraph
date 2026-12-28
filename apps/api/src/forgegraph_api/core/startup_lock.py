
import asyncio
import logging
from contextlib import asynccontextmanager
from uuid import uuid4

logger = logging.getLogger(__name__)

LOCK_KEY = "forgegraph:worker:startup:lock"
LOCK_TTL_SECONDS = 900
LOCK_WAIT_SECONDS = 120
LOCK_RETRY_INTERVAL = 2
LOCK_RENEW_INTERVAL = 30

RENEW_LOCK_SCRIPT = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("EXPIRE", KEYS[1], ARGV[2])
end
return 0
"""

RELEASE_LOCK_SCRIPT = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
end
return 0
"""


async def acquire_startup_lock(redis) -> str:
    """Acquire the distributed worker startup lock."""
    token = str(uuid4())
    deadline = (
        asyncio.get_running_loop().time() + LOCK_WAIT_SECONDS
    )

    while asyncio.get_running_loop().time() < deadline:
        acquired = await redis.set(
            LOCK_KEY,
            token,
            nx=True,
            ex=LOCK_TTL_SECONDS,
        )

        if acquired:
            logger.warning(
                "WORKER STARTUP LOCK ACQUIRED | ttl=%ss",
                LOCK_TTL_SECONDS,
            )
            return token

        logger.info("WORKER STARTUP LOCK BUSY | waiting")

        await asyncio.sleep(LOCK_RETRY_INTERVAL)

    raise TimeoutError(
        "Could not acquire ForgeGraph worker startup lock "
        f"within {LOCK_WAIT_SECONDS} seconds."
    )


async def renew_startup_lock(redis, token: str) -> bool:
    """Renew the lease only if this worker still owns the lock."""
    renewed = await redis.eval(
        RENEW_LOCK_SCRIPT,
        1,
        LOCK_KEY,
        token,
        LOCK_TTL_SECONDS,
    )

    return bool(renewed)


async def release_startup_lock(redis, token: str) -> bool:
    """Release the lock only if this worker still owns it."""
    released = await redis.eval(
        RELEASE_LOCK_SCRIPT,
        1,
        LOCK_KEY,
        token,
    )

    if released:
        logger.warning("WORKER STARTUP LOCK RELEASED")
        return True

    logger.warning(
        "WORKER STARTUP LOCK RELEASE SKIPPED | ownership lost"
    )
    return False


async def _renew_startup_lock(
    redis,
    token: str,
    owner_task: asyncio.Task,
) -> None:
    """Keep the lease alive and cancel startup if ownership is lost."""
    try:
        while True:
            await asyncio.sleep(LOCK_RENEW_INTERVAL)

            renewed = await renew_startup_lock(redis, token)

            if not renewed:
                logger.critical(
                    "WORKER STARTUP LOCK OWNERSHIP LOST | "
                    "cancelling startup"
                )
                owner_task.cancel()
                return

            logger.debug(
                "WORKER STARTUP LOCK RENEWED | ttl=%ss",
                LOCK_TTL_SECONDS,
            )

    except asyncio.CancelledError:
        raise

    except Exception:
        logger.exception(
            "WORKER STARTUP LOCK RENEWAL FAILED | cancelling startup"
        )
        owner_task.cancel()


@asynccontextmanager
async def startup_lock(redis):
    """
    Acquire a renewable distributed startup lock.

    Startup is cancelled if ownership cannot be renewed.
    """
    token = await acquire_startup_lock(redis)
    owner_task = asyncio.current_task()

    if owner_task is None:
        await release_startup_lock(redis, token)
        raise RuntimeError(
            "Startup lock requires an active asyncio task."
        )

    renewal_task = asyncio.create_task(
        _renew_startup_lock(
            redis,
            token,
            owner_task,
        ),
        name="forgegraph-startup-lock-renewal",
    )

    try:
        yield token

    finally:
        renewal_task.cancel()

        try:
            await renewal_task
        except asyncio.CancelledError:
            pass

        await release_startup_lock(redis, token)
