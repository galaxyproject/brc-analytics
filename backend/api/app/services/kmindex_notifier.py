"""The background pass that tells Logan searchers how their search ended.

Every minute or so it walks the pending notifications, oldest first: follows a
held tool request to its job, asks the job's Galaxy whether it has finished,
merges a finished one so the link opens on ready results, and sends the one
email. The merge takes the native lane without waiting, so it only runs when no
one viewing results needs the slot; otherwise it tries again next pass.

Everything runs as the service account. Only anonymous searches can ask for an
email for now, and those all run under it.
"""

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from bioblend import ConnectionError as BioblendConnectionError

from app.core.config import get_settings
from app.core.dependencies import get_service_galaxy
from app.db.crud import (
    expire_stale_notifications,
    finish_notification,
    pending_notifications,
    purge_finished_notifications,
    set_notification_job,
    touch_notification,
)
from app.db.session import db_session
from app.models.galaxy import GalaxyJobState
from app.services import kmindex_pending, notification_mailer
from app.services.galaxy_service import (
    GalaxyJobAggregating,
    GalaxyJobFailed,
    GalaxyJobNotComplete,
    GalaxyJobNotFound,
    GalaxyService,
    GalaxySubmitNotStarted,
    ToolRequestNotFound,
    galaxy_says_missing,
)
from app.services.kmindex_booking import resolve_queued_request
from app.services.notification_mailer import NotifyKind, notifications_enabled

logger = logging.getLogger(__name__)

_FINISHED_STATUS: dict[str, str] = {
    "failed": "failed_sent",
    "ready": "sent",
    "stopped": "stopped_sent",
}


@dataclass
class _Pending:
    """What the pass needs of a row, read once so no session stays open."""

    id: uuid.UUID
    email: str
    result_url: str
    created_at: datetime
    galaxy_job_id: Optional[str]
    tool_request_id: Optional[str]


def _aware(moment: datetime) -> datetime:
    # SQLite hands timezone-aware columns back naive; they were written as UTC.
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _link(row: _Pending) -> str:
    if row.galaxy_job_id:
        return row.result_url + row.galaxy_job_id
    # No job ever existed, so there are no results to open: the search page.
    return row.result_url.removesuffix("job=").rstrip("?&")


async def _write(action, *args) -> None:
    async with db_session() as db:
        await action(db, *args)
        await db.commit()


async def _outcome(galaxy: GalaxyService, row: _Pending) -> Optional[NotifyKind]:
    """How the row's search ended, or None while it hasn't."""
    if not row.galaxy_job_id:
        try:
            job_id = await resolve_queued_request(galaxy, row.tool_request_id)
        except (GalaxySubmitNotStarted, ToolRequestNotFound):
            return "failed"
        if job_id is None:
            return None
        row.galaxy_job_id = job_id
        await _write(set_notification_job, row.id, job_id)

    reader = galaxy.for_job(row.galaxy_job_id)
    try:
        status = await reader.get_job_status(row.galaxy_job_id)
    except GalaxyJobNotFound as e:
        # The job routes answer any 404 as missing; here a wrong call mails
        # "failed" to everyone mid-outage, so only Galaxy's own word counts.
        # A job that really is gone gets "stopped" at the watch limit.
        cause = e.__cause__
        if isinstance(cause, BioblendConnectionError) and galaxy_says_missing(
            cause.status_code, cause.body
        ):
            return "failed"
        return None
    # is_complete counts a paused job, so that a page stops polling it. It can
    # still be resumed -- every job pauses when the service account is over
    # quota -- and the watcher can wait: the watch limit sends "stopped".
    if not status.is_complete or status.state == GalaxyJobState.PAUSED:
        return None
    if not status.is_successful:
        return "failed"
    try:
        await reader.get_kmindex_results(
            row.galaxy_job_id, limit=1, lane="native", wait=False
        )
    except (GalaxyJobAggregating, GalaxyJobNotComplete):
        return None
    except GalaxyJobFailed:
        return "failed"
    return "ready"


async def _advance(galaxy: GalaxyService, row: _Pending, now: datetime) -> str:
    """Move one row on; returns the count it lands in."""
    settings = get_settings()
    if now - _aware(row.created_at) > timedelta(days=settings.NOTIFY_WATCH_DAYS):
        kind: Optional[NotifyKind] = "stopped"
    else:
        kind = await _outcome(galaxy, row)
    if kind is None:
        await _write(touch_notification, row.id)
        return "waiting"
    sent = await notification_mailer.send(kind, row.email, _link(row), str(row.id))
    if sent == "retry":
        await _write(touch_notification, row.id)
        return "waiting"
    status = _FINISHED_STATUS[kind] if sent == "sent" else "undeliverable"
    await _write(finish_notification, row.id, status)
    return status


async def book_held_requests(galaxy: GalaxyService, *, batch: int = 200) -> int:
    """
    Follow every held search to its job and book it, whether anyone is polling.

    Booking is its kmindex_submissions row and a signed-in visitor's
    ownership, so a tab closed before Galaxy makes the job still gets both.

    @param galaxy: the service account's primary Galaxy; tool request lookups
        have no owner check, so it sees every visitor's request.
    @param batch: how many held requests one pass looks at.
    @returns: how many turned into jobs this pass.
    """
    found = 0
    for tool_request_id in await kmindex_pending.held_request_ids(galaxy.cache, batch):
        try:
            if await resolve_queued_request(galaxy, tool_request_id):
                found += 1
        except (GalaxySubmitNotStarted, ToolRequestNotFound):
            # Dead in Galaxy; resolve_queued_request has already let it go.
            continue
        except Exception as e:
            logger.warning(
                f"Could not check held tool request {tool_request_id}: "
                f"{type(e).__name__}"
            )
    return found


async def notify_pass(
    galaxy: GalaxyService, *, now: datetime, batch: int = 50
) -> dict[str, int]:
    """
    One pass over the pending notifications.

    @param galaxy: the service account's Galaxy, where searches are submitted;
        each job is read on its own Galaxy through for_job.
    @param now: the time to judge the watch limit against.
    @param batch: how many rows one pass takes, oldest first.
    @returns: how many rows ended in each state this pass.
    """
    counts = dict.fromkeys(
        ("sent", "failed_sent", "stopped_sent", "undeliverable", "waiting", "errors"),
        0,
    )
    async with db_session() as db:
        rows = [
            _Pending(
                created_at=row.created_at,
                email=row.email,
                galaxy_job_id=row.galaxy_job_id,
                id=row.id,
                result_url=row.result_url,
                tool_request_id=row.tool_request_id,
            )
            for row in await pending_notifications(db, batch)
            if row.email
        ]
    for row in rows:
        try:
            counts[await _advance(galaxy, row, now)] += 1
        except Exception as e:
            # One search Galaxy can't answer for must not hold up the rest, and
            # an outage is every row at once: a warning, not an error per row
            # per minute.
            logger.warning(
                "Notification %s: couldn't move on this pass (%s)",
                row.id,
                type(e).__name__,
            )
            counts["errors"] += 1
            with suppress(Exception):
                await _write(touch_notification, row.id)

    await sweep_notifications(now)
    return counts


# How long past the watch limit a row may still wait on the mailer before its
# address is dropped regardless.
DEADLINE_GRACE = timedelta(days=2)


async def sweep_notifications(now: datetime) -> None:
    """
    Close what has outlived the hard deadline and delete what has outlived
    retention. Runs whether or not sending is on, so switching email off never
    leaves addresses sitting in the table.
    """
    settings = get_settings()
    deadline = timedelta(days=settings.NOTIFY_WATCH_DAYS) + DEADLINE_GRACE
    retention = timedelta(days=settings.NOTIFY_RETENTION_DAYS)
    async with db_session() as db:
        expired = await expire_stale_notifications(db, now - deadline)
        await purge_finished_notifications(db, now - retention)
        await db.commit()
    if expired:
        logger.warning("Closed %d notifications past their deadline unsent", expired)


async def run_once(galaxy: GalaxyService) -> None:
    """One pass: book held searches, then send whatever emails are due."""
    booked = await book_held_requests(galaxy)
    if booked:
        logger.info("Booked %d held Logan searches", booked)
    settings = get_settings()
    now = datetime.now(timezone.utc)
    if notifications_enabled(settings):
        counts = await notify_pass(galaxy, now=now)
        if any(counts.values()):
            logger.info("Logan notification pass: %s", counts)
    elif settings.DATABASE_URL:
        await sweep_notifications(now)


async def _loop() -> None:
    # The process's own service Galaxy, which carries the SRA mirror: merges
    # made without it write no export, and the job then has no download until
    # its aggregate expires.
    galaxy = get_service_galaxy()
    interval = get_settings().NOTIFY_INTERVAL_SECONDS
    while True:
        try:
            await run_once(galaxy)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Logan watcher pass failed")
        await asyncio.sleep(interval)


def start_notifier_task() -> Optional[asyncio.Task]:
    """Start the watcher, or explain why there isn't one."""
    if not get_settings().GALAXY_API_KEY:
        logger.info("No Logan watcher: GALAXY_API_KEY is unset")
        return None
    if not notifications_enabled(get_settings()):
        logger.info(
            "Logan watcher books held searches only; email notifications are off"
        )
    return asyncio.create_task(_loop())


@asynccontextmanager
async def lifecycle():
    """Run the watcher for the app's lifetime."""
    task = start_notifier_task()
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
