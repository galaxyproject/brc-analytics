"""
Web searches Galaxy has accepted but not yet turned into a job.

A tool request can sit in Galaxy's queue for hours. The submit hands its id
back to the page instead of failing, and keeps two records here: the request,
with what's needed to book the job once it appears, and the search, so the
same search sent again attaches to the queued request instead of queueing a
second copy. Both live in Redis and only ever degrade: a cache that can't be
read or written costs the dedupe and the bookkeeping, never the answer.
CacheService already turns a Redis error into a miss for get, set and delete;
only set_if_absent raises, so only the claims below catch.
"""

import hashlib
import logging
from typing import Any, Optional

from app.core.cache import CacheService
from app.core.galaxy_credential import GalaxyCredential
from app.models.galaxy import KmindexQuerySubmission

logger = logging.getLogger(__name__)

# How long the web submit waits for the job before handing the request back.
# The page's own request gives up at 120 s, and anything past this is better
# spent polling, where the page can say what it's waiting on.
WEB_SUBMIT_WAIT = 25.0

# usegalaxy.org has held requests for five and a half hours. A record that
# lapses first turns the next resubmit back into a duplicate search.
PENDING_TTL = 24 * 3600

# How long a search stays reserved while it's being sent. Covers the submit
# and its wait with room to spare, and no more: a reservation a crashed worker
# leaves behind only blocks the same search for this long.
CLAIM_TTL = 120

_PREFIX = "kmindex:pending"


def requester(credential: Optional[GalaxyCredential], client_ip: str) -> str:
    """
    Who a search is held for: the signed-in user, or the address of an
    anonymous visitor -- the same split the submit rate limits use.
    """
    if credential is not None and credential.kind == "user" and credential.user_sub:
        return f"user:{credential.user_sub}"
    return f"ip:{client_ip}"


def search_key(who: str, fingerprint: str) -> str:
    """The key holding the queued request for one person's search."""
    digest = hashlib.sha256(who.encode("utf-8")).hexdigest()[:32]
    return f"{_PREFIX}:search:{digest}:{fingerprint}"


def request_key(tool_request_id: str) -> str:
    """The key holding what's needed to book a tool request's job."""
    return f"{_PREFIX}:request:{tool_request_id}"


def recorded_key(tool_request_id: str) -> str:
    """Claimed by whichever caller books the job first."""
    return f"{_PREFIX}:recorded:{tool_request_id}"


# How many held-request records one look will walk. Booked ones are skipped,
# so this is well past any batch the watcher takes.
HELD_SCAN_LIMIT = 5000


async def held_request_ids(cache: CacheService, limit: int) -> list[str]:
    """
    Tool requests still held and not yet booked, up to limit of them.

    A record stays after its job is booked (the poll route's owner check reads
    it), so the booked ones are skipped here rather than asked about again.
    """
    prefix = request_key("")
    ids: list[str] = []
    for key in await cache.keys_matching(f"{prefix}*", HELD_SCAN_LIMIT):
        tool_request_id = key.removeprefix(prefix)
        if await cache.exists(recorded_key(tool_request_id)):
            continue
        ids.append(tool_request_id)
        if len(ids) >= limit:
            break
    return ids


async def remember(
    cache: CacheService,
    tool_request_id: str,
    submission: KmindexQuerySubmission,
    credential: Optional[GalaxyCredential],
    search: str,
) -> None:
    """
    Keep a queued request and the search it came from. Never raises.

    The credential's kind and user, never its secret: the poll runs on
    whoever is polling, and these only say whose job it becomes.
    """
    record = {
        "identity": credential.kind if credential is not None else "service",
        "search": search,
        "submission": submission.model_dump(),
        "user_sub": credential.user_sub if credential is not None else None,
    }
    await cache.set(request_key(tool_request_id), record, PENDING_TTL)
    await cache.set(search, {"tool_request_id": tool_request_id}, PENDING_TTL)


async def claim_search(cache: CacheService, search: str) -> bool:
    """
    Reserve a search before it's sent, so the same search sent meanwhile finds
    the reservation instead of nothing. Never raises.

    A cache that can't answer says yes: the dedupe is lost, not the search.
    remember() replaces the reservation with the queued request; anything else
    that ends the submit should forget() it.
    """
    try:
        return await cache.set_if_absent(search, {"sending": True}, CLAIM_TTL)
    except Exception:
        logger.exception("Could not reserve a search")
        return True


async def queued_for(cache: CacheService, search: str) -> Optional[str]:
    """The tool request already queued for this search, if any. Never raises."""
    held = await cache.get(search)
    if isinstance(held, dict):
        return held.get("tool_request_id")
    return None


async def request_record(
    cache: CacheService, tool_request_id: str
) -> Optional[dict[str, Any]]:
    """What was kept for a queued request, if anything. Never raises."""
    record = await cache.get(request_key(tool_request_id))
    return record if isinstance(record, dict) else None


async def claim_booking(cache: CacheService, tool_request_id: str) -> bool:
    """
    Whether this caller is the one to book the job. Never raises.

    A cache that can't answer says no: booking twice would count the search
    twice, and missing one costs a row in the stats.
    """
    try:
        return await cache.set_if_absent(
            recorded_key(tool_request_id), True, PENDING_TTL
        )
    except Exception:
        logger.exception("Could not claim booking for tool request %s", tool_request_id)
        return False


async def release(cache: CacheService, search: str, tool_request_id: str) -> None:
    """
    Let a search go, if it's still held for this request. Never raises.

    A request's record outlives its search's hold, and by the time a stale
    tab polls the old request the same search may be held for a newer one.
    """
    if await queued_for(cache, search) == tool_request_id:
        await forget(cache, search)


async def forget(cache: CacheService, *keys: str) -> None:
    """Drop records once they've done their job. Never raises."""
    for key in keys:
        await cache.delete(key)
