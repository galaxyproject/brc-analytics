"""Galaxy API integration endpoints."""

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from bioblend import ConnectionError as BioblendConnectionError
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from app.core.cache import CacheService
from app.core.config import get_settings
from app.core.dependencies import (
    check_rate_limit,
    check_submit_rate_limit,
    get_cache_service,
    get_galaxy_credential,
    get_gene_catalog_service,
    get_sra_mirror_service,
)
from app.core.errors import GalaxyDownHTTPException
from app.core.galaxy_credential import GalaxyCredential
from app.core.rate_limit import client_ip
from app.models.galaxy import (
    GalaxyAccountStatus,
    GalaxyJobResponse,
    GalaxyJobResult,
    GalaxyJobStatus,
    GalaxyJobSubmission,
    KmindexGeneSubmission,
    KmindexHoldStatus,
    KmindexOrder,
    KmindexQuerySubmission,
    KmindexQueueHistory,
    KmindexQueueStatus,
    KmindexResults,
    KmindexSearch,
    KmindexSort,
    KmindexSubmitHeld,
    KmindexSubmitQueued,
    KmindexSummary,
    KmindexToolRequestStatus,
    KmindexWebSubmission,
)
from app.models.logan import JOB_ID_PATTERN
from app.services import kmindex_holds, kmindex_notify, kmindex_pending
from app.services.galaxy_service import (
    AggregationLane,
    GalaxyAccountNotLinkedError,
    GalaxyJobAggregating,
    GalaxyJobFailed,
    GalaxyJobNotComplete,
    GalaxyJobNotFound,
    GalaxyNotAnswering,
    GalaxyService,
    GalaxySubmitNotStarted,
    KmindexExportEmpty,
    KmindexExportTooLarge,
    KmindexFiltersUnavailable,
    KmindexQueryUnavailable,
    KmindexUnknownIndex,
    ShardFetchError,
    ToolRequestNotFound,
    ToolRequestPending,
    _read_not_answered,
    galaxy_never_got_it,
    is_galaxy_outage,
    is_unlinked_account_error,
    outage_cause,
    usable_export_file,
)
from app.services.gene_catalog import GeneCatalogService
from app.services.kmindex_booking import book_kmindex_job, resolve_queued_request
from app.services.kmindex_filters import (
    KmindexFilters,
    iter_subset_tsv,
    parse_filter_params,
    subset_row_count,
)
from app.services.logan_jobs import submission_fingerprint
from app.services.notification_mailer import notifications_enabled
from app.services.sra_mirror import (
    SRAMirrorService,
    export_download_name,
    export_file_path,
    export_row_count,
    iter_export_tsv,
)

logger = logging.getLogger(__name__)
router = APIRouter()

# Long enough for any message we write ourselves; anything past it is someone
# else's response body.
MAX_ERROR_DETAIL_CHARS = 300
_HTML_MARKERS = ("<!doctype", "<html", "<head", "<body", "<title")


def _upstream_error(e: BaseException) -> tuple[Optional[int], str]:
    """The HTTP status Galaxy answered with, and its body, from the cause chain.

    Only `__cause__` is followed: every wrapping site re-raises with `from e`,
    and `__context__` would also pick up an earlier, already-handled Galaxy
    error that has nothing to do with this one.
    """
    seen: set[int] = set()
    current: Optional[BaseException] = e
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, BioblendConnectionError) and current.status_code:
            return current.status_code, str(current.body or "")
        if isinstance(current, ShardFetchError):
            return current.status, ""
        current = current.__cause__
    return None, ""


def _short_text(text: str) -> Optional[str]:
    """Collapse whitespace and cap the length; None for empty or HTML text."""
    text = " ".join(text.split())
    if not text or any(marker in text.lower() for marker in _HTML_MARKERS):
        return None
    if len(text) > MAX_ERROR_DETAIL_CHARS:
        text = text[:MAX_ERROR_DETAIL_CHARS].rstrip() + "..."
    return text


def _galaxy_message(body: str) -> Optional[str]:
    """Galaxy's own error text from a 4xx body: its JSON err_msg, or plain text."""
    try:
        parsed = json.loads(body)
    except ValueError:
        return _short_text(body)
    if isinstance(parsed, dict) and isinstance(parsed.get("err_msg"), str):
        return _short_text(parsed["err_msg"])
    return None


def error_detail(prefix: str, e: BaseException) -> str:
    """
    A short, readable error detail for a failure that may have come from Galaxy.

    bioblend's ConnectionError stringifies with the whole response body, so a
    Galaxy behind a proxy that answers 502 with an HTML error page turned into
    a detail that was that page, and the results page printed it verbatim. The
    status is what the reader can act on; the body stays in the log. A 4xx
    keeps Galaxy's own short message, which usually says what was wrong.

    @param prefix: what failed, e.g. "Failed to get job status".
    @param e: the exception caught.
    @returns: the detail to send.
    """
    status, body = _upstream_error(e)
    if status is not None:
        if status >= 500:
            return (
                f"{prefix}: Galaxy answered HTTP {status}. It may be busy or "
                "restarting -- try again in a few minutes."
            )
        message = _galaxy_message(body)
        if message:
            return f"{prefix}: Galaxy answered HTTP {status}: {message}"
        return f"{prefix}: Galaxy answered HTTP {status}."
    text = _short_text(str(e))
    return f"{prefix}: {text}" if text else f"{prefix}."


async def get_galaxy_service(
    cache: CacheService = Depends(get_cache_service),
    sra_mirror: Optional[SRAMirrorService] = Depends(get_sra_mirror_service),
    credential: Optional[GalaxyCredential] = Depends(get_galaxy_credential),
) -> GalaxyService:
    """Dependency to get Galaxy service instance, on the primary Galaxy."""
    return GalaxyService(cache, sra_mirror=sra_mirror, credential=credential)


async def get_job_galaxy_service(
    job_id: str,
    galaxy_service: GalaxyService = Depends(get_galaxy_service),
) -> GalaxyService:
    """The Galaxy service for the Galaxy that holds the route's job.

    Only for routes that read an existing job: a write must stay on
    get_galaxy_service, which is always the primary Galaxy.
    """
    return galaxy_service.for_job(job_id)


def get_kmindex_filters(request: Request) -> Optional[KmindexFilters]:
    """
    The f.* filter parameters on a request, or None when none were sent.

    Read off the raw query string rather than declared one by one, because the
    field set is the filter model's to own and a repeated key (f.country=A&
    f.country=B) is the encoding.

    @param request: the incoming request.
    @returns: the filter, or None.
    @raises HTTPException: 422 on an unknown field or malformed value.
    """
    try:
        return parse_filter_params(request.query_params.multi_items())
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


def filters_unavailable(e: KmindexFiltersUnavailable) -> HTTPException:
    """
    The 409 a filtered read answers when there is no export to filter over.

    @param e: the service's exception, whose message is the reader-facing reason.
    @returns: the HTTPException to raise.
    """
    return HTTPException(
        status_code=409, detail={"code": "filters_unavailable", "reason": str(e)}
    )


@router.get("/health")
async def galaxy_health(galaxy_service: GalaxyService = Depends(get_galaxy_service)):
    """Check Galaxy service health and configuration."""
    return {
        "status": "healthy" if galaxy_service.is_available() else "unavailable",
        "galaxy_configured": galaxy_service.is_available(),
        "api_url": galaxy_service.target.api_url,
        "upload_tool_id": galaxy_service.settings.GALAXY_UPLOAD_TOOL_ID,
        "random_lines_tool_id": galaxy_service.settings.GALAXY_RANDOM_LINES_TOOL_ID,
    }


@router.get("/user", response_model=GalaxyAccountStatus)
async def get_galaxy_account(
    galaxy_service: GalaxyService = Depends(get_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """Report whether this caller's Galaxy identity is linked and usable."""
    cred = galaxy_service.credential
    if cred is None:
        return GalaxyAccountStatus(identity="none", linked=False)
    if cred.kind == "service":
        return GalaxyAccountStatus(identity="service", linked=False)
    try:
        me = await asyncio.to_thread(galaxy_service.gi.users.get_current_user)
    except Exception as e:
        # One arm: transport-level failures (Galaxy unreachable) are not
        # bioblend's ConnectionError, and a 401 for a rejected token is not the
        # same thing as a 401 for an account nobody has linked yet.
        if isinstance(e, BioblendConnectionError):
            if getattr(e, "status_code", None) == 401:
                logger.warning(
                    "Galaxy returned 401 for the user's bearer token: %s",
                    getattr(e, "body", ""),
                )
            if is_unlinked_account_error(e):
                return GalaxyAccountStatus(
                    galaxy_login_url=galaxy_service.galaxy_login_url(),
                    identity="user",
                    linked=False,
                )
        logger.error(f"Galaxy account check failed: {e}")
        raise HTTPException(
            status_code=502, detail="Galaxy account check failed"
        ) from e
    return GalaxyAccountStatus(
        galaxy_user_id=me.get("id"),
        galaxy_username=me.get("username"),
        identity="user",
        linked=True,
    )


@router.post("/submit-job", response_model=GalaxyJobResponse)
async def submit_galaxy_job(
    submission: GalaxyJobSubmission,
    galaxy_service: GalaxyService = Depends(get_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
    _submit_limit=Depends(check_submit_rate_limit),
):
    """
    Submit a job to Galaxy: upload tabular data and run random lines tool.

    Returns job ID for tracking the random lines tool execution.
    """
    try:
        if not galaxy_service.is_available():
            raise HTTPException(
                status_code=503,
                detail="Galaxy service is not available. Please check configuration.",
            )

        # Validate input data
        if not submission.tabular_data.strip():
            raise HTTPException(status_code=400, detail="Tabular data cannot be empty")

        if submission.num_random_lines <= 0:
            raise HTTPException(
                status_code=400, detail="Number of random lines must be greater than 0"
            )

        # Check if data has multiple lines
        lines = submission.tabular_data.strip().split("\n")
        if len(lines) < submission.num_random_lines:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Cannot select {submission.num_random_lines} lines "
                    f"from {len(lines)} lines of data"
                ),
            )

        logger.info(
            f"Submitting Galaxy job with {len(lines)} lines of data, "
            f"selecting {submission.num_random_lines} random lines"
        )

        # Submit job to Galaxy
        response = await galaxy_service.submit_job(submission)

        logger.info(f"Galaxy job submitted successfully: {response.job_id}")
        return response

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to submit Galaxy job: {str(e)}")
        raise HTTPException(
            status_code=500, detail=error_detail("Failed to submit job to Galaxy", e)
        ) from e


@router.get("/kmindex/indexes")
async def list_kmindex_indexes(
    galaxy_service: GalaxyService = Depends(get_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """List the Logan/kmindex indexes available on the Galaxy instance."""
    if not galaxy_service.is_available():
        raise HTTPException(status_code=503, detail="Galaxy service is not available")

    try:
        indexes = await galaxy_service.list_kmindex_indexes()
        # The search page reads this on load to decide whether to offer the
        # email field.
        return {
            "count": len(indexes),
            "indexes": indexes,
            "notify_available": notifications_enabled(get_settings()),
        }
    except Exception as e:
        # The detail is rendered on the search page, so it says what happened
        # and nothing more: pasting the upstream failure in put a proxy's HTML
        # error page in front of the reader, 429 and all.
        logger.error(f"Failed to list kmindex indexes: {str(e)}")
        raise HTTPException(
            status_code=500, detail="Failed to list kmindex indexes"
        ) from e


def get_queue_galaxy_service(
    cache: CacheService = Depends(get_cache_service),
) -> GalaxyService:
    """The service account, whoever is asking.

    The queue is the service account's jobs, so a signed-in reader still has
    to read them as the service account -- their own token would list theirs.
    """
    key = get_settings().GALAXY_API_KEY
    credential = GalaxyCredential(kind="service", secret=key) if key else None
    return GalaxyService(cache, credential=credential)


def _queue_unreadable(e: Exception) -> HTTPException:
    # An outage isn't our bug, so a warning rather than a Sentry event per poll.
    logger.warning(f"Galaxy isn't answering a queue read: {outage_cause(e)}")
    return GalaxyDownHTTPException(
        status_code=503,
        detail=kmindex_holds.QUEUE_DOWN_MESSAGE,
        headers={"Retry-After": str(kmindex_holds.RETRY_AFTER_SECONDS)},
    )


def status_unreadable(what: str, e: Exception) -> HTTPException:
    """The 503 for a status read Galaxy didn't answer, logged as a warning:
    every open search polls, so an outage isn't worth a Sentry event each."""
    logger.warning(
        f"Galaxy isn't answering a status read for {what}: {outage_cause(e)}"
    )
    return GalaxyDownHTTPException(
        status_code=503,
        detail=kmindex_holds.STATUS_DOWN_MESSAGE,
        headers={"Retry-After": str(kmindex_holds.RETRY_AFTER_SECONDS)},
    )


@router.get("/kmindex/queue", response_model=KmindexQueueStatus)
async def kmindex_queue(
    galaxy_service: GalaxyService = Depends(get_queue_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """How many Logan searches are waiting, and how long recent ones waited."""
    if not galaxy_service.is_available():
        raise HTTPException(status_code=503, detail="Galaxy service is not available")
    try:
        return await galaxy_service.get_kmindex_queue()
    except Exception as e:
        if isinstance(e, GalaxyNotAnswering):
            raise _queue_unreadable(e) from e
        logger.exception("Failed to read the kmindex queue")
        raise HTTPException(
            status_code=502, detail="Failed to read the search queue"
        ) from e


@router.get("/kmindex/queue/history", response_model=KmindexQueueHistory)
async def kmindex_queue_history(
    hours: int = Query(24, ge=1, le=72),
    galaxy_service: GalaxyService = Depends(get_queue_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """Every Logan search submitted in the last `hours`, and how long each waited."""
    if not galaxy_service.is_available():
        raise HTTPException(status_code=503, detail="Galaxy service is not available")
    try:
        return await galaxy_service.get_kmindex_queue_history(hours)
    except Exception as e:
        if isinstance(e, GalaxyNotAnswering):
            raise _queue_unreadable(e) from e
        logger.exception("Failed to read the kmindex queue history")
        raise HTTPException(
            status_code=502, detail="Failed to read the search queue history"
        ) from e


class QueuedSearchNotYours(Exception):
    """A queued search is being polled by someone other than its sender."""


async def _job_for_queued_request(
    galaxy_service: GalaxyService, tool_request_id: str
) -> Optional[str]:
    """
    The job behind a queued search, if the caller may follow it.

    @returns: the job id, or None while Galaxy still holds the request.
    @raises QueuedSearchNotYours: a signed-in visitor's search polled on any
        other credential, which couldn't follow the job it becomes.
    @raises GalaxySubmitNotStarted: Galaxy failed the request.
    @raises ToolRequestNotFound: Galaxy has no such request.
    @raises Exception: Galaxy couldn't be asked.
    """
    record = await kmindex_pending.request_record(galaxy_service.cache, tool_request_id)
    owner = record.get("user_sub") if record else None
    caller = galaxy_service.credential
    if owner and (caller is None or caller.kind != "user" or caller.user_sub != owner):
        # Typically a session that lapsed and fell back to the service key.
        # Galaxy would show the request, but the job it becomes is the
        # sender's, and only their session can follow it; signing in again
        # picks the wait back up. The gate lasts only as long as the record.
        raise QueuedSearchNotYours(tool_request_id)
    return await resolve_queued_request(galaxy_service, tool_request_id)


def _queued_response(
    tool_request_id: str, credential: Optional[GalaxyCredential]
) -> JSONResponse:
    body = KmindexSubmitQueued(
        identity=credential.kind if credential else None,
        message=(
            "Galaxy has the search but hasn't started a job for it yet. "
            f"Poll /kmindex/requests/{tool_request_id} for the job."
        ),
        tool_request_id=tool_request_id,
    )
    return JSONResponse(status_code=202, content=body.model_dump())


@dataclass(frozen=True)
class _SentSearch:
    """
    A submit's response, and every id the search is known by: its job, its
    held tool request, or both when a held search has just become a job, or
    the hold when Galaxy was down -- an email asked for on the request has to
    find this one.
    """

    response: Any
    job_id: Optional[str] = None
    tool_request_id: Optional[str] = None
    hold_id: Optional[uuid.UUID] = None


def _held_response(hold_id: uuid.UUID) -> JSONResponse:
    body = KmindexSubmitHeld(
        hold_id=str(hold_id),
        message=(f"{kmindex_holds.HELD_MESSAGE} Poll /kmindex/holds/{hold_id} for it."),
    )
    return JSONResponse(status_code=202, content=body.model_dump())


def _galaxy_down() -> HTTPException:
    return GalaxyDownHTTPException(
        status_code=503,
        detail=kmindex_holds.DOWN_MESSAGE,
        headers={"Retry-After": str(kmindex_holds.RETRY_AFTER_SECONDS)},
    )


async def _send_kmindex_search(
    request: Request,
    submission: KmindexSearch,
    galaxy_service: GalaxyService,
) -> _SentSearch:
    """
    Send a search to Galaxy, or attach it to the same search already waiting.

    When Galaxy isn't there to answer, an anonymous search is held to send
    later; anyone else is told to try again.
    """
    credential = galaxy_service.credential
    search = kmindex_pending.search_key(
        kmindex_pending.requester(credential, client_ip(request)),
        submission_fingerprint(submission),
    )
    held = await kmindex_pending.queued_for(galaxy_service.cache, search)
    if held:
        try:
            job_id = await _job_for_queued_request(galaxy_service, held)
        except (GalaxySubmitNotStarted, ToolRequestNotFound):
            # Galaxy dropped it, so nothing is running: start afresh. Let
            # the hold go here too, since a record Redis evicted can't say
            # which search it was, and the claim below would trip on it.
            await kmindex_pending.release(galaxy_service.cache, search, held)
            job_id = None
            held = None
        except Exception as e:
            # Can't tell, and asking Galaxy again could run it twice.
            logger.warning(f"Could not check queued tool request {held}: {e}")
            job_id = None
        if job_id:
            response = GalaxyJobResponse(
                job_id=job_id,
                identity=credential.kind if credential else None,
                message=f"kmindex job {job_id} from the search already queued",
            )
            return _SentSearch(response, job_id=job_id, tool_request_id=held)
        if held:
            return _SentSearch(_queued_response(held, credential), tool_request_id=held)

    if kmindex_holds.can_hold(credential):
        # Held through an outage and not sent yet: sending it to Galaxy now as
        # well would run it twice once the watcher gets to the hold.
        hold_id = await kmindex_holds.waiting_hold_for(search)
        if hold_id is not None:
            return _SentSearch(_held_response(hold_id), hold_id=hold_id)

    if not await kmindex_pending.claim_search(galaxy_service.cache, search):
        # The same search is being sent right now, from another tab or a
        # reload mid-submit, and may have just been handed back.
        held = await kmindex_pending.queued_for(galaxy_service.cache, search)
        if held:
            return _SentSearch(_queued_response(held, credential), tool_request_id=held)
        raise HTTPException(
            status_code=409,
            detail=(
                "The same search is being sent right now. "
                "Give it a moment, then send it again to follow it."
            ),
        )
    try:
        response = await galaxy_service.submit_kmindex_query(
            submission, wait=kmindex_pending.WEB_SUBMIT_WAIT
        )
    except ToolRequestPending as e:
        await kmindex_pending.remember(
            galaxy_service.cache,
            e.tool_request_id,
            submission,
            credential,
            search,
        )
        return _SentSearch(
            _queued_response(e.tool_request_id, credential),
            tool_request_id=e.tool_request_id,
        )
    except Exception as e:
        # Nothing queued to attach to, so the same search may go again.
        await kmindex_pending.forget(galaxy_service.cache, search)
        if not is_galaxy_outage(e):
            raise
        logger.warning(f"Galaxy isn't answering a submit: {type(e).__name__}")
        hold_id = None
        if kmindex_holds.can_hold(credential):
            hold_id = await kmindex_holds.hold_for_outage(
                search, submission, maybe_sent=not galaxy_never_got_it(e)
            )
        if hold_id is None:
            if not galaxy_never_got_it(e):
                # Galaxy may have queued it; a Retry-After would invite a
                # second copy, as on the partner and MCP paths.
                raise
            raise _galaxy_down() from e
        return _SentSearch(_held_response(hold_id), hold_id=hold_id)
    # The job is there; the same search sent after this is a new one.
    await kmindex_pending.forget(galaxy_service.cache, search)
    logger.info(f"kmindex query submitted successfully: {response.job_id}")
    await book_kmindex_job(galaxy_service, response.job_id, submission, credential)
    return _SentSearch(response, job_id=response.job_id)


async def _submit_search(
    request: Request,
    submission: KmindexSearch,
    address: Optional[str],
    galaxy_service: GalaxyService,
) -> Any:
    """
    Send a web search and answer for it.

    The address goes no further than this: everything below, including the
    pending records and the fingerprint, sees a plain search.
    """
    try:
        if not galaxy_service.is_available():
            raise HTTPException(
                status_code=503,
                detail="Galaxy service is not available. Please check configuration.",
            )

        if not submission.sequence.strip():
            raise HTTPException(
                status_code=400, detail="Query sequence cannot be empty"
            )

        credential = galaxy_service.credential
        notify = await kmindex_notify.ask_from_request(
            request, address, credential, galaxy_service.cache
        )
        sent = await _send_kmindex_search(request, submission, galaxy_service)
        if notify is not None:
            await notify.save(
                galaxy_job_id=sent.job_id,
                hold_id=sent.hold_id,
                tool_request_id=sent.tool_request_id,
            )
        return sent.response

    except HTTPException:
        raise
    except KmindexUnknownIndex as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except GalaxyAccountNotLinkedError as e:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "galaxy_account_not_linked",
                "galaxy_login_url": str(e),
            },
        ) from e
    except Exception as e:
        # Same reason as the index list above: bioblend puts the upstream body
        # in str(e), and this detail is rendered on the search page.
        logger.error(f"Failed to submit kmindex query: {str(e)}")
        raise HTTPException(
            status_code=500, detail="Failed to submit kmindex query"
        ) from e


_SUBMIT_RESPONSES: Dict[int | str, Dict[str, Any]] = {
    202: {"model": KmindexSubmitQueued | KmindexSubmitHeld},
    503: {"description": "Galaxy isn't answering; see Retry-After"},
}


@router.post(
    "/kmindex/submit", response_model=GalaxyJobResponse, responses=_SUBMIT_RESPONSES
)
async def submit_kmindex_query(
    request: Request,
    body: KmindexWebSubmission,
    galaxy_service: GalaxyService = Depends(get_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
    _submit_limit=Depends(check_submit_rate_limit),
):
    """
    Submit a Logan/kmindex sequence search. Poll the returned job_id for status.

    A 202 means Galaxy accepted the search but hasn't made its job yet: poll
    the returned tool_request_id instead. A 202 with status "held" means
    Galaxy wasn't answering and the search was kept to send later: poll the
    hold_id. Sending the same search again while
    it waits attaches to it rather than queueing it twice.

    notify_email asks for one email when the search finishes. Only for
    searches made without signing in, for now.
    """
    submission = KmindexQuerySubmission(**body.model_dump(exclude={"notify_email"}))
    return await _submit_search(request, submission, body.notify_email, galaxy_service)


@router.post(
    "/kmindex/submit-gene",
    response_model=GalaxyJobResponse,
    responses={
        **_SUBMIT_RESPONSES,
        404: {"description": "No such gene, or it has no coding DNA"},
        503: {
            "description": "Gene data is unavailable, or Galaxy isn't answering; "
            "see Retry-After, sent only for Galaxy"
        },
    },
)
async def submit_kmindex_gene(
    request: Request,
    body: KmindexGeneSubmission,
    galaxy_service: GalaxyService = Depends(get_galaxy_service),
    genes: GeneCatalogService = Depends(get_gene_catalog_service),
    _rate_limit=Depends(check_rate_limit),
    _submit_limit=Depends(check_submit_rate_limit),
):
    """
    Submit a Logan/kmindex search for a gene's longest coding sequence.

    The sequence is read from the gene snapshot and sent whole, so the limit on
    a sequence sent to /kmindex/submit doesn't apply. The answers are the same.
    """
    if not genes.is_available():
        raise HTTPException(status_code=503, detail="Gene data is unavailable")
    sequence = await asyncio.to_thread(genes.get_coding_dna, body.gene_uid)
    if sequence is None:
        raise HTTPException(
            status_code=404, detail=f"Gene {body.gene_uid} has no coding DNA"
        )
    submission = KmindexSearch(
        sequence=sequence, **body.model_dump(exclude={"gene_uid", "notify_email"})
    )
    return await _submit_search(request, submission, body.notify_email, galaxy_service)


@router.get("/kmindex/holds/{hold_id}", response_model=KmindexHoldStatus)
async def get_kmindex_hold(
    hold_id: str = PathParam(...),
    _rate_limit=Depends(check_rate_limit),
):
    """
    Where a search kept through a Galaxy outage has got to. Once it is
    "queued", follow its tool_request_id; once "submitted", its job_id.
    """
    status = await kmindex_holds.hold_status(hold_id)
    if status is None:
        raise HTTPException(status_code=404, detail="No such held search")
    return status


@router.get(
    "/kmindex/requests/{tool_request_id}", response_model=KmindexToolRequestStatus
)
async def get_kmindex_tool_request(
    tool_request_id: str = PathParam(..., pattern=JOB_ID_PATTERN),
    galaxy_service: GalaxyService = Depends(get_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """
    Whether Galaxy has made the job for a search the submit answered 202 to.

    Read on the Galaxy searches are submitted to, never routed by id length:
    a tool request id is as short as a legacy job id. Not an ownership check:
    any caller with the id learns the job id, which Galaxy's own job and
    dataset checks still guard.
    """
    if not galaxy_service.is_available():
        raise HTTPException(
            status_code=503,
            detail="Galaxy service is not available. Please check configuration.",
        )
    try:
        job_id = await _job_for_queued_request(galaxy_service, tool_request_id)
    except GalaxySubmitNotStarted as e:
        raise HTTPException(
            status_code=422,
            detail="Galaxy could not start this search. Submit it again.",
        ) from e
    except ToolRequestNotFound as e:
        raise HTTPException(
            status_code=404, detail="Galaxy has no such queued search"
        ) from e
    except QueuedSearchNotYours as e:
        # Not final: signing back in as the sender lets the page carry on.
        raise HTTPException(
            status_code=403,
            detail=(
                "Sign in as the account that sent this search to keep following it."
            ),
        ) from e
    except Exception as e:
        if _read_not_answered(e):
            raise status_unreadable(tool_request_id, e) from e
        logger.warning(f"Could not read tool request {tool_request_id}: {e}")
        raise HTTPException(
            status_code=502, detail="Could not reach Galaxy to check the search"
        ) from e
    return KmindexToolRequestStatus(
        job_id=job_id,
        status="submitted" if job_id else "queued",
        tool_request_id=tool_request_id,
    )


@router.get("/kmindex/jobs/{job_id}/results", response_model=KmindexResults)
async def get_kmindex_results(
    # The id is echoed back and pasted into the logan_blaster shell command.
    job_id: str = PathParam(..., pattern=JOB_ID_PATTERN),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    # B008 exempts a Query default under a plain or inline-literal annotation
    # but not under a type alias, which is the only thing separating these two
    # parameters from the two above.
    sort: KmindexSort = Query(  # noqa: B008
        default="score",
        description="Column to order the listed hits by. Metadata columns are "
        "answered by the SRA mirror and fall back to score when it cannot; the "
        "response's sort/order say what was applied.",
    ),
    order: Optional[KmindexOrder] = Query(  # noqa: B008
        default=None,
        description="asc or desc; defaults to desc for score and asc otherwise",
    ),
    filters: Optional[KmindexFilters] = Depends(get_kmindex_filters),
    galaxy_service: GalaxyService = Depends(get_job_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """
    Get merged, score-ranked hits from a completed kmindex query.

    kmindex writes one JSON per index shard; this unions them into a single
    ranked list so callers don't have to fetch and merge dozens of datasets.
    Sorting is over that listing -- the top of the score range -- not over the
    whole match set, which the export carries.

    With f.* filter parameters the page comes from the export parquet
    instead, over every row the filter keeps; without them this is the
    listing exactly as before.
    """
    try:
        if not galaxy_service.is_available():
            raise HTTPException(
                status_code=503, detail="Galaxy service is not available"
            )

        if filters is not None and not filters.is_empty():
            return await galaxy_service.get_filtered_kmindex_results(
                job_id, filters, limit, offset, sort=sort, order=order
            )
        return await galaxy_service.get_kmindex_results(
            job_id, limit, offset, sort=sort, order=order
        )

    except HTTPException:
        raise
    except KmindexFiltersUnavailable as e:
        raise filters_unavailable(e) from e
    except GalaxyJobAggregating as e:
        # Same answer as a job that has not finished: come back for it. The
        # job is done, but another request is still merging its shards, and
        # queueing this one behind that lock only holds a connection open
        # until the proxy cuts it.
        raise HTTPException(status_code=202, detail=str(e)) from e
    except GalaxyJobNotComplete as e:
        raise HTTPException(status_code=202, detail=str(e)) from e
    except GalaxyJobFailed as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except GalaxyJobNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        logger.error(f"Failed to get kmindex results for {job_id}: {str(e)}")
        raise HTTPException(
            status_code=500, detail=error_detail("Failed to get kmindex results", e)
        ) from e


@router.get("/kmindex/jobs/{job_id}/summary", response_model=KmindexSummary)
async def get_kmindex_summary(
    job_id: str,
    filters: Optional[KmindexFilters] = Depends(get_kmindex_filters),
    galaxy_service: GalaxyService = Depends(get_job_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """
    The cohort and geography of a filtered match set.

    Same shapes the results response carries for the whole set, so the card
    and the map render them unchanged. Headline counts apply every filter;
    each breakdown leaves its own field out, so a picked value's siblings stay
    visible. Served from the export parquet, and 409 when there is none --
    never by counting the capped listing instead.

    @param job_id: the completed kmindex job.
    @returns: the filtered cohort, geography and counts.
    """
    try:
        if not galaxy_service.is_available():
            raise HTTPException(
                status_code=503, detail="Galaxy service is not available"
            )
        return await galaxy_service.get_filtered_kmindex_summary(
            job_id, filters or KmindexFilters()
        )
    except HTTPException:
        raise
    except KmindexFiltersUnavailable as e:
        raise filters_unavailable(e) from e
    except GalaxyJobAggregating as e:
        raise HTTPException(status_code=202, detail=str(e)) from e
    except GalaxyJobNotComplete as e:
        raise HTTPException(status_code=202, detail=str(e)) from e
    except GalaxyJobFailed as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except GalaxyJobNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        logger.error(f"Failed to summarize kmindex results for {job_id}: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=error_detail("Failed to summarize kmindex results", e),
        ) from e


@router.get("/kmindex/jobs/{job_id}/export")
async def export_kmindex_results(
    job_id: str,
    format: str = Query(default="parquet", pattern="^(parquet|tsv)$"),
    filters: Optional[KmindexFilters] = Depends(get_kmindex_filters),
    galaxy_service: GalaxyService = Depends(get_job_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
) -> Response:
    """
    Download every hit a kmindex query matched, joined to its SRA metadata.

    This is the whole match set, not the 50,000 the results endpoint pages and
    not the 25 rows it annotates -- on a real job, 1,133,516 rows against a
    displayed 50,000. It is written during aggregation, the only moment the
    full list exists, so a job nobody has opened yet is merged here first: 202
    with Retry-After while it runs or merges, then the file. Galaxy is only
    asked when there is no current file under the job or its job-cache original.

    parquet is the file as materialized, served byte for byte (16 MB on the
    measured job). tsv is converted on the way out for anything that wants a
    plain text table, and streams rather than being assembled in memory -- the
    same rows are 168 MB as text.

    With f.* filter parameters only the rows the filter keeps are sent, as
    TSV. A filtered parquet needs a temporary file and a path that reliably
    removes it, so for now it is refused rather than served unfiltered.

    @param job_id: the kmindex job; one that hasn't finished or been merged
        yet is merged on demand once it has.
    @param format: parquet or tsv.
    @returns: the export as an attachment, named for the job and its row count.
    """
    if filters is not None and not filters.is_empty():
        if format != "tsv":
            raise HTTPException(
                status_code=422,
                detail="A filtered download is TSV only for now",
            )
        return await serve_kmindex_export(
            job_id, format, galaxy_service, filters=filters
        )
    return await serve_kmindex_export(job_id, format, galaxy_service)


@router.get("/kmindex/jobs/{job_id}/query.fasta")
async def kmindex_query_fasta(
    job_id: str = PathParam(..., pattern=JOB_ID_PATTERN),
    galaxy_service: GalaxyService = Depends(get_job_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
) -> Response:
    """
    The FASTA a kmindex search ran, exactly as it went to Galaxy.

    Read from the job rather than from the export, so it is there before the
    results are merged and after the export is swept, and asking never starts
    a merge. A job-cache copy answers with its original's query, which is the
    same query.

    @param job_id: the kmindex job.
    @returns: the FASTA as an attachment named for the job.
    """
    return await serve_kmindex_query(job_id, galaxy_service)


def query_download_name(job_id: str) -> str:
    """Filename for a downloaded query, beside the export's."""
    return f"logan-{job_id}-query.fasta"


async def serve_kmindex_query(job_id: str, galaxy_service: GalaxyService) -> Response:
    """
    A search's query as a FASTA attachment, or a 404 when Galaxy has none.

    Shared with the partner API. job_id must already match JOB_ID_PATTERN,
    since it goes into a header.

    @param job_id: the kmindex job.
    @param galaxy_service: on the Galaxy that job lives on.
    @returns: the response.
    """
    if not galaxy_service.is_available():
        raise HTTPException(status_code=503, detail="Galaxy service is not available")
    try:
        query = await galaxy_service.get_kmindex_query(job_id)
    except (GalaxyJobNotFound, KmindexQueryUnavailable) as e:
        raise HTTPException(
            status_code=404, detail=f"No query to download for job {job_id}"
        ) from e
    except Exception as e:
        logger.error(f"Failed to read the query for kmindex job {job_id}: {e}")
        raise HTTPException(
            status_code=502, detail=error_detail("Failed to read the query", e)
        ) from e
    return Response(
        query["query_fasta"],
        media_type="text/x-fasta",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{query_download_name(job_id)}"'
            )
        },
    )


# How soon a downloader should ask again while a job runs or merges. A merge of
# an all-index search takes tens of seconds; asking faster only spends the limit.
EXPORT_RETRY_AFTER_SECONDS = 30


async def _merged_export(
    job_id: str, galaxy_service: GalaxyService, lane: AggregationLane
) -> Path:
    """
    The export after merging the job's shards, or the HTTP answer for why not.

    @param job_id: the kmindex job.
    @param galaxy_service: on the Galaxy that holds it.
    @param lane: whose merge slots the merge takes.
    @returns: the path of a current export.
    @raises HTTPException: 202 while running or merging, 404 for no such job,
        a search that matched nothing (code no_hits) or no file even after
        merging, 409 when it can never have one, 422 for a
        failed job, 502 when Galaxy couldn't be asked.
    """
    try:
        return await galaxy_service.ensure_kmindex_export(job_id, lane=lane)
    except (GalaxyJobNotComplete, GalaxyJobAggregating) as e:
        raise HTTPException(
            status_code=202,
            detail=str(e),
            headers={"Retry-After": str(EXPORT_RETRY_AFTER_SECONDS)},
        ) from e
    except GalaxyJobFailed as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except GalaxyJobNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except KmindexExportTooLarge as e:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "export_too_large",
                "reason": (
                    "This search matched too many runs for a download of every "
                    "hit to be prepared."
                ),
            },
        ) from e
    except KmindexExportEmpty as e:
        raise HTTPException(
            status_code=404, detail={"code": "no_hits", "reason": str(e)}
        ) from e
    except KmindexFiltersUnavailable as e:
        raise HTTPException(
            status_code=404, detail=f"No downloadable export for job {job_id}"
        ) from e
    except Exception as e:
        logger.warning(f"Could not prepare the kmindex export for {job_id}: {e}")
        raise HTTPException(
            status_code=502, detail="Could not reach Galaxy to prepare this export"
        ) from e


async def serve_kmindex_export(
    job_id: str,
    format: str,
    galaxy_service: GalaxyService,
    filters: Optional[KmindexFilters] = None,
    lane: AggregationLane = "native",
) -> Response:
    """
    The export as an attachment, merging the job first when there is no
    current file (see _merged_export for the answers while it can't be served).

    Shared with the partner API, which serves the same files and never passes
    a filter.

    @param job_id: the kmindex job; one that hasn't finished or been merged
        yet is merged on demand once it has.
    @param format: parquet or tsv.
    @param galaxy_service: when there is no usable file under job_id itself,
        to find a job-cache copy's original, which the file was written under,
        and to merge the job if neither has one.
    @param filters: a non-empty filter to narrow a TSV download, or None.
    @param lane: whose merge slots a merge takes when there is no current file.
    @returns: the file response, named for job_id either way.
    """
    export_dir = get_settings().KMINDEX_EXPORT_DIR
    path = export_file_path(export_dir, job_id)
    if path is None:
        # No export directory, or an id that can't name a file: there is
        # nothing to find under an original either.
        raise HTTPException(
            status_code=404,
            detail=f"No downloadable export for job {job_id}",
        )
    # A merged original has a usable file of its own, so downloading it never
    # waits on Galaxy, which can take 30s to fail when it's down; a copy, or a
    # job nobody has merged yet, looks for its original. A stale file counts as
    # missing: a copy can still hold one written before copies shared their
    # original's, and nothing rewrites it now.
    # source_job_id reads a remembered link from Redis before asking Galaxy,
    # so a known copy resolves even with Galaxy off.
    if not await asyncio.to_thread(usable_export_file, path):
        source_job_id = await galaxy_service.source_job_id(job_id)
        source_path = export_file_path(export_dir, source_job_id)
        if source_job_id != job_id and source_path is not None:
            path = source_path
    # Nothing current on disk: never merged, swept, or written before the score
    # correction (which would serve cleanly and wrong). Merge it now rather than
    # sending the caller off to open the results page first.
    if not await asyncio.to_thread(usable_export_file, path):
        # Without Galaxy there is nothing to merge from: the 503 the results
        # routes answer, not a 502 a downloader's loop would retry forever.
        if not galaxy_service.is_available():
            raise HTTPException(
                status_code=503, detail="Galaxy service is not available"
            )
        path = await _merged_export(job_id, galaxy_service, lane)

    try:
        # Read from the parquet footer, so the count in the filename describes
        # the bytes being sent rather than a cache entry that outlived them.
        if filters is not None:
            rows = await asyncio.to_thread(subset_row_count, path, filters)
        else:
            rows = await asyncio.to_thread(export_row_count, path)
    except HTTPException:
        raise
    except Exception as e:
        # Only reachable if the file is corrupt, which the write's rename-into-
        # place is meant to prevent. Nothing the caller can do differently, so
        # it reads as absent to them and as an error in the log.
        logger.error(f"kmindex export for {job_id} is unreadable: {str(e)}")
        raise HTTPException(
            status_code=404,
            detail=f"No downloadable export for job {job_id}",
        ) from e

    if format == "tsv":
        filename = export_download_name(job_id, rows, "tsv")
        if filters is not None:
            filename = filename.replace("-runs.tsv", "-filtered-runs.tsv")
        return StreamingResponse(
            iter_subset_tsv(path, filters)
            if filters is not None
            else iter_export_tsv(path),
            media_type="text/tab-separated-values",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return FileResponse(
        path,
        media_type="application/vnd.apache.parquet",
        filename=export_download_name(job_id, rows, "parquet"),
    )


@router.get("/jobs/{job_id}/status", response_model=GalaxyJobStatus)
async def get_job_status(
    job_id: str,
    galaxy_service: GalaxyService = Depends(get_job_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """Get the current status of a Galaxy job."""
    try:
        if not galaxy_service.is_available():
            raise HTTPException(
                status_code=503, detail="Galaxy service is not available"
            )

        logger.debug(f"Getting status for job: {job_id}")
        return await galaxy_service.get_job_status(job_id)

    except HTTPException:
        raise
    except GalaxyJobNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        if _read_not_answered(e):
            raise status_unreadable(job_id, e) from e
        logger.error(f"Failed to get job status for {job_id}: {str(e)}")
        raise HTTPException(
            status_code=500, detail=error_detail("Failed to get job status", e)
        ) from e


@router.get("/jobs/{job_id}/results", response_model=GalaxyJobResult)
async def get_job_results(
    job_id: str,
    galaxy_service: GalaxyService = Depends(get_job_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """Get the complete results from a finished Galaxy job."""
    try:
        if not galaxy_service.is_available():
            raise HTTPException(
                status_code=503, detail="Galaxy service is not available"
            )

        logger.debug(f"Getting results for job: {job_id}")
        results = await galaxy_service.get_job_results(job_id)

        return results

    except HTTPException:
        raise
    except GalaxyJobNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except GalaxyJobNotComplete as e:
        raise HTTPException(status_code=202, detail=str(e)) from e
    except GalaxyJobFailed as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except Exception as e:
        logger.error(f"Failed to get job results for {job_id}: {str(e)}")
        raise HTTPException(
            status_code=500, detail=error_detail("Failed to get job results", e)
        ) from e


@router.get("/jobs/{job_id}", response_model=Dict[str, Any])
async def get_job_details(
    job_id: str,
    include_results: bool = False,
    galaxy_service: GalaxyService = Depends(get_job_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """
    Get comprehensive job information including status and optionally results.

    This is a convenience endpoint that combines status and results.
    """
    try:
        if not galaxy_service.is_available():
            raise HTTPException(
                status_code=503, detail="Galaxy service is not available"
            )

        # Always get status
        status = await galaxy_service.get_job_status(job_id)

        response = {"job_id": job_id, "status": status.model_dump()}

        # Include results if requested and job is complete
        if include_results and status.is_complete and status.is_successful:
            try:
                results = await galaxy_service.get_job_results(job_id)
                response["results"] = results.model_dump()
            except Exception as e:
                logger.warning(f"Failed to get results for completed job {job_id}: {e}")
                response["results_error"] = error_detail("Failed to get results", e)

        return response

    except HTTPException:
        raise
    except GalaxyJobNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        if _read_not_answered(e):
            raise status_unreadable(job_id, e) from e
        logger.error(f"Failed to get job details for {job_id}: {str(e)}")
        raise HTTPException(
            status_code=500, detail=error_detail("Failed to get job details", e)
        ) from e


@router.delete("/jobs/{job_id}")
async def cancel_job(
    job_id: str, galaxy_service: GalaxyService = Depends(get_galaxy_service)
):
    """Cancel a running Galaxy job (future implementation)."""
    # Note: This would require implementing job cancellation in GalaxyService
    # For now, just return a placeholder response
    raise HTTPException(status_code=501, detail="Job cancellation not yet implemented")


# Example endpoint for testing Galaxy connectivity
@router.post("/test-connection")
async def test_galaxy_connection(
    galaxy_service: GalaxyService = Depends(get_galaxy_service),
    _rate_limit=Depends(check_rate_limit),
):
    """Test connection to Galaxy API (admin/debug endpoint)."""
    try:
        if not galaxy_service.is_available():
            return {
                "status": "error",
                "message": "Galaxy service not configured",
                "configured": False,
            }

        # Try a simple API call to test connectivity
        # This could be improved to actually test API access
        return {
            "status": "success",
            "message": "Galaxy service is configured and available",
            "configured": True,
            "api_url": galaxy_service.target.api_url,
        }

    except Exception as e:
        logger.error(f"Galaxy connection test failed: {e}")
        return {
            "status": "error",
            "message": f"Connection test failed: {str(e)}",
            "configured": True,
        }
