"""A search sent while Galaxy is down is kept, not lost."""

import json
import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
import requests
from bioblend import ConnectionError as BioblendConnectionError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.db.crud import mark_hold_failed, mark_hold_sent
from app.db.models import Base, KmindexHeldSearch, KmindexNotification
from app.services import kmindex_holds, kmindex_notify
from app.services.galaxy_service import GalaxySubmitNotStarted, ToolRequestUnconfirmed
from tests.test_galaxy_submit_ownership import (  # noqa: F401 -- fixture
    SUBMISSION_PAYLOAD,
    app_client,
)
from tests.test_kmindex_submit_pending import USER, galaxy  # noqa: F401


def _down():
    """What submit_kmindex_query raises when the tool request POST can't connect."""
    try:
        try:
            try:
                raise requests.exceptions.ConnectTimeout("timed out")
            except requests.exceptions.ConnectTimeout as e:
                raise ToolRequestUnconfirmed("timed out") from e
        except ToolRequestUnconfirmed as e:
            raise Exception("kmindex query submission failed") from e
    except Exception as e:
        return e


def _refused():
    try:
        try:
            raise BioblendConnectionError(
                "bad",
                body='{"err_msg": "Invalid tool state", "err_code": 400008}',
                status_code=400,
            )
        except BioblendConnectionError as e:
            raise GalaxySubmitNotStarted("kmindex query submission failed") from e
    except GalaxySubmitNotStarted as e:
        return e


@pytest_asyncio.fixture()
async def held(galaxy, monkeypatch):  # noqa: F811 -- fixture
    """Galaxy down, with a real (sqlite) table behind the holds."""
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    get_settings.cache_clear()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    @asynccontextmanager
    async def fake_db_session():
        async with factory() as session:
            yield session

    monkeypatch.setattr(kmindex_holds, "db_session", fake_db_session)
    service, client = galaxy
    service.submit_kmindex_query = AsyncMock(side_effect=_down())
    yield service, client, factory
    get_settings.cache_clear()
    await engine.dispose()


def _submit(client, payload=SUBMISSION_PAYLOAD):
    return client.post("/api/v1/galaxy/kmindex/submit", json=payload)


async def _holds(factory):
    async with factory() as session:
        return (await session.execute(select(KmindexHeldSearch))).scalars().all()


@pytest.mark.asyncio
async def test_a_search_sent_while_galaxy_is_down_is_held(held):
    service, client, factory = held

    response = _submit(client)

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "held" and body["hold_id"]
    assert "isn't answering" in body["message"]
    [hold] = await _holds(factory)
    assert str(hold.id) == body["hold_id"]
    kept = json.loads(hold.submission)
    assert kept["sequence"].endswith(SUBMISSION_PAYLOAD["sequence"])
    assert kept["indexes"] == SUBMISSION_PAYLOAD["indexes"]


@pytest.mark.asyncio
async def test_the_same_search_sent_again_is_the_same_hold(held):
    _, client, factory = held

    first = _submit(client).json()["hold_id"]
    again = _submit(client).json()["hold_id"]

    assert again == first
    assert len(await _holds(factory)) == 1


@pytest.mark.asyncio
async def test_a_held_search_sent_again_after_galaxy_is_back_is_the_same_hold(held):
    # Galaxy is back but the watcher hasn't reached this hold yet: sending the
    # search straight to Galaxy too would run it twice.
    from app.models.galaxy import GalaxyJobResponse

    service, client, factory = held
    hold_id = _submit(client).json()["hold_id"]
    service.submit_kmindex_query = AsyncMock(
        return_value=GalaxyJobResponse(job_id="job1")
    )

    response = _submit(client)

    assert response.status_code == 202
    assert response.json()["hold_id"] == hold_id
    service.submit_kmindex_query.assert_not_awaited()
    [hold] = await _holds(factory)
    assert hold.status == "waiting"


@pytest.mark.asyncio
async def test_a_search_whose_hold_was_sent_goes_to_galaxy_again(held):
    from app.models.galaxy import GalaxyJobResponse

    service, client, factory = held
    _submit(client)
    async with factory() as session:
        await mark_hold_sent(
            session,
            (await _holds(factory))[0].id,
            tool_request_id=None,
            galaxy_job_id="job0",
        )
        await session.commit()
    service.submit_kmindex_query = AsyncMock(
        return_value=GalaxyJobResponse(job_id="job1")
    )

    response = _submit(client)

    assert response.json()["job_id"] == "job1"


@pytest.mark.asyncio
async def test_a_submit_galaxy_may_have_received_counts_as_its_first_send(held):
    # The watcher then resends it once, 15 min on, not at its next pass.
    from tests.test_kmindex_notifier import _maybe_received_error

    service, client, factory = held
    service.submit_kmindex_query = AsyncMock(side_effect=_maybe_received_error())

    assert _submit(client).json()["status"] == "held"

    [hold] = await _holds(factory)
    assert hold.attempts == 1 and hold.last_attempt_at is not None


@pytest.mark.asyncio
async def test_a_submit_galaxy_may_have_received_reaches_galaxy_twice_at_most(
    held, monkeypatch
):
    from app.services import kmindex_notifier
    from tests.test_kmindex_notifier import _age_last_attempt, _maybe_received_error

    service, client, factory = held
    service.submit_kmindex_query = AsyncMock(side_effect=_maybe_received_error())
    hold_id = _submit(client).json()["hold_id"]
    monkeypatch.setattr(kmindex_notifier, "db_session", kmindex_holds.db_session)
    watcher = AsyncMock(side_effect=[_maybe_received_error() for _ in range(3)])
    service.submit_kmindex_query = watcher

    await kmindex_notifier.send_held_searches(service)
    assert watcher.await_count == 0

    for _ in range(2):
        await _age_last_attempt(
            factory, uuid.UUID(hold_id), kmindex_notifier.HELD_RESEND_DELAY
        )
        await kmindex_notifier.send_held_searches(service)

    assert watcher.await_count == 1
    [hold] = await _holds(factory)
    assert hold.status == "failed"


@pytest.mark.asyncio
async def test_a_submit_that_never_connected_is_sent_at_the_next_pass(held):
    _, client, factory = held

    _submit(client)

    [hold] = await _holds(factory)
    assert hold.attempts == 0 and hold.last_attempt_at is None


@pytest.mark.asyncio
async def test_a_refusal_is_not_held(held):
    service, client, factory = held
    service.submit_kmindex_query = AsyncMock(side_effect=_refused())

    response = _submit(client)

    assert response.status_code == 500
    assert await _holds(factory) == []


@pytest.mark.asyncio
async def test_a_signed_in_search_is_not_held(held):
    service, client, factory = held
    service.credential = USER

    response = _submit(client)

    assert response.status_code == 503
    assert response.headers["Retry-After"]
    assert "isn't answering" in response.json()["detail"]
    assert await _holds(factory) == []


@pytest.mark.asyncio
async def test_a_signed_in_search_galaxy_may_have_is_not_told_to_retry(held):
    # As for partner and MCP callers: a POST that connected and lost its
    # answer may be running, so no Retry-After invites a second copy.
    from tests.test_kmindex_notifier import _maybe_received_error

    service, client, _ = held
    service.credential = USER
    service.submit_kmindex_query = AsyncMock(side_effect=_maybe_received_error())

    response = _submit(client)

    assert response.status_code == 500
    assert "Retry-After" not in response.headers


@pytest.mark.asyncio
async def test_no_database_means_a_quick_503(held, monkeypatch):
    _, client, _ = held
    monkeypatch.setenv("DATABASE_URL", "")
    get_settings.cache_clear()

    response = _submit(client)

    assert response.status_code == 503
    assert response.headers["Retry-After"]


@pytest.mark.asyncio
async def test_an_email_asked_for_waits_on_the_hold(held, monkeypatch):
    # Through the real save: it never raises, so a hold id lost on the way to
    # the row would still answer 202 and the email would never be sent.
    _, client, factory = held
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_FROM", "Logan Search <noreply@galaxyproject.org>")
    monkeypatch.setenv("NOTIFY_RESULT_URLS", "https://x.org/r?job=")
    get_settings.cache_clear()
    monkeypatch.setattr(kmindex_notify, "db_session", kmindex_holds.db_session)
    monkeypatch.setattr(kmindex_notify, "check_caps", AsyncMock())

    body = _submit(
        client, {**SUBMISSION_PAYLOAD, "notify_email": "ana@example.org"}
    ).json()

    async with factory() as session:
        [row] = (await session.execute(select(KmindexNotification))).scalars().all()
    assert str(row.hold_id) == body["hold_id"]
    assert row.email == "ana@example.org"
    assert row.galaxy_job_id is None and row.tool_request_id is None


@pytest.mark.asyncio
async def test_an_email_asked_for_on_a_resend_waits_on_the_same_hold(held, monkeypatch):
    # The held page has no email field of its own; Reset and sending the same
    # search with an address is how one is added.
    _, client, factory = held
    hold_id = _submit(client).json()["hold_id"]
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("NOTIFY_FROM", "Logan Search <noreply@galaxyproject.org>")
    monkeypatch.setenv("NOTIFY_RESULT_URLS", "https://x.org/r?job=")
    get_settings.cache_clear()
    saves = AsyncMock()
    monkeypatch.setattr(kmindex_notify, "save_notification", saves)
    monkeypatch.setattr(kmindex_notify, "check_caps", AsyncMock())

    body = _submit(
        client, {**SUBMISSION_PAYLOAD, "notify_email": "ana@example.org"}
    ).json()

    assert body["hold_id"] == hold_id
    assert str(saves.await_args.kwargs["hold_id"]) == hold_id
    assert len(await _holds(factory)) == 1


def _status(client, hold_id):
    return client.get(f"/api/v1/galaxy/kmindex/holds/{hold_id}")


@pytest.mark.asyncio
async def test_hold_status_follows_the_hold(held):
    _, client, factory = held
    hold_id = _submit(client).json()["hold_id"]

    assert _status(client, hold_id).json() == {
        "hold_id": hold_id,
        "job_id": None,
        "status": "held",
        "tool_request_id": None,
    }

    async with factory() as session:
        await mark_hold_sent(
            session,
            (await _holds(factory))[0].id,
            tool_request_id="req1",
            galaxy_job_id=None,
        )
        await session.commit()
    assert _status(client, hold_id).json()["status"] == "queued"
    assert _status(client, hold_id).json()["tool_request_id"] == "req1"


@pytest.mark.asyncio
async def test_hold_status_with_a_job(held):
    _, client, factory = held
    hold_id = _submit(client).json()["hold_id"]
    async with factory() as session:
        await mark_hold_sent(
            session,
            (await _holds(factory))[0].id,
            tool_request_id="req1",
            galaxy_job_id="job1",
        )
        await session.commit()

    body = _status(client, hold_id).json()
    assert (body["status"], body["job_id"]) == ("submitted", "job1")


@pytest.mark.asyncio
async def test_hold_status_when_galaxy_refused_it(held):
    _, client, factory = held
    hold_id = _submit(client).json()["hold_id"]
    async with factory() as session:
        await mark_hold_failed(session, (await _holds(factory))[0].id)
        await session.commit()

    assert _status(client, hold_id).json()["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    # A mangled link must be a 404 too: the page stops polling only on that.
    "hold_id",
    ["0b9f6a52-1c3e-4c5e-9d1a-2f0e8b7c6d5a", "not-a-hold", "x" * 100],
)
async def test_unknown_holds_are_404(held, hold_id):
    _, client, _ = held

    assert _status(client, hold_id).status_code == 404


def test_notification_rows_can_wait_on_a_hold():
    # The column the save above writes to.
    assert "hold_id" in KmindexNotification.__table__.columns
