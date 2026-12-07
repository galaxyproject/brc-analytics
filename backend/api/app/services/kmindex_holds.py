"""Keeping a Logan search Galaxy wasn't there to take.

When the service Galaxy doesn't answer -- powered off for maintenance, say --
an anonymous search is written to kmindex_held_searches and the submit answers
202 with a hold id. The watcher sends it once Galaxy answers again; until then
the page polls the hold. Signed-in searches aren't held: the visitor's token
wouldn't last that long.
"""

import logging
import uuid
from typing import Optional

from app.core.config import get_settings
from app.core.galaxy_credential import GalaxyCredential
from app.db.crud import get_hold, hold_search, waiting_hold
from app.db.session import db_session
from app.models.galaxy import KmindexHoldStatus, KmindexQuerySubmission

logger = logging.getLogger(__name__)

HELD_MESSAGE = (
    "Galaxy isn't answering right now. Your search is saved and will start "
    "when it's back."
)
# What a search that can't be held is told, with Retry-After.
DOWN_MESSAGE = "Galaxy isn't answering right now. Try the search again later."
RETRY_AFTER_SECONDS = 300
QUEUE_DOWN_MESSAGE = "Galaxy isn't answering right now, so the queue can't be read."
STATUS_DOWN_MESSAGE = (
    "Galaxy isn't answering right now, so the search's status can't be read."
)


def can_hold(credential: Optional[GalaxyCredential]) -> bool:
    """Whether a search sent with this credential may be held: not a signed-in
    visitor's, whose token wouldn't outlast the wait."""
    return credential is None or credential.kind != "user"


async def hold_for_outage(
    search_key: str, submission: KmindexQuerySubmission, *, maybe_sent: bool = False
) -> Optional[uuid.UUID]:
    """
    Keep the search to send later.

    @param maybe_sent: the failed send connected and lost its answer, so
        Galaxy may have it; the watcher then resends it only once, later.

    @returns: the hold's id, the same one for the same search sent again while
        it waits; None when it can't be kept (no database, or one that
        failed), so the caller says to try later instead.
    """
    if not get_settings().DATABASE_URL:
        return None
    try:
        async with db_session() as db:
            hold = await hold_search(
                db,
                search_key=search_key,
                submission=submission.model_dump_json(),
                maybe_sent=maybe_sent,
            )
            await db.commit()
            return hold.id
    except Exception:
        # The visitor is told to try later either way; the traceback is what
        # says why the search couldn't be kept.
        logger.exception("Could not hold a search through the outage")
        return None


async def waiting_hold_for(search_key: str) -> Optional[uuid.UUID]:
    """
    The hold the same search is already waiting in, if any.

    @returns: its id, or None when there's none or no way to look; the caller
        then sends the search as usual, since a broken database shouldn't stop
        searches that otherwise don't need it.
    """
    if not get_settings().DATABASE_URL:
        return None
    try:
        async with db_session() as db:
            hold = await waiting_hold(db, search_key)
    except Exception:
        # Loud, since sending anyway can run a held search twice.
        logger.exception("Could not look for a held search; sending it anyway")
        return None
    return hold.id if hold is not None else None


def _parse(hold_id: str) -> Optional[uuid.UUID]:
    try:
        return uuid.UUID(hold_id)
    except ValueError:
        return None


async def hold_status(hold_id: str) -> Optional[KmindexHoldStatus]:
    """Where the hold has got to, or None for one there's no record of."""
    parsed = _parse(hold_id)
    if parsed is None or not get_settings().DATABASE_URL:
        return None
    async with db_session() as db:
        hold = await get_hold(db, parsed)
    if hold is None:
        return None
    if hold.status == "sent":
        status = "submitted" if hold.galaxy_job_id else "queued"
    elif hold.status == "waiting":
        status = "held"
    else:
        status = hold.status
    return KmindexHoldStatus(
        hold_id=str(hold.id),
        job_id=hold.galaxy_job_id,
        status=status,
        tool_request_id=hold.tool_request_id,
    )
