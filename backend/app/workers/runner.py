"""Standalone durable worker runner: python -m app.workers.runner [--once] [--poll-seconds 2.0]."""

from __future__ import annotations

import argparse
import signal
import socket
import time
from types import FrameType

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.policy import get_authorized_project_keys
from app.db.base import init_db_runtime
from app.db.models import Meeting, ProcessingRun, User
from app.services.pipeline_service import execute_processing_run
from app.workers.queue import claim_next_job, complete_job, fail_job, recover_expired_leases

logger = get_logger(__name__)

_SHUTDOWN_REQUESTED = False


def _handle_signal(_signum: int, _frame: FrameType | None) -> None:
    global _SHUTDOWN_REQUESTED
    _SHUTDOWN_REQUESTED = True
    logger.info("worker_shutdown_signal_received")


def run_once(worker_id: str) -> bool:
    """Process a single durable job if available. Returns True if a job was executed."""
    settings = get_settings()
    _engine, factory = init_db_runtime(settings)
    with factory() as db:
        recovered = recover_expired_leases(db)
        if recovered:
            logger.info("recovered_expired_leases", count=recovered)
        job = claim_next_job(db, worker_id=worker_id)
        if job is None:
            return False
        logger.info("worker_job_claimed", job_id=job.id, job_type=job.job_type, entity_id=job.entity_id)
        try:
            if job.job_type == "pipeline_run":
                run = db.get(ProcessingRun, job.entity_id)
                if run is None:
                    fail_job(db, job_id=job.id, error_message="Processing run not found", permanent=True)
                    return True
                meeting = db.get(Meeting, run.meeting_id)
                if meeting is None:
                    fail_job(db, job_id=job.id, error_message="Meeting not found", permanent=True)
                    return True
                creator = db.get(User, meeting.created_by_user_id)
                auth_keys = get_authorized_project_keys(db, creator) if creator else {meeting.project_key}
                execute_processing_run(
                    db,
                    run=run,
                    meeting=meeting,
                    authorized_project_keys=auth_keys,
                    settings=settings,
                    actor_user_id=None,
                )
            complete_job(db, job_id=job.id)
            logger.info("worker_job_completed", job_id=job.id, job_type=job.job_type)
        except Exception as exc:
            logger.error("worker_job_failed", job_id=job.id, error_type=type(exc).__name__)
            fail_job(db, job_id=job.id, error_message=type(exc).__name__)
        return True


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Talk to Ticket durable background worker")
    parser.add_argument("--once", action="store_true", help="Process at most one queued job and exit.")
    parser.add_argument("--poll-seconds", type=float, default=2.0, help="Idle poll interval in seconds.")
    args = parser.parse_args(argv)

    configure_logging("INFO")
    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    worker_id = f"{socket.gethostname()}-worker"
    logger.info("worker_started", worker_id=worker_id, once=args.once)
    if args.once:
        run_once(worker_id)
        return

    poll_seconds = max(0.25, float(args.poll_seconds))
    while not _SHUTDOWN_REQUESTED:
        did_work = run_once(worker_id)
        if not did_work and not _SHUTDOWN_REQUESTED:
            time.sleep(poll_seconds)
    logger.info("worker_stopped", worker_id=worker_id)


if __name__ == "__main__":
    main()
