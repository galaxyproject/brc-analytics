"""The submit side of emailing a Logan searcher when their search finishes.

The address is taken off the request before anything else sees it, checked,
capped, and written to kmindex_notifications on its own. It never reaches the
pending-search records in Redis, the search fingerprint, kmindex_submissions or
the logs.
"""

import hashlib
import hmac
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.core.cache import CacheService
from app.core.config import Settings, get_settings
from app.core.galaxy_credential import GalaxyCredential
from app.core.rate_limit import client_ip
from app.db.crud import create_notification
from app.db.session import db_session
from app.services.notification_mailer import notifications_enabled

logger = logging.getLogger(__name__)

DAY_SECONDS = 24 * 3600

# Deliberately loose: one @, something on each side, a dot in the domain and no
# whitespace. Resend is the real judge, and an address it refuses is marked
# undeliverable rather than retried.
_ADDRESS = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalise_address(raw: str) -> str:
    """
    The address as it is stored and capped.

    Lowercased whole, so the per-address cap can't be dodged by case. The local
    part is case-sensitive in theory and never in practice.

    @raises ValueError: it doesn't look like an address.
    """
    address = raw.strip().lower()
    if not _ADDRESS.match(address):
        raise ValueError("not an email address")
    return address


def result_url_for(origin: Optional[str], settings: Settings) -> str:
    """
    The results-URL prefix for the site a search came from.

    Matched on scheme and host only, against the configured list, so the link
    in an email never names a host taken from the request.
    """
    urls = settings.NOTIFY_RESULT_URLS
    if origin:
        asked = urlsplit(origin)
        for url in urls:
            known = urlsplit(url)
            if (asked.scheme, asked.netloc) == (known.scheme, known.netloc):
                return url
    return urls[0]


async def _within_cap(cache: CacheService, key: str, cap: int) -> bool:
    """Count one more against key's daily window; whether it's still in cap."""
    # One transaction: a key that got its count and then lost the connection
    # before its expiry would never reset, and these caps fail closed.
    async with cache.redis.pipeline(transaction=True) as pipe:
        _, count = await pipe.set(key, 0, ex=DAY_SECONDS, nx=True).incr(key).execute()
    return count <= cap


async def check_caps(request: Request, address: str, cache: CacheService) -> None:
    """
    Count this request against the per-address, per-IP and overall daily caps.

    Unlike the general rate limits, these fail closed: they are what stops the
    form being used to mail strangers, so when Redis can't count, the email is
    refused and the search can still go without one.

    @raises HTTPException: 429 when any cap is spent, 503 when they can't
        be counted; both say to send the search without an email.
    """
    settings = get_settings()
    # Keyed, so the address can't be recovered from Redis by hashing a list of
    # likely ones.
    digest = hmac.new(
        settings.SESSION_COOKIE_SECRET.encode(), address.encode(), hashlib.sha256
    ).hexdigest()
    limits = (
        (f"notify-addr:{digest}", settings.NOTIFY_ADDRESS_DAILY_CAP),
        (f"notify-ip:{client_ip(request)}", settings.NOTIFY_IP_DAILY_CAP),
        ("notify-all", settings.NOTIFY_DAILY_CAP),
    )
    for key, cap in limits:
        try:
            within = await _within_cap(cache, key, cap)
        except Exception as e:
            logger.warning("Could not count notification caps (%s)", type(e).__name__)
            raise HTTPException(
                status_code=503,
                detail=(
                    "Email notifications aren't available right now. Send the "
                    "search without an email, or try again later."
                ),
            ) from e
        if not within:
            raise HTTPException(
                status_code=429,
                detail=(
                    "Too many email notifications asked for today. Send the "
                    "search without an email, or try again tomorrow."
                ),
            )


async def save_notification(
    *,
    address: str,
    result_url: str,
    galaxy_job_id: Optional[str] = None,
    tool_request_id: Optional[str] = None,
    hold_id: Optional[uuid.UUID] = None,
) -> None:
    """
    Record the ask. Never raises: the search is already in Galaxy (or held for
    it), and a missing email is better than a failed submit.
    """
    target = galaxy_job_id or tool_request_id or hold_id
    # Lazy DB access on purpose: a Depends(get_db_session) would 500 the
    # submit wherever DATABASE_URL is unset.
    try:
        async with db_session() as db:
            await create_notification(
                db,
                email=address,
                galaxy_job_id=galaxy_job_id,
                hold_id=hold_id,
                result_url=result_url,
                tool_request_id=tool_request_id,
            )
            await db.commit()
    except Exception as e:
        logger.error(
            "Could not save the notification for %s (%s)", target, type(e).__name__
        )


@dataclass(frozen=True)
class NotificationAsk:
    """A checked ask for an email, waiting for the search to have an id."""

    address: str
    result_url: str

    async def save(
        self,
        *,
        galaxy_job_id: Optional[str] = None,
        tool_request_id: Optional[str] = None,
        hold_id: Optional[uuid.UUID] = None,
    ) -> None:
        """Save it against every id the search is known by so far."""
        await save_notification(
            address=self.address,
            galaxy_job_id=galaxy_job_id,
            hold_id=hold_id,
            result_url=self.result_url,
            tool_request_id=tool_request_id,
        )


async def ask_from_request(
    request: Request,
    address: Optional[str],
    credential: Optional[GalaxyCredential],
    cache: CacheService,
) -> Optional[NotificationAsk]:
    """
    Check a submit's request for an email, before anything is sent to Galaxy.

    @returns: the ask to save once the search has a job or tool request, or
        None when no email was asked for.
    @raises HTTPException: 422 for an address that isn't one, a signed-in
        submit or a server without notifications; 429 over the daily caps.
    """
    if address is None or not address.strip():
        return None
    settings = get_settings()
    if credential is not None and credential.kind == "user":
        raise HTTPException(
            status_code=422,
            detail=(
                "Email notifications are only for searches made without "
                "signing in, for now."
            ),
        )
    if not notifications_enabled(settings):
        raise HTTPException(
            status_code=422,
            detail="Email notifications aren't available on this server.",
        )
    try:
        address = normalise_address(address)
    except ValueError as e:
        raise HTTPException(
            status_code=422, detail="That doesn't look like an email address."
        ) from e
    await check_caps(request, address, cache)
    return NotificationAsk(
        address=address,
        result_url=result_url_for(request.headers.get("origin"), settings),
    )
