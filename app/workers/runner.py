"""Asyncio worker loop over the database-backed job queue.

Handlers are registered by feature modules (see ``register_handler``). The loop
is only started when at least one handler exists, so an unfinished pipeline can
still queue jobs safely.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import JobType
from app.models import Job
from app.services.jobs import claim_job, complete_job, fail_job

logger = logging.getLogger(__name__)

JobHandler = Callable[[FastAPI, AsyncSession, Job], Awaitable[None]]

JOB_HANDLERS: dict[str, JobHandler] = {}


def register_handler(job_type: JobType, handler: JobHandler) -> None:
    JOB_HANDLERS[job_type.value] = handler


def worker_identity(index: int = 0) -> str:
    return f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}:{index}"


async def _load_job(session: AsyncSession, job_id: uuid.UUID) -> Job | None:
    """Re-fetch a job after a handler may have rolled back or committed."""
    return await session.get(Job, job_id)


async def execute_job(app: FastAPI, session: AsyncSession, job: Job) -> None:
    """Run one claimed job and mark it done/failed (used by the loop and tests)."""
    settings = app.state.settings
    job_id = job.id
    handler = JOB_HANDLERS.get(job.job_type)
    if handler is None:
        await fail_job(
            session,
            job,
            f"No handler registered for job type '{job.job_type}'",
            backoff_base_seconds=0,
        )
        return

    try:
        await handler(app, session, job)
    except Exception as exc:  # noqa: BLE001 - handler failures are recorded
        await session.rollback()
        fresh = await _load_job(session, job_id)
        if fresh is not None:
            await fail_job(
                session,
                fresh,
                f"{exc.__class__.__name__}: {exc}",
                backoff_base_seconds=settings.job_backoff_base_seconds,
            )
        logger.exception("Job failed", extra={"job_id": str(job_id)})
    else:
        fresh = await _load_job(session, job_id)
        if fresh is not None:
            await complete_job(session, fresh)


async def worker_loop(app: FastAPI, index: int, poll_interval: float) -> None:
    """Claim and execute jobs forever (until cancelled)."""
    worker_id = worker_identity(index)
    logger.info("Worker started")

    while True:
        try:
            async with app.state.db.session_factory() as session:
                job = await claim_job(session, worker_id)
                if job is None:
                    await asyncio.sleep(poll_interval)
                    continue
                await execute_job(app, session, job)
        except asyncio.CancelledError:
            logger.info("Worker stopped")
            raise
        except Exception:  # noqa: BLE001 - the loop must survive transient DB errors
            logger.exception("Worker loop error")
            await asyncio.sleep(poll_interval)


def start_workers(app: FastAPI, concurrency: int, poll_interval: float) -> list[asyncio.Task[None]]:
    if not JOB_HANDLERS:
        logger.warning("No job handlers registered; processing worker is idle")
        return []
    tasks = [
        asyncio.create_task(worker_loop(app, index, poll_interval), name=f"job-worker-{index}")
        for index in range(concurrency)
    ]
    return tasks


async def stop_workers(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
