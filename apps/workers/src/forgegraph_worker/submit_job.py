import asyncio

from arq.connections import RedisSettings, create_pool


async def main():
    redis = await create_pool(RedisSettings.from_dsn("redis://localhost:6379/0"))
    try:
        job = await redis.enqueue_job("health_check")
        if job is None:
            print("Job was not enqueued.")
            return
        print(f"Job enqueued successfully: {job.job_id}")
    finally:
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(main())
