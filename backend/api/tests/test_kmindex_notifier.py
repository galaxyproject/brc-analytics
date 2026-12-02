"""The background pass that emails Logan searchers when their search ends."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from bioblend import ConnectionError as BioblendConnectionError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.db.crud import create_notification, finish_notification
from app.db.models import Base, KmindexNotification
from app.models.galaxy import GalaxyJobStatus
from app.services import kmindex_notifier
from app.services.galaxy_service import (
    GalaxyJobAggregating,
    GalaxyJobFailed,
    GalaxyJobNotFound,
    GalaxySubmitNotStarted,
)
from app.services.kmindex_notifier import notify_pass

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


def _not_found(status, body):
    """GalaxyJobNotFound as get_job_status raises it, over bioblend's error."""
    try:
        raise BioblendConnectionError("GET failed", body=body, status_code=status)
    except BioblendConnectionError as cause:
        try:
            raise GalaxyJobNotFound("No Galaxy job job1") from cause
        except GalaxyJobNotFound as e:
            return e


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, body",
    [
        (404, '{"err_msg": "Object not found", "err_code": 404001}'),
        (400, b'{"err_msg": "Invalid id: malformed id", "err_code": 400009}'),
    ],
)
async def test_vanished_job_sends_failed(db, mail, galaxy, status, body):
    primary, reader = galaxy
    reader.get_job_status.side_effect = _not_found(status, body)
    row_id = await _add(db, galaxy_job_id="job1")

    await notify_pass(primary, now=NOW)

    assert (await _row(db, row_id)).status == "failed_sent"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        _not_found(404, "<html><body>Down for maintenance</body></html>"),
        _not_found(404, b""),
        GalaxyJobNotFound("No Galaxy job job1"),
    ],
)
async def test_a_404_galaxy_did_not_send_keeps_waiting(db, mail, galaxy, error):
    # A maintenance page or a proxy answering 404 says nothing about the job;
    # taking it at its word would mail "failed" to everyone mid-outage.
    primary, reader = galaxy
    reader.get_job_status.side_effect = error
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
async def test_too_large_still_sends_ready(db, mail, galaxy):
    # The results page works for a search too big to export; only the
    # download doesn't, and the email says nothing about downloads.
    primary, reader = galaxy
    reader.get_kmindex_results.return_value = MagicMock(export_status="too_large")
    await _add(db, galaxy_job_id="job1")

    await notify_pass(primary, now=NOW)

    assert mail.await_args.args[0] == "ready"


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
async def test_loop_books_only_when_notifications_off(monkeypatch):
    _settings_env(monkeypatch, notify=False)
    book = AsyncMock(return_value=0)
    notify = AsyncMock()
    monkeypatch.setattr(kmindex_notifier, "book_held_requests", book)
    monkeypatch.setattr(kmindex_notifier, "notify_pass", notify)
    try:
        await kmindex_notifier.run_once(MagicMock())
    finally:
        get_settings.cache_clear()

    book.assert_awaited_once()
    notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_loop_runs_both_when_notifications_on(monkeypatch):
    _settings_env(monkeypatch)
    book = AsyncMock(return_value=0)
    notify = AsyncMock(return_value={})
    monkeypatch.setattr(kmindex_notifier, "book_held_requests", book)
    monkeypatch.setattr(kmindex_notifier, "notify_pass", notify)
    try:
        await kmindex_notifier.run_once(MagicMock())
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
async def test_sweep_runs_even_when_sending_is_off(monkeypatch):
    _settings_env(monkeypatch, notify=False)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    get_settings.cache_clear()
    sweep = AsyncMock()
    monkeypatch.setattr(kmindex_notifier, "sweep_notifications", sweep)
    monkeypatch.setattr(
        kmindex_notifier, "book_held_requests", AsyncMock(return_value=0)
    )
    monkeypatch.setattr(kmindex_notifier, "notify_pass", AsyncMock())
    try:
        await kmindex_notifier.run_once(MagicMock())
    finally:
        get_settings.cache_clear()

    sweep.assert_awaited_once()
    kmindex_notifier.notify_pass.assert_not_awaited()
