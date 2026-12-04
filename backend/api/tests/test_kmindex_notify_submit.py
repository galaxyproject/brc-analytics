"""Asking, at submit time, for an email when a Logan search finishes."""

import hashlib
import json
from contextlib import asynccontextmanager, suppress
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.galaxy_credential import GalaxyCredential
from app.db.models import Base, KmindexNotification
from app.models.galaxy import GalaxyJobResponse
from app.services import kmindex_holds, kmindex_notify
from app.services.kmindex_notify import normalise_address, result_url_for
from tests.test_galaxy_submit_ownership import (  # noqa: F401 -- fixture
    SUBMISSION_PAYLOAD,
    app_client,
)
from tests.test_kmindex_submit_pending import USER, galaxy  # noqa: F401

CHECK_CAPS = kmindex_notify.check_caps
SAVE_NOTIFICATION = kmindex_notify.save_notification
BRC = "https://brc-analytics.org/logan-search?job="
LOGAN = "https://logan.brc-analytics.org/results?job="
WITH_EMAIL = {**SUBMISSION_PAYLOAD, "notify_email": "ana@example.org"}


@pytest.fixture()
def notify(galaxy, monkeypatch):  # noqa: F811 -- fixture
    """Notifications switched on, with saves and caps recorded, not run."""
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_FROM", "Logan Search <noreply@galaxyproject.org>")
    monkeypatch.setenv("NOTIFY_RESULT_URLS", f"{BRC},{LOGAN}")
    get_settings.cache_clear()
    service, client = galaxy
    saves = AsyncMock()
    caps = AsyncMock()
    monkeypatch.setattr(kmindex_notify, "save_notification", saves)
    monkeypatch.setattr(kmindex_notify, "check_caps", caps)
    # No table behind the in-memory URL; holds have their own tests.
    monkeypatch.setattr(kmindex_holds, "waiting_hold_for", AsyncMock(return_value=None))
    yield service, client, saves, caps
    get_settings.cache_clear()


def _submit(client, payload=WITH_EMAIL, headers=None):
    return client.post("/api/v1/galaxy/kmindex/submit", json=payload, headers=headers)


def _job_now(service, job_id="job1"):
    service.submit_kmindex_query = AsyncMock(
        return_value=GalaxyJobResponse(job_id=job_id, upload_dataset_id="ds1")
    )


def test_normalise_strips_and_lowercases():
    assert normalise_address("  Ana@Example.ORG ") == "ana@example.org"


@pytest.mark.parametrize(
    "raw", ["", "ana", "ana@", "@example.org", "ana@example", "a b@example.org"]
)
def test_normalise_rejects_what_is_not_an_address(raw):
    with pytest.raises(ValueError):
        normalise_address(raw)


def test_address_is_normalised_before_cap_and_storage(notify):
    service, client, saves, caps = notify
    _job_now(service)

    response = _submit(client, {**WITH_EMAIL, "notify_email": "  Ana@Example.ORG "})

    assert response.status_code == 200
    assert saves.await_args.kwargs["address"] == "ana@example.org"
    assert caps.await_args.args[1] == "ana@example.org"


class CountingRedis:
    """
    The counting commands as Redis does them, or failing every call when
    broken. A lone EXPIRE always fails: it stands for the connection dropping
    between two commands, which must not leave a key counting with no expiry.
    """

    def __init__(self, broken=False):
        self.counts = {}
        self.ttls = {}
        self.broken = broken

    async def incr(self, key):
        if self.broken:
            raise ConnectionError("redis down")
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key, seconds):
        raise ConnectionError("connection lost")

    def pipeline(self, transaction=True):
        assert transaction
        return _Transaction(self)


class _Transaction:
    """SET NX EX and INCR, queued and then applied together."""

    def __init__(self, redis):
        self.redis = redis
        self.queued = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def set(self, key, value, ex=None, nx=False):
        self.queued.append(("set", key, value, ex, nx))
        return self

    def incr(self, key):
        self.queued.append(("incr", key))
        return self

    async def execute(self):
        if self.redis.broken:
            raise ConnectionError("redis down")
        results = []
        for command, key, *args in self.queued:
            if command == "incr":
                results.append(await self.redis.incr(key))
                continue
            value, ex, nx = args
            if nx and key in self.redis.counts:
                results.append(None)
                continue
            self.redis.counts[key] = value
            self.redis.ttls[key] = ex
            results.append(True)
        return results


def _cache(broken=False):
    cache = MagicMock()
    cache.redis = CountingRedis(broken)
    return cache


def _from(ip):
    request = MagicMock()
    request.client.host = ip
    request.headers = {}
    return request


@pytest.mark.asyncio
async def test_address_cap_counts_across_ips_and_case(monkeypatch):
    monkeypatch.setenv("NOTIFY_ADDRESS_DAILY_CAP", "3")
    monkeypatch.setenv("NOTIFY_IP_DAILY_CAP", "100")
    get_settings.cache_clear()
    cache = _cache()
    try:
        for n, raw in enumerate(
            ["ana@example.org", "ANA@example.org", " Ana@Example.ORG"]
        ):
            await kmindex_notify.check_caps(
                _from(f"10.0.0.{n}"), normalise_address(raw), cache
            )
        with pytest.raises(HTTPException) as caught:
            await kmindex_notify.check_caps(_from("10.0.0.9"), "ana@example.org", cache)
    finally:
        get_settings.cache_clear()

    assert caught.value.status_code == 429
    assert "email" in caught.value.detail
    assert not any("ana" in key for key in cache.redis.counts)


@pytest.mark.asyncio
async def test_address_key_is_not_a_bare_hash(monkeypatch):
    # A bare SHA-256 of an address can be reversed by hashing a list of
    # addresses, so the key is keyed with a server secret.
    keys = []
    for secret in ("one-secret", "another-secret"):
        monkeypatch.setenv("SESSION_COOKIE_SECRET", secret)
        get_settings.cache_clear()
        cache = _cache()
        try:
            await kmindex_notify.check_caps(_from("10.0.0.1"), "ana@example.org", cache)
        finally:
            get_settings.cache_clear()
        [key] = [k for k in cache.redis.counts if k.startswith("notify-addr:")]
        keys.append(key)

    bare = hashlib.sha256(b"ana@example.org").hexdigest()
    assert not any(bare in key for key in keys)
    assert keys[0] != keys[1]


@pytest.mark.asyncio
async def test_daily_cap_counts_across_addresses_and_ips(monkeypatch):
    # The per-address and per-IP caps don't bound the total, and every email
    # goes out under our sending domain.
    monkeypatch.setenv("NOTIFY_ADDRESS_DAILY_CAP", "100")
    monkeypatch.setenv("NOTIFY_IP_DAILY_CAP", "100")
    monkeypatch.setenv("NOTIFY_DAILY_CAP", "2")
    get_settings.cache_clear()
    cache = _cache()
    try:
        for n in range(2):
            await kmindex_notify.check_caps(
                _from(f"10.0.0.{n}"), f"a{n}@example.org", cache
            )
        with pytest.raises(HTTPException) as caught:
            await kmindex_notify.check_caps(_from("10.0.0.9"), "z@example.org", cache)
    finally:
        get_settings.cache_clear()

    assert caught.value.status_code == 429


@pytest.mark.asyncio
async def test_ip_cap_counts_across_addresses(monkeypatch):
    monkeypatch.setenv("NOTIFY_ADDRESS_DAILY_CAP", "100")
    monkeypatch.setenv("NOTIFY_IP_DAILY_CAP", "2")
    get_settings.cache_clear()
    cache = _cache()
    try:
        for n in range(2):
            await kmindex_notify.check_caps(
                _from("10.0.0.1"), f"a{n}@example.org", cache
            )
        with pytest.raises(HTTPException) as caught:
            await kmindex_notify.check_caps(_from("10.0.0.1"), "z@example.org", cache)
    finally:
        get_settings.cache_clear()

    assert caught.value.status_code == 429


@pytest.mark.asyncio
async def test_every_cap_key_expires_in_a_day():
    # The caps fail closed, so a key left without an expiry never resets:
    # notify-all would refuse every email once it reached its cap.
    cache = _cache()
    for n in range(2):
        with suppress(HTTPException):
            await kmindex_notify.check_caps(
                _from("10.0.0.1"), f"a{n}@example.org", cache
            )

    assert sorted(key.split(":")[0] for key in cache.redis.counts) == [
        "notify-addr",
        "notify-addr",
        "notify-all",
        "notify-ip",
    ]
    assert cache.redis.ttls == dict.fromkeys(
        cache.redis.counts, kmindex_notify.DAY_SECONDS
    )


@pytest.mark.asyncio
async def test_caps_fail_closed_when_redis_breaks():
    # The caps are what keep the form from mailing strangers; when they can't
    # be counted the email is refused, not waved through.
    with pytest.raises(HTTPException) as caught:
        await kmindex_notify.check_caps(
            _from("10.0.0.1"), "a@b.org", _cache(broken=True)
        )

    assert caught.value.status_code == 503
    assert "without an email" in caught.value.detail


@pytest.fixture()
def unmocked(notify, monkeypatch, tmp_path):
    """The notify fixture with the real caps and the real save put back."""
    service, client, _, _ = notify
    monkeypatch.setattr(kmindex_notify, "check_caps", CHECK_CAPS)
    monkeypatch.setattr(kmindex_notify, "save_notification", SAVE_NOTIFICATION)
    service.cache.redis = CountingRedis()
    # A file, since every request of the sync test client has its own loop.
    path = tmp_path / "notifications.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)

    @asynccontextmanager
    async def on_file():
        async_engine = create_async_engine(
            f"sqlite+aiosqlite:///{path}", poolclass=NullPool
        )
        async with AsyncSession(async_engine) as session:
            yield session
        await async_engine.dispose()

    monkeypatch.setattr(kmindex_notify, "db_session", on_file)

    def rows():
        with Session(engine) as session:
            return [
                (row.email, row.galaxy_job_id, row.tool_request_id, row.status)
                for row in session.scalars(select(KmindexNotification))
            ]

    yield service, client, rows
    engine.dispose()


def test_submit_counts_each_cap_and_saves_a_pending_row(unmocked):
    service, client, rows = unmocked
    _job_now(service)

    assert _submit(client).status_code == 200

    assert rows() == [("ana@example.org", "job1", None, "pending")]
    counts = service.cache.redis.counts
    assert sorted(key.split(":")[0] for key in counts) == [
        "notify-addr",
        "notify-all",
        "notify-ip",
    ]
    assert set(counts.values()) == {1}


def test_resubmit_of_a_held_search_keeps_one_row(unmocked):
    # Asked first on the held tool request, again while it waits, and again
    # once Galaxy has made its job: one row, so one email.
    service, client, rows = unmocked
    assert _submit(client).status_code == 202
    assert _submit(client).status_code == 202
    service.check_tool_request.return_value = "job7"

    assert _submit(client).status_code == 200

    assert rows() == [("ana@example.org", "job7", "aaaaaaaaaaaaaaaa", "pending")]


def test_refused_ask_spends_no_cap(unmocked):
    service, client, rows = unmocked

    response = _submit(client, {**WITH_EMAIL, "notify_email": "not an address"})

    assert response.status_code == 422
    assert service.cache.redis.counts == {}
    assert rows() == []


def test_bad_address_is_422(notify):
    service, client, saves, _ = notify

    response = _submit(client, {**WITH_EMAIL, "notify_email": "not an address"})

    assert response.status_code == 422
    service.submit_kmindex_query.assert_not_awaited()
    saves.assert_not_awaited()


def test_email_from_signed_in_user_is_422(notify):
    service, client, saves, _ = notify
    service.credential = USER

    response = _submit(client)

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Email notifications are only for searches made without signing in, for now."
    )
    service.submit_kmindex_query.assert_not_awaited()


def test_email_when_disabled_is_422(notify, monkeypatch):
    service, client, _, _ = notify
    monkeypatch.setenv("RESEND_API_KEY", "")
    get_settings.cache_clear()

    response = _submit(client)

    assert response.status_code == 422
    service.submit_kmindex_query.assert_not_awaited()


def test_caps_return_429_before_submitting(notify):
    service, client, saves, caps = notify
    caps.side_effect = HTTPException(status_code=429, detail="Too many emails")

    response = _submit(client)

    assert response.status_code == 429
    service.submit_kmindex_query.assert_not_awaited()
    saves.assert_not_awaited()


def test_direct_job_writes_notification(notify):
    service, client, saves, _ = notify
    _job_now(service)

    assert _submit(client).status_code == 200

    saves.assert_awaited_once_with(
        address="ana@example.org",
        galaxy_job_id="job1",
        hold_id=None,
        result_url=BRC,
        tool_request_id=None,
    )


def test_queued_submit_writes_notification_by_tool_request(notify):
    _, client, saves, _ = notify

    assert _submit(client).status_code == 202

    saves.assert_awaited_once_with(
        address="ana@example.org",
        galaxy_job_id=None,
        hold_id=None,
        result_url=BRC,
        tool_request_id="aaaaaaaaaaaaaaaa",
    )


def test_resubmit_while_held_asks_for_the_same_target(notify):
    # The row-level dedupe (one pending row per address and target) is
    # create_notification's; here the held search must name the same target.
    _, client, saves, _ = notify
    _submit(client)

    assert _submit(client).status_code == 202

    assert saves.await_count == 2
    assert saves.await_args_list[0] == saves.await_args_list[1]


def test_resubmit_once_held_search_has_a_job_names_both_ids(notify):
    # The first ask is on the tool request; naming both here is what lets the
    # row it already made absorb this one instead of a second email going out.
    service, client, saves, _ = notify
    _submit(client)
    service.check_tool_request.return_value = "job7"

    assert _submit(client).status_code == 200

    assert saves.await_args.kwargs == {
        "address": "ana@example.org",
        "galaxy_job_id": "job7",
        "hold_id": None,
        "result_url": BRC,
        "tool_request_id": "aaaaaaaaaaaaaaaa",
    }


def test_claim_race_asks_on_the_held_request(notify, monkeypatch):
    from app.services import kmindex_pending

    _, client, saves, _ = notify
    monkeypatch.setattr(
        kmindex_pending, "queued_for", AsyncMock(side_effect=[None, "bbbbbbbbbbbbbbbb"])
    )
    monkeypatch.setattr(kmindex_pending, "claim_search", AsyncMock(return_value=False))

    assert _submit(client).status_code == 202

    assert saves.await_args.kwargs["tool_request_id"] == "bbbbbbbbbbbbbbbb"


def test_address_is_not_part_of_the_search_fingerprint(notify):
    # Held without an email, sent again with one: still the same search.
    service, client, _, _ = notify
    first = _submit(client, SUBMISSION_PAYLOAD)

    again = _submit(client)

    assert again.status_code == 202
    assert again.json()["tool_request_id"] == first.json()["tool_request_id"]
    assert service.submit_kmindex_query.await_count == 1


@pytest.mark.parametrize(
    "origin, expected",
    [
        (None, BRC),
        ("https://evil.example", BRC),
        ("https://logan.brc-analytics.org", LOGAN),
        ("https://brc-analytics.org", BRC),
    ],
)
def test_missing_or_unknown_origin_uses_default_link(notify, origin, expected):
    service, client, saves, _ = notify
    _job_now(service)

    _submit(client, headers={"Origin": origin} if origin else None)

    assert saves.await_args.kwargs["result_url"] == expected


def test_result_url_for_ignores_path_and_port_tricks():
    settings = MagicMock(NOTIFY_RESULT_URLS=[BRC, LOGAN])
    assert (
        result_url_for("https://logan.brc-analytics.org.evil.example", settings) == BRC
    )
    assert result_url_for("http://logan.brc-analytics.org", settings) == BRC


def test_address_never_reaches_pending_record_or_fingerprint(notify):
    service, client, _, _ = notify

    _submit(client)

    stored = json.dumps(service.cache.store)
    assert "@" not in stored
    assert "notify_email" not in stored


def test_indexes_reports_notify_flag(notify, monkeypatch):
    service, client, _, _ = notify
    service.list_kmindex_indexes = AsyncMock(return_value=["GENOMIC_BCT"])

    assert (
        client.get("/api/v1/galaxy/kmindex/indexes").json()["notify_available"] is True
    )

    monkeypatch.setenv("NOTIFY_FROM", "")
    get_settings.cache_clear()
    assert (
        client.get("/api/v1/galaxy/kmindex/indexes").json()["notify_available"] is False
    )


def test_submit_without_email_saves_nothing(notify):
    service, client, saves, caps = notify
    _job_now(service)

    assert _submit(client, SUBMISSION_PAYLOAD).status_code == 200

    saves.assert_not_awaited()
    caps.assert_not_awaited()


def test_signed_in_submit_without_email_is_unaffected(notify):
    service, client, saves, _ = notify
    service.credential = GalaxyCredential(kind="user", secret="t", user_sub="s")
    _job_now(service)

    assert _submit(client, SUBMISSION_PAYLOAD).status_code == 200
    saves.assert_not_awaited()


@pytest.mark.asyncio
async def test_save_notification_never_fails_or_logs_the_address(monkeypatch, caplog):
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def broken_db():
        raise RuntimeError("database down for ana@example.org")
        yield  # pragma: no cover

    monkeypatch.setattr(kmindex_notify, "db_session", broken_db)
    caplog.set_level("DEBUG")

    await kmindex_notify.save_notification(
        address="ana@example.org", result_url=BRC, galaxy_job_id="job1"
    )

    assert "ana" not in caplog.text and "example.org" not in caplog.text
