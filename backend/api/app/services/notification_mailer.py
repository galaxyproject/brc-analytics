"""The email a Logan search sends when someone asked to hear how it ended.

One fixed message per outcome: nothing the submitter typed ever goes into it
except the address it goes to, so the form can't be used to mail strangers
anything but a link to a search result. Addresses never reach the logs.
"""

import html
import logging
from typing import Literal, Optional

import httpx

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

RESEND_URL = "https://api.resend.com/emails"

NotifyKind = Literal["ready", "failed", "stopped"]
MailOutcome = Literal["sent", "undeliverable", "retry"]

# Tests swap in a MockTransport; None is httpx's real one.
_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None

_SUBJECTS: dict[str, str] = {
    "failed": "Your Logan search failed",
    "ready": "Your Logan search is ready",
    "stopped": "We stopped watching your Logan search",
}

_OPENINGS: dict[str, str] = {
    "failed": "Your Logan search didn't finish: Galaxy couldn't run it.",
    "ready": "Your Logan search has finished, and its results are ready.",
    # No duration: how long the watcher waits is NOTIFY_WATCH_DAYS.
    "stopped": (
        "Your Logan search still hadn't finished, so we've stopped watching it."
    ),
}

_WHY = "You asked to be emailed when this search finished."
# The form takes any address, so this may reach someone who didn't.
_IGNORE = "If you didn't ask for this, you can ignore it."


def notifications_enabled(settings: Settings) -> bool:
    """Whether a search can ask for an email here."""
    # Without result links there is nothing to point the email at, and no
    # default that would be right for every deploy.
    return bool(
        settings.DATABASE_URL
        and settings.RESEND_API_KEY
        and settings.NOTIFY_FROM
        and settings.NOTIFY_RESULT_URLS
    )


def compose(kind: NotifyKind, link: str) -> tuple[str, str, str]:
    """
    The subject, plain text and HTML of one notification.

    @param kind: how the search ended.
    @param link: where to read about it; the only variable text in the email.
    @returns: (subject, text, html).
    """
    opening = _OPENINGS[kind]
    text = f"{opening}\n\n{link}\n\n{_WHY} {_IGNORE}\n"
    safe = html.escape(link, quote=True)
    body = (
        f"<p>{html.escape(opening)}</p>"
        f'<p><a href="{safe}">{safe}</a></p>'
        f"<p>{html.escape(_WHY)} {html.escape(_IGNORE)}</p>"
    )
    return _SUBJECTS[kind], text, body


async def send(
    kind: NotifyKind, to: str, link: str, idempotency_key: str
) -> MailOutcome:
    """
    Send one notification through Resend.

    @param kind: how the search ended.
    @param to: the address; never logged.
    @param link: the results link.
    @param idempotency_key: the notification's id, so a retry after an answer
        that got lost can't send it twice.
    @returns: "sent"; "undeliverable" when Resend refuses the message itself,
        which asking again won't change; "retry" for anything that might.
    """
    settings = get_settings()
    subject, text, body = compose(kind, link)
    try:
        async with httpx.AsyncClient(timeout=10.0, transport=_TRANSPORT) as client:
            response = await client.post(
                RESEND_URL,
                headers={
                    "Authorization": f"Bearer {settings.RESEND_API_KEY}",
                    "Idempotency-Key": idempotency_key,
                },
                json={
                    "from": settings.NOTIFY_FROM,
                    "html": body,
                    "subject": subject,
                    "text": text,
                    "to": [to],
                },
            )
    except httpx.HTTPError as e:
        # The exception's text can carry the request, address and all.
        logger.warning(
            "Notification %s: Resend unreachable (%s)",
            idempotency_key,
            type(e).__name__,
        )
        return "retry"
    if response.is_success:
        return "sent"
    if response.status_code in (401, 403):
        # Our key or sending domain is wrong, not this address: keep the row
        # for when the deploy is fixed, and say so where it will be seen.
        logger.error(
            "Notification %s: Resend refused our credentials (%s); check "
            "RESEND_API_KEY and NOTIFY_FROM",
            idempotency_key,
            response.status_code,
        )
        return "retry"
    # 409 is Resend still working on the same idempotency key; 429 and 5xx are
    # Resend's own state. Any other 4xx is about this message.
    if response.status_code in (409, 429) or response.status_code >= 500:
        logger.warning(
            "Notification %s: Resend answered %s, will retry",
            idempotency_key,
            response.status_code,
        )
        return "retry"
    logger.warning(
        "Notification %s: Resend refused it (%s)",
        idempotency_key,
        response.status_code,
    )
    return "undeliverable"
