"""Database-backed job queue helpers (claim/complete/fail)."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import JobStatus, JobType
from app.models import Job

logger = logging.getLogger(__name__)


def enqueue(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_type: JobType,
    document_id: uuid.UUID | None = None,
    max_attempts: int = 3,
    delay_seconds: float = 0.0,
) -> Job:
    """Add a job to the current unit of work (caller commits)."""
    run_after = datetime.now(UTC) + timedelta(seconds=delay_seconds)
    job = Job(
        user_id=user_id,
        document_id=document_id,
        job_type=job_type,
        status=JobStatus.QUEUED,
        max_attempts=max_attempts,
        run_after=run_after,
    )
    session.add(job)
    return job


async def claim_job(session: AsyncSession, worker_id: str) -> Job | None:
    """Claim one due job atomically (``FOR UPDATE SKIP LOCKED``)."""
    statement = (
        select(Job)
        .where(Job.status == JobStatus.QUEUED, Job.run_after <= func.now())
        .order_by(Job.run_after, Job.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = await session.scalar(statement)
    if job is None:
        await session.rollback()
        return None
    job.status = JobStatus.RUNNING
    job.locked_at = datetime.now(UTC)
    job.locked_by = worker_id
    job.attempts += 1
    await session.commit()
    await session.refresh(job)
    return job


async def complete_job(session: AsyncSession, job: Job) -> None:
    job.status = JobStatus.DONE
    job.locked_at = None
    job.locked_by = None
    job.last_error = None
    await session.commit()


async def fail_job(
    session: AsyncSession,
    job: Job,
    error: str,
    *,
    backoff_base_seconds: float = 2.0,
) -> None:
    """Retry with exponential backoff, or mark the job dead."""
    job.last_error = error[:4000]
    job.locked_at = None
    job.locked_by = None
    if job.attempts >= job.max_attempts:
        job.status = JobStatus.DEAD
        logger.error(
            "Job exhausted retries",
            extra={"job_id": str(job.id), "document_id": str(job.document_id)},
        )
    else:
        job.status = JobStatus.QUEUED
        delay = backoff_base_seconds * (2 ** max(0, job.attempts - 1))
        job.run_after = datetime.now(UTC) + timedelta(seconds=delay)
    await session.commit()
