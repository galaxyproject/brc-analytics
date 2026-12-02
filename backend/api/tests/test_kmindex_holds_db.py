"""Searches kept while Galaxy is down, and what's kept of them afterwards."""

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.db.crud import (
    create_notification,
    expire_stale_holds,
    get_hold,
    hold_search,
    mark_hold_failed,
    mark_hold_sent,
    purge_finished_holds,
    touch_hold,
    waiting_holds,
)
from app.db.models import Base, KmindexHeldSearch, KmindexNotification
from app.models.galaxy import KmindexQuerySubmission
from app.services import kmindex_holds

URL = "https://brc-analytics.org/logan-search?job="
SEARCH = '{"sequence": "ACGT", "indexes": ["a"]}'


@pytest_asyncio.fixture()
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_the_same_search_held_twice_is_one_hold(db):
    first = await hold_search(db, search_key="k1", submission=SEARCH)
    again = await hold_search(db, search_key="k1", submission=SEARCH)
    other = await hold_search(db, search_key="k2", submission=SEARCH)

    assert again.id == first.id
    assert other.id != first.id
    assert first.status == "waiting" and first.submission == SEARCH


@pytest.mark.asyncio
async def test_a_sent_search_held_again_is_a_new_hold(db):
    first = await hold_search(db, search_key="k1", submission=SEARCH)
    await mark_hold_sent(db, first.id, tool_request_id="req1", galaxy_job_id=None)

    again = await hold_search(db, search_key="k1", submission=SEARCH)

    assert again.id != first.id


@pytest.mark.asyncio
async def test_waiting_holds_oldest_first(db):
    old = await hold_search(db, search_key="old", submission=SEARCH)
    old.created_at = datetime.now(timezone.utc) - timedelta(hours=2)
    new = await hold_search(db, search_key="new", submission=SEARCH)
    gone = await hold_search(db, search_key="gone", submission=SEARCH)
    await mark_hold_failed(db, gone.id)
    await db.flush()

    assert [h.id for h in await waiting_holds(db, 10)] == [old.id, new.id]
    assert [h.id for h in await waiting_holds(db, 1)] == [old.id]


@pytest.mark.asyncio
async def test_sending_drops_the_search_and_tells_its_notifications(db):
    hold = await hold_search(db, search_key="k1", submission=SEARCH)
    await create_notification(
        db, email="a@example.org", result_url=URL, hold_id=hold.id
    )

    await mark_hold_sent(db, hold.id, tool_request_id="req1", galaxy_job_id="job1")

    hold = await get_hold(db, hold.id)
    assert (hold.status, hold.submission, hold.search_key) == ("sent", None, None)
    assert (hold.tool_request_id, hold.galaxy_job_id) == ("req1", "job1")
    [note] = (await db.execute(select(KmindexNotification))).scalars().all()
    assert (note.tool_request_id, note.galaxy_job_id) == ("req1", "job1")


@pytest.mark.asyncio
async def test_a_notification_for_a_hold_is_asked_once(db):
    hold = await hold_search(db, search_key="k1", submission=SEARCH)
    first = await create_notification(
        db, email="a@example.org", result_url=URL, hold_id=hold.id
    )
    again = await create_notification(
        db, email="a@example.org", result_url=URL, hold_id=hold.id
    )

    assert first is not None and again is None


@pytest.mark.asyncio
async def test_failing_drops_the_search(db):
    hold = await hold_search(db, search_key="k1", submission=SEARCH)

    await mark_hold_failed(db, hold.id)

    hold = await get_hold(db, hold.id)
    assert (hold.status, hold.submission, hold.search_key) == ("failed", None, None)


@pytest.mark.asyncio
async def test_touch_counts_attempts(db):
    hold = await hold_search(db, search_key="k1", submission=SEARCH)

    await touch_hold(db, hold.id)
    await touch_hold(db, hold.id)

    hold = await get_hold(db, hold.id)
    assert hold.attempts == 2 and hold.last_attempt_at is not None


@pytest.mark.asyncio
async def test_expire_drops_old_waiting_searches_only(db):
    now = datetime.now(timezone.utc)
    old = await hold_search(db, search_key="old", submission=SEARCH)
    old.created_at = now - timedelta(days=8)
    new = await hold_search(db, search_key="new", submission=SEARCH)
    await db.flush()

    assert await expire_stale_holds(db, now - timedelta(days=7)) == 1

    old = await get_hold(db, old.id)
    assert (old.status, old.submission, old.search_key) == ("expired", None, None)
    assert (await get_hold(db, new.id)).status == "waiting"


@pytest.mark.asyncio
async def test_purge_deletes_old_finished_holds_only(db):
    now = datetime.now(timezone.utc)
    done = await hold_search(db, search_key="done", submission=SEARCH)
    await mark_hold_failed(db, done.id)
    done.created_at = now - timedelta(days=40)
    waiting = await hold_search(db, search_key="waiting", submission=SEARCH)
    waiting.created_at = now - timedelta(days=40)
    await db.flush()

    assert await purge_finished_holds(db, now - timedelta(days=30)) == 1

    left = (await db.execute(select(KmindexHeldSearch))).scalars().all()
    assert [h.id for h in left] == [waiting.id]


@asynccontextmanager
async def _broken_session():
    raise OperationalError("SELECT", {}, Exception("no such table"))
    yield  # pragma: no cover


@pytest.fixture()
def broken_db(monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    get_settings.cache_clear()
    monkeypatch.setattr(kmindex_holds, "db_session", _broken_session)
    caplog.set_level(logging.WARNING)
    yield caplog
    get_settings.cache_clear()


def _loud(caplog):
    """Logged as an error with its traceback, so Sentry sees the cause."""
    return [r for r in caplog.records if r.levelno >= logging.ERROR and r.exc_info]


@pytest.mark.asyncio
async def test_a_failed_hold_lookup_is_loud_and_lets_the_search_go(broken_db):
    # A broken database shouldn't stop Logan searches, which don't otherwise
    # need it, but it mustn't pass quietly either.
    assert await kmindex_holds.waiting_hold_for("k1") is None
    assert _loud(broken_db)


@pytest.mark.asyncio
async def test_a_failed_hold_is_loud_and_the_caller_says_try_later(broken_db):
    submission = KmindexQuerySubmission(sequence="ACGT", indexes=["GENOMIC_BCT"])

    assert await kmindex_holds.hold_for_outage("k1", submission) is None
    assert _loud(broken_db)
