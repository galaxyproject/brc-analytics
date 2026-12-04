"""Pending Logan search notifications, and what's kept of them afterwards."""

from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.crud import (
    create_notification,
    finish_notification,
    pending_notifications,
    purge_finished_notifications,
    set_notification_job,
    touch_notification,
)
from app.db.models import Base, KmindexNotification

URL = "https://brc-analytics.org/logan-search?job="


@pytest_asyncio.fixture()
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


async def _all(db):
    return (await db.execute(select(KmindexNotification))).scalars().all()


@pytest.mark.asyncio
async def test_create_and_list_pending(db):
    first = await create_notification(
        db, email="a@example.org", result_url=URL, galaxy_job_id="job1"
    )
    second = await create_notification(
        db, email="b@example.org", result_url=URL, tool_request_id="req1"
    )
    await db.commit()

    rows = await pending_notifications(db, limit=10)

    assert [row.id for row in rows] == [first.id, second.id]
    assert rows[0].status == "pending"
    assert rows[1].galaxy_job_id is None


@pytest.mark.asyncio
async def test_pending_is_oldest_first_and_limited(db):
    for n in range(3):
        row = await create_notification(
            db, email="a@example.org", result_url=URL, galaxy_job_id=f"job{n}"
        )
        row.created_at = datetime(2026, 12, 1, tzinfo=timezone.utc) - timedelta(hours=n)
    await db.commit()

    rows = await pending_notifications(db, limit=2)

    assert [row.galaxy_job_id for row in rows] == ["job2", "job1"]


@pytest.mark.asyncio
async def test_duplicate_pending_target_and_email_returns_none(db):
    await create_notification(
        db, email="a@example.org", result_url=URL, tool_request_id="req1"
    )
    await db.commit()

    again = await create_notification(
        db, email="a@example.org", result_url=URL, tool_request_id="req1"
    )
    other = await create_notification(
        db, email="b@example.org", result_url=URL, tool_request_id="req1"
    )

    assert again is None
    assert other is not None


@pytest.mark.asyncio
async def test_a_target_is_required(db):
    with pytest.raises(ValueError):
        await create_notification(db, email="a@example.org", result_url=URL)


@pytest.mark.asyncio
async def test_finish_clears_email(db):
    row = await create_notification(
        db, email="a@example.org", result_url=URL, galaxy_job_id="job1"
    )
    await db.commit()

    await finish_notification(db, row.id, "sent")
    await db.commit()

    [stored] = await _all(db)
    assert stored.status == "sent"
    assert stored.email is None
    assert stored.sent_at is not None
    assert await pending_notifications(db, limit=10) == []


@pytest.mark.asyncio
async def test_set_job_on_tool_request_row(db):
    row = await create_notification(
        db, email="a@example.org", result_url=URL, tool_request_id="req1"
    )
    await db.commit()

    await set_notification_job(db, row.id, "job9")
    await touch_notification(db, row.id)
    await db.commit()

    [stored] = await _all(db)
    assert stored.galaxy_job_id == "job9"
    assert stored.last_checked_at is not None


@pytest.mark.asyncio
async def test_purge_keeps_pending_rows(db):
    old = datetime.now(timezone.utc) - timedelta(days=40)
    done = await create_notification(
        db, email="a@example.org", result_url=URL, galaxy_job_id="job1"
    )
    waiting = await create_notification(
        db, email="b@example.org", result_url=URL, galaxy_job_id="job2"
    )
    recent = await create_notification(
        db, email="c@example.org", result_url=URL, galaxy_job_id="job3"
    )
    done.created_at = old
    waiting.created_at = old
    await db.commit()
    await finish_notification(db, done.id, "sent")
    await finish_notification(db, recent.id, "failed_sent")
    await db.commit()

    deleted = await purge_finished_notifications(
        db, older_than=datetime.now(timezone.utc) - timedelta(days=30)
    )
    await db.commit()

    assert deleted == 1
    assert {row.galaxy_job_id for row in await _all(db)} == {"job2", "job3"}


@pytest.mark.asyncio
async def test_job_ask_joins_the_pending_tool_request_row(db):
    first = await create_notification(
        db, email="a@example.org", result_url=URL, tool_request_id="req1"
    )
    await db.commit()

    again = await create_notification(
        db,
        email="a@example.org",
        result_url=URL,
        galaxy_job_id="job1",
        tool_request_id="req1",
    )
    await db.commit()

    assert again is None
    [row] = await _all(db)
    assert (row.id, row.galaxy_job_id) == (first.id, "job1")


@pytest.mark.asyncio
async def test_tool_request_ask_joins_a_row_that_already_has_the_job(db):
    await create_notification(
        db,
        email="a@example.org",
        result_url=URL,
        galaxy_job_id="job1",
        tool_request_id="req1",
    )
    await db.commit()

    assert (
        await create_notification(
            db, email="a@example.org", result_url=URL, tool_request_id="req1"
        )
        is None
    )
    assert (
        await create_notification(
            db, email="a@example.org", result_url=URL, galaxy_job_id="job1"
        )
        is None
    )


@pytest.mark.asyncio
async def test_checked_rows_go_to_the_back_of_the_line(db):
    ids = []
    for n in range(3):
        row = await create_notification(
            db, email="a@example.org", result_url=URL, galaxy_job_id=f"job{n}"
        )
        row.created_at = datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(
            minutes=n
        )
        ids.append(row.id)
    await db.commit()

    first = await pending_notifications(db, limit=2)
    for row in first:
        await touch_notification(db, row.id)
    await db.commit()
    second = await pending_notifications(db, limit=2)

    assert [row.id for row in first] == ids[:2]
    assert second[0].id == ids[2]


@pytest.mark.asyncio
async def test_expire_closes_old_pending_rows_and_clears_their_address(db):
    from app.db.crud import expire_stale_notifications

    old = await create_notification(
        db, email="a@example.org", result_url=URL, galaxy_job_id="job1"
    )
    new = await create_notification(
        db, email="b@example.org", result_url=URL, galaxy_job_id="job2"
    )
    old.created_at = datetime.now(timezone.utc) - timedelta(days=20)
    await db.commit()

    expired = await expire_stale_notifications(
        db, older_than=datetime.now(timezone.utc) - timedelta(days=9)
    )
    await db.commit()

    assert expired == 1
    rows = {row.galaxy_job_id: row for row in await _all(db)}
    assert (rows["job1"].status, rows["job1"].email) == ("expired", None)
    assert rows["job2"].status == "pending"
