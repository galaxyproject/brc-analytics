"""The background pass that emails Logan searchers when their search ends."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.db.crud import create_notification, finish_notification, mark_hold_failed
from app.db.models import Base, KmindexHeldSearch, KmindexNotification
from app.models.galaxy import GalaxyJobResponse, GalaxyJobStatus
from app.services import kmindex_notifier
from app.services.galaxy_service import (
    GalaxyJobAggregating,
    GalaxyJobFailed,
    GalaxyJobNotFound,
    GalaxySubmitNotStarted,
)
from app.services.kmindex_notifier import notify_pass
from tests.test_galaxy_outage import _bioblend, _wrapped

URL = "https://brc-analytics.org/logan-search?job="
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


@pytest_asyncio.fixture()
async def db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    @asynccontextmanager
    async def fake_db_session():
        async with factory() as session:
            yield session

    monkeypatch.setattr(kmindex_notifier, "db_session", fake_db_session)
    get_settings.cache_clear()
    yield factory
    get_settings.cache_clear()
    await engine.dispose()


@pytest.fixture()
def mail(monkeypatch):
    sent = AsyncMock(return_value="sent")
    monkeypatch.setattr(kmindex_notifier.notification_mailer, "send", sent)
    return sent


def _status(complete, successful=False):
    return GalaxyJobStatus(
        created_time="t0",
        is_complete=complete,
        is_successful=successful,
        job_id="job1",
        state="ok" if successful else ("error" if complete else "running"),
        updated_time="t1",
    )


@pytest.fixture()
def galaxy():
    """A primary Galaxy whose for_job hands back one shared job reader."""
    primary = MagicMock()
    reader = MagicMock()
    primary.for_job = MagicMock(return_value=reader)
    reader.get_job_status = AsyncMock(return_value=_status(True, True))
    reader.get_kmindex_results = AsyncMock(return_value=MagicMock())
    return primary, reader


async def _add(factory, created=NOW, **target):
    async with factory() as session:
        row = await create_notification(
            session, email="ana@example.org", result_url=URL, **target
        )
        row.created_at = created
        await session.commit()
        return row.id


async def _row(factory, notification_id):
    async with factory() as session:
        return await session.get(KmindexNotification, notification_id)


@pytest.mark.asyncio
async def test_tool_request_becomes_job_then_ready(db, mail, galaxy, monkeypatch):
    primary, reader = galaxy
    resolve = AsyncMock(return_value="job9")
    monkeypatch.setattr(kmindex_notifier, "resolve_queued_request", resolve)
    row_id = await _add(db, tool_request_id="req1")

    counts = await notify_pass(primary, now=NOW)

    resolve.assert_awaited_once_with(primary, "req1")
    mail.assert_awaited_once_with("ready", "ana@example.org", URL + "job9", str(row_id))
    row = await _row(db, row_id)
    assert (row.galaxy_job_id, row.status, row.email) == ("job9", "sent", None)
    assert counts["sent"] == 1


@pytest.mark.asyncio
async def test_still_held_tool_request_waits(db, mail, galaxy, monkeypatch):
    primary, _ = galaxy
    monkeypatch.setattr(
        kmindex_notifier, "resolve_queued_request", AsyncMock(return_value=None)
    )
    row_id = await _add(db, tool_request_id="req1")

    counts = await notify_pass(primary, now=NOW)

    mail.assert_not_awaited()
    row = await _row(db, row_id)
    assert row.status == "pending" and row.last_checked_at is not None
    assert counts["waiting"] == 1


@pytest.mark.asyncio
async def test_failed_tool_request_sends_failed(db, mail, galaxy, monkeypatch):
    primary, _ = galaxy
    monkeypatch.setattr(
        kmindex_notifier,
        "resolve_queued_request",
        AsyncMock(side_effect=GalaxySubmitNotStarted("refused")),
    )
    row_id = await _add(db, tool_request_id="req1")

    await notify_pass(primary, now=NOW)

    # No job ever existed, so the link is the search page.
    mail.assert_awaited_once_with(
        "failed",
        "ana@example.org",
        "https://brc-analytics.org/logan-search",
        str(row_id),
    )
    assert (await _row(db, row_id)).status == "failed_sent"


@pytest.mark.asyncio
async def test_running_job_waits_and_touches(db, mail, galaxy):
    primary, reader = galaxy
    reader.get_job_status.return_value = _status(False)
    row_id = await _add(db, galaxy_job_id="job1")

    await notify_pass(primary, now=NOW)

    mail.assert_not_awaited()
    reader.get_kmindex_results.assert_not_awaited()
    assert (await _row(db, row_id)).last_checked_at is not None


@pytest.mark.asyncio
async def test_failed_job_sends_failed(db, mail, galaxy):
    primary, reader = galaxy
    reader.get_job_status.return_value = _status(True, False)
    row_id = await _add(db, galaxy_job_id="job1")

    await notify_pass(primary, now=NOW)

    mail.assert_awaited_once_with(
        "failed", "ana@example.org", URL + "job1", str(row_id)
    )
    assert (await _row(db, row_id)).status == "failed_sent"


@pytest.mark.asyncio
async def test_paused_job_waits(db, mail, galaxy):
    # Galaxy pauses every service-account job when the account is over quota,
    # and they run once it is freed: not the moment to send the one email.
    primary, reader = galaxy
    reader.get_job_status.return_value = GalaxyJobStatus(
        created_time="t0",
        is_complete=True,
        is_successful=False,
        job_id="job1",
        state="paused",
        updated_time="t1",
    )
    row_id = await _add(db, galaxy_job_id="job1")

    counts = await notify_pass(primary, now=NOW)

    mail.assert_not_awaited()
    row = await _row(db, row_id)
    assert (row.status, row.email) == ("pending", "ana@example.org")
    assert counts["waiting"] == 1


@pytest.mark.asyncio
async def test_vanished_job_sends_failed(db, mail, galaxy):
    primary, reader = galaxy
    reader.get_job_status.side_effect = GalaxyJobNotFound(
        "No Galaxy job job1", confirmed=True
    )
    row_id = await _add(db, galaxy_job_id="job1")

    await notify_pass(primary, now=NOW)

    assert (await _row(db, row_id)).status == "failed_sent"


@pytest.mark.asyncio
async def test_a_404_galaxy_did_not_send_keeps_waiting(db, mail, galaxy):
    # A maintenance page or a proxy answering 404 says nothing about the job;
    # taking it at its word would mail "failed" to everyone mid-outage.
    primary, reader = galaxy
    reader.get_job_status.side_effect = GalaxyJobNotFound("No Galaxy job job1")
    row_id = await _add(db, galaxy_job_id="job1")

    counts = await notify_pass(primary, now=NOW)

    mail.assert_not_awaited()
    row = await _row(db, row_id)
    assert (row.status, row.email) == ("pending", "ana@example.org")
    assert counts["waiting"] == 1


@pytest.mark.asyncio
async def test_finished_job_merges_then_sends_ready(db, mail, galaxy):
    primary, reader = galaxy
    row_id = await _add(db, galaxy_job_id="job1")

    await notify_pass(primary, now=NOW)

    reader.get_kmindex_results.assert_awaited_once_with(
        "job1", limit=1, lane="native", wait=False
    )
    mail.assert_awaited_once_with("ready", "ana@example.org", URL + "job1", str(row_id))


@pytest.mark.asyncio
async def test_merge_in_progress_waits(db, mail, galaxy):
    primary, reader = galaxy
    reader.get_kmindex_results.side_effect = GalaxyJobAggregating("merging")
    row_id = await _add(db, galaxy_job_id="job1")

    counts = await notify_pass(primary, now=NOW)

    mail.assert_not_awaited()
    assert (await _row(db, row_id)).status == "pending"
    assert counts["waiting"] == 1


@pytest.mark.asyncio
async def test_job_that_fails_its_merge_sends_failed(db, mail, galaxy):
    # Galaxy said ok, but reading the results finds the job failed after all.
    primary, reader = galaxy
    reader.get_kmindex_results.side_effect = GalaxyJobFailed("kmindex failed")
    row_id = await _add(db, galaxy_job_id="job1")

    counts = await notify_pass(primary, now=NOW)

    mail.assert_awaited_once_with(
        "failed", "ana@example.org", URL + "job1", str(row_id)
    )
    assert (await _row(db, row_id)).status == "failed_sent"
    assert counts["failed_sent"] == 1


@pytest.mark.asyncio
async def test_mailer_retry_leaves_pending(db, mail, galaxy):
    primary, _ = galaxy
    mail.return_value = "retry"
    row_id = await _add(db, galaxy_job_id="job1")

    await notify_pass(primary, now=NOW)

    row = await _row(db, row_id)
    assert row.status == "pending" and row.email == "ana@example.org"


@pytest.mark.asyncio
async def test_mailer_undeliverable_finishes(db, mail, galaxy):
    primary, _ = galaxy
    mail.return_value = "undeliverable"
    row_id = await _add(db, galaxy_job_id="job1")

    counts = await notify_pass(primary, now=NOW)

    row = await _row(db, row_id)
    assert (row.status, row.email) == ("undeliverable", None)
    assert counts["undeliverable"] == 1


@pytest.mark.asyncio
async def test_watch_limit_sends_stopped(db, mail, galaxy):
    primary, reader = galaxy
    reader.get_job_status.return_value = _status(False)
    row_id = await _add(db, created=NOW - timedelta(days=8), galaxy_job_id="job1")

    await notify_pass(primary, now=NOW)

    mail.assert_awaited_once_with(
        "stopped", "ana@example.org", URL + "job1", str(row_id)
    )
    assert (await _row(db, row_id)).status == "stopped_sent"
    reader.get_job_status.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_bad_row_does_not_stop_the_pass(db, mail, galaxy):
    primary, reader = galaxy
    reader.get_job_status.side_effect = [
        RuntimeError("galaxy blip"),
        _status(True, True),
    ]
    bad = await _add(db, created=NOW - timedelta(minutes=2), galaxy_job_id="job1")
    good = await _add(db, galaxy_job_id="job2")

    counts = await notify_pass(primary, now=NOW)

    assert (await _row(db, bad)).status == "pending"
    assert (await _row(db, good)).status == "sent"
    assert counts["errors"] == 1


@pytest.mark.asyncio
async def test_each_job_is_read_through_for_job(db, mail, galaxy):
    # for_job is what sends a legacy id to Test Galaxy; that routing itself is
    # test_galaxy_legacy_target's to pin.
    primary, reader = galaxy
    await _add(db, galaxy_job_id="0123456789abcdef")

    await notify_pass(primary, now=NOW)

    primary.for_job.assert_called_with("0123456789abcdef")
    reader.get_job_status.assert_awaited_once_with("0123456789abcdef")
    primary.get_job_status.assert_not_called()


@pytest.mark.asyncio
async def test_pass_purges_old_finished_rows(db, mail, galaxy):
    primary, reader = galaxy
    reader.get_job_status.return_value = _status(False)
    old = await _add(db, created=NOW - timedelta(days=40), galaxy_job_id="job1")
    async with db() as session:
        await finish_notification(session, old, "sent")
        await session.commit()

    await notify_pass(primary, now=NOW)

    async with db() as session:
        left = (await session.execute(select(KmindexNotification))).scalars().all()
    assert left == []


class PendingCache:
    """Held-request records under their real keys, some already booked."""

    def __init__(self, request_ids, booked=()):
        from app.services import kmindex_pending

        self.keys = [kmindex_pending.request_key(rid) for rid in request_ids]
        self.booked = {kmindex_pending.recorded_key(rid) for rid in booked}

    async def keys_matching(self, pattern, limit):
        return [k for k in self.keys if k.startswith(pattern.rstrip("*"))][:limit]

    async def exists(self, key):
        return key in self.booked


@pytest.mark.asyncio
async def test_held_requests_are_resolved_and_counted(monkeypatch):
    galaxy = MagicMock()
    galaxy.cache = PendingCache(["req1", "req2", "req3"])
    answers = {"req1": "job1", "req2": None, "req3": "job3"}
    resolve = AsyncMock(side_effect=lambda _g, rid: answers[rid])
    monkeypatch.setattr(kmindex_notifier, "resolve_queued_request", resolve)

    booked = await kmindex_notifier.book_held_requests(galaxy)

    assert booked == 2
    assert [c.args[1] for c in resolve.await_args_list] == ["req1", "req2", "req3"]


@pytest.mark.asyncio
async def test_dead_and_broken_requests_do_not_stop_booking(monkeypatch):
    galaxy = MagicMock()
    galaxy.cache = PendingCache(["dead", "gone", "blip", "ok"])
    errors = {
        "dead": GalaxySubmitNotStarted("refused"),
        "gone": kmindex_notifier.ToolRequestNotFound("gone"),
        "blip": RuntimeError("galaxy down"),
    }

    async def resolve(_galaxy, rid):
        if rid in errors:
            raise errors[rid]
        return "job9"

    monkeypatch.setattr(kmindex_notifier, "resolve_queued_request", resolve)

    assert await kmindex_notifier.book_held_requests(galaxy) == 1


@pytest.mark.asyncio
async def test_held_request_with_job_is_booked_once(monkeypatch):
    # Through the real resolver: two passes over the same held request, and
    # claim_booking keeps it to one booking.
    from app.core.galaxy_credential import GalaxyCredential
    from app.models.galaxy import KmindexQuerySubmission
    from app.services import kmindex_booking, kmindex_pending
    from tests.test_kmindex_submit_pending import FakeCache

    cache = FakeCache()
    cache.keys_matching = AsyncMock(return_value=[kmindex_pending.request_key("req1")])
    submission = KmindexQuerySubmission(sequence="ACGT", indexes=["GENOMIC_BCT"])
    await kmindex_pending.remember(
        cache,
        "req1",
        submission,
        GalaxyCredential(kind="user", secret="tok", user_sub="sub-1"),
        "search-key",
    )
    galaxy = MagicMock()
    galaxy.cache = cache
    galaxy.check_tool_request = AsyncMock(return_value="job1")
    book = AsyncMock()
    monkeypatch.setattr(kmindex_booking, "book_kmindex_job", book)

    await kmindex_notifier.book_held_requests(galaxy)
    await kmindex_notifier.book_held_requests(galaxy)

    book.assert_awaited_once()
    job_id, credential = book.await_args.args[1], book.await_args.args[3]
    # A signed-in visitor's held search is booked to them, with no gate.
    assert job_id == "job1"
    assert (credential.kind, credential.user_sub) == ("user", "sub-1")


# --- the loop ------------------------------------------------------------------


def _settings_env(monkeypatch, *, key="svc", notify=True):
    monkeypatch.setenv("GALAXY_API_KEY", key)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:" if notify else "")
    monkeypatch.setenv("RESEND_API_KEY", "re_k" if notify else "")
    monkeypatch.setenv("NOTIFY_FROM", "a@b.org" if notify else "")
    monkeypatch.setenv("NOTIFY_RESULT_URLS", URL if notify else "")
    monkeypatch.setenv("NOTIFY_INTERVAL_SECONDS", "0")
    get_settings.cache_clear()


def test_no_task_without_galaxy_key(monkeypatch):
    _settings_env(monkeypatch, key="")
    try:
        assert kmindex_notifier.start_notifier_task() is None
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_loop_runs_both_when_notifications_on(monkeypatch):
    _settings_env(monkeypatch)
    book = AsyncMock(return_value=0)
    notify = AsyncMock(return_value={})
    monkeypatch.setattr(kmindex_notifier, "book_held_requests", book)
    monkeypatch.setattr(kmindex_notifier, "notify_pass", notify)
    monkeypatch.setattr(
        kmindex_notifier, "send_held_searches", AsyncMock(return_value=0)
    )
    monkeypatch.setattr(
        kmindex_notifier, "expire_held_searches", AsyncMock(return_value=0)
    )
    galaxy = MagicMock()
    galaxy.is_reachable = AsyncMock(return_value=True)
    try:
        await kmindex_notifier.run_once(galaxy)
    finally:
        get_settings.cache_clear()

    book.assert_awaited_once()
    notify.assert_awaited_once()


@pytest.mark.asyncio
async def test_loop_survives_a_failing_pass(monkeypatch):
    import asyncio

    _settings_env(monkeypatch)
    passes = []
    done = asyncio.Event()

    async def run_once(galaxy):
        passes.append(galaxy)
        if len(passes) == 1:
            raise RuntimeError("galaxy blip")
        done.set()

    monkeypatch.setattr(kmindex_notifier, "run_once", run_once)
    galaxy = MagicMock()
    monkeypatch.setattr(kmindex_notifier, "get_service_galaxy", lambda: galaxy)
    try:
        task = kmindex_notifier.start_notifier_task()
        await asyncio.wait_for(done.wait(), timeout=2)
        task.cancel()
    finally:
        get_settings.cache_clear()

    assert passes == [galaxy, galaxy]


@pytest.mark.asyncio
async def test_lifecycle_cancels_cleanly(monkeypatch):
    import asyncio

    _settings_env(monkeypatch)
    started = asyncio.Event()

    async def run_once(galaxy):
        started.set()

    monkeypatch.setattr(kmindex_notifier, "run_once", run_once)
    monkeypatch.setattr(kmindex_notifier, "get_service_galaxy", MagicMock)
    try:
        async with kmindex_notifier.lifecycle():
            await asyncio.wait_for(started.wait(), timeout=2)
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_held_then_job_resubmit_sends_one_email(db, mail, galaxy, monkeypatch):
    # Focus (1), end to end through the real save: the first ask lands on the
    # held tool request, the resubmit after Galaxy made the job names both.
    from app.services import kmindex_notify

    @asynccontextmanager
    async def same_db():
        async with db() as session:
            yield session

    monkeypatch.setattr(kmindex_notify, "db_session", same_db)
    monkeypatch.setattr(
        kmindex_notifier, "resolve_queued_request", AsyncMock(return_value="job1")
    )
    primary, _ = galaxy
    await kmindex_notify.save_notification(
        address="ana@example.org", result_url=URL, tool_request_id="req1"
    )
    await kmindex_notify.save_notification(
        address="ana@example.org",
        result_url=URL,
        galaxy_job_id="job1",
        tool_request_id="req1",
    )

    await notify_pass(primary, now=NOW)

    assert mail.await_count == 1


@pytest.mark.asyncio
async def test_every_row_is_reached_when_more_than_a_batch_wait(db, mail, galaxy):
    primary, reader = galaxy
    reader.get_job_status.return_value = _status(False)
    ids = [
        await _add(db, created=NOW - timedelta(minutes=10 - n), galaxy_job_id=f"j{n}")
        for n in range(3)
    ]

    await notify_pass(primary, now=NOW, batch=2)
    await notify_pass(primary, now=NOW + timedelta(minutes=1), batch=2)

    assert all([(await _row(db, i)).last_checked_at is not None for i in ids])


@pytest.mark.asyncio
async def test_retry_and_error_rows_also_go_to_the_back(db, mail, galaxy):
    primary, reader = galaxy
    mail.return_value = "retry"
    retried = await _add(db, created=NOW - timedelta(minutes=5), galaxy_job_id="job1")
    reader.get_job_status.side_effect = [_status(True, True), RuntimeError("blip")]
    errored = await _add(db, created=NOW - timedelta(minutes=4), galaxy_job_id="job2")

    await notify_pass(primary, now=NOW)

    assert (await _row(db, retried)).last_checked_at is not None
    assert (await _row(db, errored)).last_checked_at is not None


@pytest.mark.asyncio
async def test_galaxy_outage_logs_warnings_not_errors(db, mail, galaxy, caplog):
    import logging

    primary, reader = galaxy
    reader.get_job_status.side_effect = RuntimeError("galaxy unreachable")
    for n in range(3):
        await _add(db, galaxy_job_id=f"job{n}")
    caplog.set_level(logging.DEBUG)

    counts = await notify_pass(primary, now=NOW)

    assert counts["errors"] == 3
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.asyncio
async def test_booked_requests_are_not_asked_about_again(monkeypatch):
    galaxy = MagicMock()
    galaxy.cache = PendingCache(["req1", "req2"], booked=["req1"])
    resolve = AsyncMock(return_value="job2")
    monkeypatch.setattr(kmindex_notifier, "resolve_queued_request", resolve)

    await kmindex_notifier.book_held_requests(galaxy)

    assert [c.args[1] for c in resolve.await_args_list] == ["req2"]


@pytest.mark.asyncio
async def test_held_requests_past_a_batch_of_booked_ones_are_reached(monkeypatch):
    booked = [f"old{n}" for n in range(250)]
    galaxy = MagicMock()
    galaxy.cache = PendingCache([*booked, "new1"], booked=booked)
    resolve = AsyncMock(return_value=None)
    monkeypatch.setattr(kmindex_notifier, "resolve_queued_request", resolve)

    await kmindex_notifier.book_held_requests(galaxy, batch=200)

    assert [c.args[1] for c in resolve.await_args_list] == ["new1"]


@pytest.mark.asyncio
async def test_held_request_ids_strip_the_key_layout():
    from app.services import kmindex_pending

    cache = PendingCache(["req1", "req2"], booked=["req2"])

    assert await kmindex_pending.held_request_ids(cache, limit=10) == ["req1"]


@pytest.mark.asyncio
async def test_an_address_never_outlives_the_hard_deadline(db, mail, galaxy):
    # Resend keeps saying "try later": past the watch limit plus its grace the
    # row is closed and the address dropped anyway.
    primary, _ = galaxy
    mail.return_value = "retry"
    row_id = await _add(db, created=NOW - timedelta(days=10), galaxy_job_id="job1")

    await notify_pass(primary, now=NOW)

    row = await _row(db, row_id)
    assert (row.status, row.email) == ("expired", None)


@pytest.mark.asyncio
async def test_sending_switched_off_still_books_and_drops_old_addresses(
    db, mail, monkeypatch
):
    # Email switched off with rows still pending: nothing is sent, held
    # searches are still looked for, and an address past the hard deadline is
    # dropped all the same.
    _settings_env(monkeypatch, notify=False)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    get_settings.cache_clear()
    primary = MagicMock()
    primary.is_reachable = AsyncMock(return_value=True)
    primary.cache.keys_matching = AsyncMock(return_value=[])
    old = datetime.now(timezone.utc) - timedelta(days=10)
    recent = datetime.now(timezone.utc) - timedelta(days=1)
    old_id = await _add(db, created=old, galaxy_job_id="job1")
    recent_id = await _add(db, created=recent, galaxy_job_id="job2")

    await kmindex_notifier.run_once(primary)

    mail.assert_not_awaited()
    primary.cache.keys_matching.assert_awaited_once()
    row = await _row(db, old_id)
    assert (row.status, row.email) == ("expired", None)
    row = await _row(db, recent_id)
    assert (row.status, row.email) == ("pending", "ana@example.org")


# --- searches held through a Galaxy outage --------------------------------------


def _down_error():
    from tests.test_kmindex_hold_submit import _down

    return _down()


def _refused_error():
    from tests.test_kmindex_hold_submit import _refused

    return _refused()


def _holding_galaxy(*answers):
    from tests.test_kmindex_submit_pending import FakeCache

    primary, reader = MagicMock(), MagicMock()
    primary.cache = FakeCache()
    primary.credential = None
    primary.for_job = MagicMock(return_value=reader)
    primary.submit_kmindex_query = AsyncMock(side_effect=list(answers))
    reader.get_job_status = AsyncMock(return_value=_status(True, True))
    reader.get_kmindex_results = AsyncMock(return_value=MagicMock())
    return primary


async def _hold(factory, key, created=NOW):
    from app.db.crud import hold_search
    from app.models.galaxy import KmindexQuerySubmission

    submission = KmindexQuerySubmission(sequence="ACGT", indexes=["GENOMIC_BCT"])
    async with factory() as session:
        hold = await hold_search(
            session, search_key=key, submission=submission.model_dump_json()
        )
        hold.created_at = created
        await session.commit()
        return hold.id


async def _get_hold(factory, hold_id):
    from app.db.crud import get_hold

    async with factory() as session:
        return await get_hold(session, hold_id)


@pytest.mark.asyncio
async def test_held_searches_go_to_galaxy_oldest_first(db, monkeypatch):
    from app.models.galaxy import GalaxyJobResponse
    from app.services import kmindex_pending
    from app.services.galaxy_service import ToolRequestPending

    book = AsyncMock()
    monkeypatch.setattr(kmindex_notifier, "book_kmindex_job", book)
    older = await _hold(db, "older", created=NOW - timedelta(hours=1))
    newer = await _hold(db, "newer")
    galaxy = _holding_galaxy(
        GalaxyJobResponse(job_id="job1"), ToolRequestPending("req2", 0)
    )

    assert await kmindex_notifier.send_held_searches(galaxy) == 2

    first, second = [await _get_hold(db, i) for i in (older, newer)]
    assert (first.status, first.galaxy_job_id, first.submission) == (
        "sent",
        "job1",
        None,
    )
    assert (second.status, second.tool_request_id) == ("sent", "req2")
    sent = galaxy.submit_kmindex_query.await_args_list[0]
    assert sent.args[0].indexes == ["GENOMIC_BCT"] and sent.kwargs["wait"] == 0
    assert book.await_args.args[1] == "job1"
    # The held tool request is followed and booked like any other.
    assert await kmindex_pending.request_record(galaxy.cache, "req2")
    # Remembered under its search, so the same search sent again attaches to it.
    assert await kmindex_pending.queued_for(galaxy.cache, "newer") == "req2"


@pytest.mark.asyncio
async def test_galaxy_still_down_stops_the_batch(db):
    first = await _hold(db, "a", created=NOW - timedelta(hours=1))
    second = await _hold(db, "b")
    galaxy = _holding_galaxy(_down_error())

    assert await kmindex_notifier.send_held_searches(galaxy) == 0

    assert galaxy.submit_kmindex_query.await_count == 1
    one, two = [await _get_hold(db, i) for i in (first, second)]
    assert one.status == two.status == "waiting"


@pytest.mark.asyncio
async def test_a_send_that_never_connected_is_tried_every_pass(db):
    # Nothing reached Galaxy, so trying again can't run the search twice.
    hold_id = await _hold(db, "a")
    galaxy = _holding_galaxy(*[_down_error() for _ in range(4)])

    for _ in range(4):
        await kmindex_notifier.send_held_searches(galaxy)

    assert galaxy.submit_kmindex_query.await_count == 4
    hold = await _get_hold(db, hold_id)
    assert (hold.status, hold.attempts) == ("waiting", 0)


def _maybe_received_error():
    """A tool request POST whose answer never came back: Galaxy may have it."""
    import requests

    from app.services.galaxy_service import ToolRequestUnconfirmed

    try:
        try:
            try:
                raise requests.exceptions.ReadTimeout("no answer")
            except requests.exceptions.ReadTimeout as e:
                raise ToolRequestUnconfirmed("no answer") from e
        except ToolRequestUnconfirmed as e:
            raise Exception("kmindex query submission failed") from e
    except Exception as e:
        return e


async def _age_last_attempt(factory, hold_id, by):
    async with factory() as session:
        hold = await session.get(KmindexHeldSearch, hold_id)
        hold.last_attempt_at = hold.last_attempt_at - by
        await session.commit()


@pytest.mark.asyncio
async def test_a_send_galaxy_may_have_received_is_resent_once_later(db):
    hold_id = await _hold(db, "a")
    galaxy = _holding_galaxy(_maybe_received_error(), _maybe_received_error())

    await kmindex_notifier.send_held_searches(galaxy)
    hold = await _get_hold(db, hold_id)
    assert (hold.status, hold.attempts) == ("waiting", 1)

    # Not straight away: Galaxy just answered the probe and still lost the reply.
    await kmindex_notifier.send_held_searches(galaxy)
    assert galaxy.submit_kmindex_query.await_count == 1

    await _age_last_attempt(db, hold_id, kmindex_notifier.HELD_RESEND_DELAY)
    await kmindex_notifier.send_held_searches(galaxy)

    assert galaxy.submit_kmindex_query.await_count == 2
    hold = await _get_hold(db, hold_id)
    assert (hold.status, hold.submission) == ("failed", None)


@pytest.mark.asyncio
async def test_a_hold_waiting_to_be_resent_does_not_block_the_rest(db, monkeypatch):
    from app.models.galaxy import GalaxyJobResponse

    monkeypatch.setattr(kmindex_notifier, "book_kmindex_job", AsyncMock())

    waiting = await _hold(db, "a", created=NOW - timedelta(hours=1))
    other = await _hold(db, "b")
    galaxy = _holding_galaxy(_maybe_received_error(), GalaxyJobResponse(job_id="job2"))
    await kmindex_notifier.send_held_searches(galaxy)

    await kmindex_notifier.send_held_searches(galaxy)

    assert (await _get_hold(db, waiting)).status == "waiting"
    assert (await _get_hold(db, other)).galaxy_job_id == "job2"


@pytest.mark.asyncio
async def test_a_maintenance_page_does_not_fail_a_held_search(db):
    # The day's history isn't cached after an outage, so its lookup is the
    # first thing a 200 maintenance page breaks.
    from tests.test_galaxy_outage import _html_200, _wrapped

    hold_id = await _hold(db, "a")
    galaxy = _holding_galaxy(
        _wrapped(_html_200(), GalaxySubmitNotStarted("kmindex query submission failed"))
    )

    await kmindex_notifier.send_held_searches(galaxy)

    hold = await _get_hold(db, hold_id)
    assert (hold.status, hold.attempts) == ("waiting", 0)


@pytest.mark.asyncio
async def test_a_hold_a_proxy_refuses_does_not_block_the_rest(db, monkeypatch):
    # Galaxy answered the probe, so a 4xx page for one search (too large for
    # the proxy, say) is about that search: the ones behind it still go.
    monkeypatch.setattr(kmindex_notifier, "book_kmindex_job", AsyncMock())
    stuck = await _hold(db, "a", created=NOW - timedelta(hours=1))
    other = await _hold(db, "b")
    galaxy = _holding_galaxy(
        _wrapped(
            _bioblend(413, "<html>Request Entity Too Large</html>"),
            GalaxySubmitNotStarted("kmindex query submission failed"),
        ),
        GalaxyJobResponse(job_id="job2"),
    )

    assert await kmindex_notifier.send_held_searches(galaxy) == 1

    hold = await _get_hold(db, stuck)
    # Counted, so it sits out the resend delay and fails after the limit
    # instead of taking a batch slot every pass until it expires.
    assert (hold.status, hold.attempts) == ("waiting", 1)
    assert (await _get_hold(db, other)).galaxy_job_id == "job2"
    await kmindex_notifier.send_held_searches(galaxy)
    assert galaxy.submit_kmindex_query.await_count == 2


@pytest.mark.parametrize(
    "throttled",
    [
        _bioblend(429, '{"err_msg": "Too many requests", "err_code": 429001}'),
        _wrapped(
            _bioblend(429, "<html>Too Many Requests</html>"),
            GalaxySubmitNotStarted("kmindex query submission failed"),
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_429_leaves_the_hold_waiting_and_stops_the_batch(db, throttled):
    # Galaxy throttles the service account while the backlog drains after an
    # outage: that's no answer about the search, and the rest would get the
    # same, so wait for the next pass without counting it.
    first = await _hold(db, "a", created=NOW - timedelta(hours=1))
    second = await _hold(db, "b")
    galaxy = _holding_galaxy(throttled, GalaxyJobResponse(job_id="job1"))

    assert await kmindex_notifier.send_held_searches(galaxy) == 0

    assert galaxy.submit_kmindex_query.await_count == 1
    one, two = [await _get_hold(db, i) for i in (first, second)]
    assert (one.status, one.attempts, one.submission is not None) == (
        "waiting",
        0,
        True,
    )
    assert (two.status, two.attempts) == ("waiting", 0)

    assert await kmindex_notifier.send_held_searches(galaxy) == 1
    assert (await _get_hold(db, first)).galaxy_job_id == "job1"


@pytest.mark.parametrize("where", ["history", "tool_request"])
@pytest.mark.asyncio
async def test_a_429_from_the_real_submit_leaves_the_hold_waiting(db, where):
    # The same, through submit_kmindex_query rather than a hand-built error:
    # Galaxy throttling the history lookup or the tool request POST.
    from unittest.mock import patch

    from app.core.galaxy_credential import GalaxyCredential
    from app.services.galaxy_service import GalaxyService
    from app.services.kmindex_indexes import FALLBACK_INDEX_NAMES
    from tests.test_kmindex_submit_pending import FakeCache

    throttled = _bioblend(429, '{"err_msg": "Too many requests"}')
    with patch("app.services.galaxy_service.GalaxyInstance"):
        galaxy = GalaxyService(
            FakeCache(), credential=GalaxyCredential(kind="service", secret="k")
        )
    galaxy.list_kmindex_indexes = AsyncMock(return_value=list(FALLBACK_INDEX_NAMES))
    if where == "history":
        galaxy._get_or_create_shared_history = AsyncMock(side_effect=throttled)
    else:
        galaxy._get_or_create_shared_history = AsyncMock(return_value="h1")
        galaxy.gi.make_post_request.side_effect = throttled
    hold_id = await _hold(db, "a")

    assert await kmindex_notifier.send_held_searches(galaxy) == 0

    hold = await _get_hold(db, hold_id)
    assert (hold.status, hold.attempts) == ("waiting", 0)


@pytest.mark.asyncio
async def test_a_hold_that_no_longer_validates_is_failed_not_raised(db, monkeypatch):
    # A deploy during the outage can change what a search may hold; the pass
    # must not die on it every minute, taking booking and emails with it.
    monkeypatch.setattr(kmindex_notifier, "book_kmindex_job", AsyncMock())
    broken = await _hold(db, "a", created=NOW - timedelta(hours=1))
    other = await _hold(db, "b")
    async with db() as session:
        hold = await session.get(KmindexHeldSearch, broken)
        hold.submission = '{"sequence": "ACGT", "indexes": []}'
        await session.commit()
    galaxy = _holding_galaxy(GalaxyJobResponse(job_id="job2"))

    assert await kmindex_notifier.send_held_searches(galaxy) == 1

    assert (await _get_hold(db, broken)).status == "failed"
    assert (await _get_hold(db, other)).galaxy_job_id == "job2"


@pytest.mark.asyncio
async def test_a_hold_past_the_watch_limit_is_expired_not_sent(db, monkeypatch):
    # The sweep that expires it used to run only after the pass had sent it.
    _settings_env(monkeypatch)
    monkeypatch.setattr(
        kmindex_notifier, "book_held_requests", AsyncMock(return_value=0)
    )
    monkeypatch.setattr(kmindex_notifier, "notify_pass", AsyncMock(return_value={}))
    old = await _hold(db, "a", created=datetime.now(timezone.utc) - timedelta(days=8))
    galaxy = _holding_galaxy()
    galaxy.is_reachable = AsyncMock(return_value=True)

    await kmindex_notifier.run_once(galaxy)

    galaxy.submit_kmindex_query.assert_not_awaited()
    assert (await _get_hold(db, old)).status == "expired"


@pytest.mark.asyncio
async def test_a_search_galaxy_refuses_is_failed_and_dropped(db, monkeypatch):
    monkeypatch.setattr(kmindex_notifier, "book_kmindex_job", AsyncMock())
    hold_id = await _hold(db, "a", created=NOW - timedelta(hours=1))
    other = await _hold(db, "b")
    galaxy = _holding_galaxy(_refused_error(), GalaxyJobResponse(job_id="job2"))

    # The refusal is about that search alone: the one behind it still goes.
    assert await kmindex_notifier.send_held_searches(galaxy) == 1

    hold = await _get_hold(db, hold_id)
    assert (hold.status, hold.submission) == ("failed", None)
    assert (await _get_hold(db, other)).galaxy_job_id == "job2"


@pytest.mark.asyncio
async def test_an_email_on_a_hold_waits_then_follows_the_job(db, mail, monkeypatch):
    from app.models.galaxy import GalaxyJobResponse

    monkeypatch.setattr(kmindex_notifier, "book_kmindex_job", AsyncMock())
    hold_id = await _hold(db, "a")
    row_id = await _add(db, hold_id=hold_id)
    galaxy = _holding_galaxy(GalaxyJobResponse(job_id="job5"))

    counts = await notify_pass(galaxy, now=NOW)
    assert counts["waiting"] == 1
    mail.assert_not_awaited()

    await kmindex_notifier.send_held_searches(galaxy)
    await notify_pass(galaxy, now=NOW)

    mail.assert_awaited_once_with("ready", "ana@example.org", URL + "job5", str(row_id))


@pytest.mark.asyncio
async def test_an_email_on_a_refused_hold_says_failed(db, mail):
    hold_id = await _hold(db, "a")
    row_id = await _add(db, hold_id=hold_id)
    galaxy = _holding_galaxy(_refused_error())

    await kmindex_notifier.send_held_searches(galaxy)
    await notify_pass(galaxy, now=NOW)

    mail.assert_awaited_once_with(
        "failed",
        "ana@example.org",
        "https://brc-analytics.org/logan-search",
        str(row_id),
    )


@pytest.mark.asyncio
async def test_an_email_saved_after_its_hold_was_sent_still_follows_the_job(db, mail):
    # The submit saves the email just after the hold, and the watcher can send
    # the hold in between; the row must pick the hold's ids up for itself.
    from app.db.crud import mark_hold_sent

    hold_id = await _hold(db, "a")
    async with db() as session:
        await mark_hold_sent(
            session, hold_id, tool_request_id=None, galaxy_job_id="job5"
        )
        await session.commit()
    row_id = await _add(db, hold_id=hold_id)
    galaxy = _holding_galaxy()

    await notify_pass(galaxy, now=NOW)

    mail.assert_awaited_once_with("ready", "ana@example.org", URL + "job5", str(row_id))
    assert (await _row(db, row_id)).galaxy_job_id == "job5"


@pytest.mark.asyncio
async def test_an_email_on_an_expired_hold_says_stopped(db, mail):
    # Dated after its hold, as when the search was sent again with an
    # address; an older row gets "stopped" from the watch limit on its own.
    hold_id = await _hold(db, "a", created=NOW - timedelta(days=8))
    row_id = await _add(db, hold_id=hold_id)
    galaxy = _holding_galaxy()

    await kmindex_notifier.sweep_notifications(NOW)
    await notify_pass(galaxy, now=NOW)

    mail.assert_awaited_once_with(
        "stopped",
        "ana@example.org",
        "https://brc-analytics.org/logan-search",
        str(row_id),
    )


@pytest.mark.asyncio
async def test_sweep_expires_old_holds(db):
    old = await _hold(db, "old", created=NOW - timedelta(days=8))
    new = await _hold(db, "new")
    done = await _hold(db, "done", created=NOW - timedelta(days=31))
    async with db() as session:
        await mark_hold_failed(session, done)
        await session.commit()

    await kmindex_notifier.sweep_notifications(NOW)

    assert (await _get_hold(db, old)).status == "expired"
    assert (await _get_hold(db, old)).submission is None
    assert (await _get_hold(db, new)).status == "waiting"
    # A finished hold past retention is deleted, not kept for good.
    assert await _get_hold(db, done) is None


@pytest.mark.asyncio
async def test_a_pass_while_galaxy_is_down_asks_it_nothing(monkeypatch):
    _settings_env(monkeypatch)
    galaxy = MagicMock()
    galaxy.is_reachable = AsyncMock(return_value=False)
    calls = {
        name: AsyncMock(return_value={} if name == "notify_pass" else 0)
        for name in ("send_held_searches", "book_held_requests", "notify_pass")
    }
    for name, mock in calls.items():
        monkeypatch.setattr(kmindex_notifier, name, mock)
    sweep = AsyncMock()
    monkeypatch.setattr(kmindex_notifier, "sweep_notifications", sweep)
    try:
        await kmindex_notifier.run_once(galaxy)
    finally:
        get_settings.cache_clear()

    for mock in calls.values():
        mock.assert_not_awaited()
    sweep.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_pass_with_galaxy_back_sends_holds_first(monkeypatch):
    _settings_env(monkeypatch)
    galaxy = MagicMock()
    galaxy.is_reachable = AsyncMock(return_value=True)
    order = []

    def recorder(name, value):
        async def call(*args, **kwargs):
            order.append(name)
            return value

        return call

    monkeypatch.setattr(kmindex_notifier, "expire_held_searches", recorder("expire", 0))
    monkeypatch.setattr(kmindex_notifier, "send_held_searches", recorder("send", 0))
    monkeypatch.setattr(kmindex_notifier, "book_held_requests", recorder("book", 0))
    monkeypatch.setattr(kmindex_notifier, "notify_pass", recorder("notify", {}))
    try:
        await kmindex_notifier.run_once(galaxy)
    finally:
        get_settings.cache_clear()

    assert order == ["expire", "send", "book", "notify"]
