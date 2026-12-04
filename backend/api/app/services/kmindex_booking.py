"""Booking a kmindex job once Galaxy has made it.

Shared by the submit route, which books a job it got straight back, the poll
route, which books one a held search turned into, and the background pass,
which books held searches nobody is polling.
"""

import logging
from typing import Optional

from pydantic import ValidationError

from app.core.config import get_settings
from app.core.galaxy_credential import GalaxyCredential
from app.db.crud import create_galaxy_job, get_user_by_keycloak_sub
from app.db.session import db_session
from app.models.galaxy import KmindexQuerySubmission
from app.services import kmindex_pending
from app.services.galaxy_service import (
    GalaxyService,
    GalaxySubmitNotStarted,
    ToolRequestNotFound,
)
from app.services.kmindex_submissions import record_submission

logger = logging.getLogger(__name__)


async def record_ownership(
    *,
    galaxy_instance_url: str,
    galaxy_job_id: str,
    indexes: list[str],
    user_sub: Optional[str],
) -> None:
    """Put a signed-in visitor's job in their account. Never raises."""
    if not user_sub or not get_settings().DATABASE_URL:
        return
    # Lazy DB access on purpose: a Depends(get_db_session) here would 500 this
    # anonymous-capable route wherever DATABASE_URL is unset.
    try:
        async with db_session() as db:
            user = await get_user_by_keycloak_sub(db, user_sub)
            if user is not None:
                await create_galaxy_job(
                    db,
                    user_id=user.id,
                    galaxy_job_id=galaxy_job_id,
                    galaxy_instance_url=galaxy_instance_url,
                    tool="kmindex",
                    params={"indexes": indexes},
                )
                await db.commit()
    except Exception:
        logger.exception("Failed to record ownership for job %s", galaxy_job_id)


async def book_kmindex_job(
    galaxy_service: GalaxyService,
    job_id: str,
    submission: KmindexQuerySubmission,
    credential: Optional[GalaxyCredential],
) -> None:
    """Everything a web search's job needs once Galaxy has made it."""
    if credential is not None and credential.kind == "user":
        await record_ownership(
            galaxy_instance_url=galaxy_service.target.base_url,
            galaxy_job_id=job_id,
            indexes=list(submission.indexes),
            user_sub=credential.user_sub,
        )
    await record_submission(
        credential=credential,
        galaxy_job_id=job_id,
        source="native",
        submission=submission,
    )


async def resolve_queued_request(
    galaxy_service: GalaxyService, tool_request_id: str
) -> Optional[str]:
    """
    Look once for the job behind a queued search, booking it the first time
    it turns up.

    The booking uses what the submit kept -- whose search it was -- not the
    credential asking. Galaxy's tool request lookup has no owner check, so any
    credential sees the request; whether the caller may follow the job is the
    route's question, not this one's.

    @returns: the job id, or None while Galaxy still holds the request.
    @raises GalaxySubmitNotStarted: Galaxy failed the request.
    @raises ToolRequestNotFound: Galaxy has no such request.
    @raises Exception: Galaxy couldn't be asked.
    """
    cache = galaxy_service.cache
    record = await kmindex_pending.request_record(cache, tool_request_id)
    owner = record.get("user_sub") if record else None
    search = record.get("search") if record else None
    try:
        job_id = await galaxy_service.check_tool_request(tool_request_id)
    except (GalaxySubmitNotStarted, ToolRequestNotFound):
        # Gone, so the hold would only hand a resubmit the same dead
        # request.
        await kmindex_pending.forget(
            cache, kmindex_pending.request_key(tool_request_id)
        )
        if search:
            await kmindex_pending.release(cache, search, tool_request_id)
        raise
    if job_id is None:
        return None
    if record is None:
        logger.warning(
            f"Job {job_id} for tool request {tool_request_id} has no kept "
            "record, so it goes unbooked"
        )
        return job_id
    # From here the page follows the job, and the same search sent again is a
    # new one, as it is for any search that started on time.
    if search:
        await kmindex_pending.release(cache, search, tool_request_id)
    # Read before claiming: a claim taken for a record that won't read would
    # block the booking for good and fail this poll for nothing.
    try:
        submission = KmindexQuerySubmission(**record.get("submission", {}))
    except (TypeError, ValidationError):
        logger.warning(f"Kept search for {tool_request_id} no longer reads")
        return job_id
    if await kmindex_pending.claim_booking(cache, tool_request_id):
        credential = GalaxyCredential(
            kind=record.get("identity") or "service",
            secret="",
            user_sub=owner,
        )
        await book_kmindex_job(galaxy_service, job_id, submission, credential)
    return job_id
