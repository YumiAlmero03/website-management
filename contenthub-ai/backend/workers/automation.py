"""aaPanel Cron and Supervisor entry points for the Phase 6 automation queue."""

from __future__ import annotations

import argparse
import os
import signal
import socket
from threading import Event
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.database import get_session_factory, reset_engine
from app.services.automation import dispatch_once, prune_history, run_worker_once
from app.services.monitoring.cron import CronOutcome, track_run

logger = get_logger("automation.worker")


def serve_worker(settings: Settings) -> None:
    stop = Event()
    worker_id = f"{socket.gethostname()[:70]}:{os.getpid()}:{uuid4().hex[:8]}"

    def shutdown(_signum: int, _frame: object) -> None:
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, shutdown)

    delay = settings.automation_worker_poll_seconds
    while not stop.is_set():
        try:
            worked = run_worker_once(settings, get_session_factory(), worker_id=worker_id)
            delay = settings.automation_worker_poll_seconds
        except SQLAlchemyError as exc:
            logger.warning("Worker database operation failed (%s). Retrying.", type(exc).__name__)
            reset_engine()
            stop.wait(delay)
            delay = min(60, delay * 2)
        else:
            if not worked:
                stop.wait(delay)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("dispatch", "work", "prune"))
    args = parser.parse_args()
    settings = get_settings()
    configure_logging(debug=settings.app_debug)
    if not settings.automation_managed_schedules:
        logger.info("Managed automation is disabled.")
        return 0

    def dispatch(outcome: CronOutcome) -> int:
        queued = dispatch_once(settings, get_session_factory())
        outcome.set("succeeded", f"Queued {queued} scheduled automation job(s).")
        print(outcome.detail)
        return 0

    try:
        if args.command == "work":
            serve_worker(settings)
        elif args.command == "prune":
            removed = prune_history(settings, get_session_factory())
            print(f"Pruned {removed} expired automation history record(s).")
        else:
            return track_run(settings, "automation", dispatch)
    except SQLAlchemyError as exc:
        logger.error(
            "Automation command failed (%s). Check MySQL and the migration.", type(exc).__name__
        )
        return 1
    finally:
        reset_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
