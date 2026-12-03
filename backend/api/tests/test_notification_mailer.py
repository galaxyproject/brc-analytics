"""The one email a Logan search sends when someone asked to hear about it."""

import json
import logging

import httpx
import pytest

from app.core.config import get_settings
from app.services import notification_mailer
from app.services.notification_mailer import compose, notifications_enabled, send

ADDRESS = "ana@example.org"
LINK = "https://brc-analytics.org/logan-search?job=job1"


@pytest.fixture()
def resend(monkeypatch):
    """Route the mailer's requests to a handler the test sets."""
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_FROM", "Logan Search <noreply@galaxyproject.org>")
    get_settings.cache_clear()
    calls = []
    answer = {"response": httpx.Response(200, json={"id": "email1"})}

    def handler(request):
        calls.append(request)
        if isinstance(answer["response"], Exception):
            raise answer["response"]
        return answer["response"]

    monkeypatch.setattr(notification_mailer, "_TRANSPORT", httpx.MockTransport(handler))
    yield calls, answer
    get_settings.cache_clear()


@pytest.mark.parametrize(
    "db, key, sender, urls, expected",
    [
        ("sqlite://", "re_k", "a@b.org", "https://x.org/r?job=", True),
        ("", "re_k", "a@b.org", "https://x.org/r?job=", False),
        ("sqlite://", "", "a@b.org", "https://x.org/r?job=", False),
        ("sqlite://", "re_k", "", "https://x.org/r?job=", False),
        # No links configured: an email would have nowhere to point.
        ("sqlite://", "re_k", "a@b.org", "", False),
        ("sqlite://", "re_k", "a@b.org", None, False),
    ],
)
def test_enabled_needs_db_key_sender_and_links(
    monkeypatch, db, key, sender, urls, expected
):
    monkeypatch.setenv("DATABASE_URL", db)
    monkeypatch.setenv("RESEND_API_KEY", key)
    monkeypatch.setenv("NOTIFY_FROM", sender)
    if urls is None:
        monkeypatch.delenv("NOTIFY_RESULT_URLS", raising=False)
    else:
        monkeypatch.setenv("NOTIFY_RESULT_URLS", urls)
    get_settings.cache_clear()
    try:
        assert notifications_enabled(get_settings()) is expected
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize(
    "kind, subject",
    [
        ("ready", "Your Logan search is ready"),
        ("failed", "Your Logan search failed"),
        ("stopped", "We stopped watching your Logan search"),
    ],
)
def test_compose_subjects_are_fixed(kind, subject):
    got_subject, text, html = compose(kind, LINK)

    assert got_subject == subject
    assert LINK in text
    assert f'href="{LINK}"' in html
    assert "You asked to be emailed when this search finished." in text
    # Anyone can type any address into the form.
    assert "If you didn't ask for this, you can ignore it." in text
    assert "If you didn&#x27;t ask for this, you can ignore it." in html


def test_compose_carries_no_other_variable_text():
    # Two different links change nothing but the link.
    one = compose("ready", LINK)
    other = compose("ready", "https://x.example/r?job=job2")
    assert [part.replace(LINK, "@") for part in one] == [
        part.replace("https://x.example/r?job=job2", "@") for part in other
    ]


@pytest.mark.asyncio
async def test_send_posts_to_resend(resend):
    calls, _ = resend

    outcome = await send("ready", ADDRESS, LINK, "n-1")

    assert outcome == "sent"
    [request] = calls
    assert request.url == "https://api.resend.com/emails"
    assert request.headers["Authorization"] == "Bearer re_test"
    body = json.loads(request.content)
    assert body["from"] == "Logan Search <noreply@galaxyproject.org>"
    assert body["to"] == [ADDRESS]
    assert body["subject"] == "Your Logan search is ready"
    assert LINK in body["text"] and LINK in body["html"]


@pytest.mark.asyncio
async def test_send_uses_notification_id_as_idempotency_key(resend):
    calls, _ = resend

    await send("ready", ADDRESS, LINK, "3f1c-notification")

    assert calls[0].headers["Idempotency-Key"] == "3f1c-notification"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response, outcome",
    [
        (httpx.Response(200, json={"id": "e"}), "sent"),
        (httpx.Response(422, json={"message": "invalid to"}), "undeliverable"),
        (httpx.Response(400, json={"message": "bad"}), "undeliverable"),
        (httpx.Response(429, json={"message": "slow down"}), "retry"),
        # Our key or sender is wrong, not the address: keep the row for when
        # the deploy is fixed.
        (httpx.Response(401, json={"message": "missing key"}), "retry"),
        (httpx.Response(403, json={"message": "domain not verified"}), "retry"),
        (httpx.Response(409, json={"message": "concurrent idempotent"}), "retry"),
        (httpx.Response(500, json={"message": "oops"}), "retry"),
        (httpx.ReadTimeout("timed out"), "retry"),
    ],
)
async def test_send_outcomes(resend, response, outcome):
    _, answer = resend
    answer["response"] = response

    assert await send("failed", ADDRESS, LINK, "n-1") == outcome


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"id": "e"}),
        httpx.Response(422, json={"message": f"invalid {ADDRESS}"}),
        httpx.Response(500, json={"message": "oops"}),
        httpx.ConnectError(f"cannot reach for {ADDRESS}"),
    ],
)
async def test_send_never_logs_address(resend, caplog, response):
    _, answer = resend
    answer["response"] = response
    caplog.set_level(logging.DEBUG)

    await send("ready", ADDRESS, LINK, "n-1")

    assert "ana" not in caplog.text
    assert "example.org" not in caplog.text


@pytest.mark.asyncio
async def test_a_misconfigured_key_is_logged_as_an_error(resend, caplog):
    import logging

    _, answer = resend
    answer["response"] = httpx.Response(403, json={"message": "domain not verified"})
    caplog.set_level(logging.DEBUG)

    await send("ready", ADDRESS, LINK, "n-1")

    assert any(r.levelno >= logging.ERROR for r in caplog.records)
