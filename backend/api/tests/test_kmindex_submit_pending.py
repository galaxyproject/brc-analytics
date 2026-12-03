"""A web submit whose tool request Galaxy hasn't turned into a job yet.

usegalaxy.org has sat on tool requests for hours. The submit used to give up
after two minutes with a 500, and every retry queued the search again. These
pin the replacement: hand the request back, let the page poll it, and attach a
resubmit of the same search to the request already queued.
"""

import json
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import RedisError

from app.api.v1.galaxy import get_galaxy_service
from app.core.galaxy_credential import GalaxyCredential
from app.models.galaxy import GalaxyJobResponse
from app.services import kmindex_booking
from app.services.galaxy_service import (
    GalaxySubmitNotStarted,
    ToolRequestNotFound,
    ToolRequestPending,
)
from tests.test_galaxy_submit_ownership import (  # noqa: F401 -- fixture
    SUBMISSION_PAYLOAD,
    _stub_service,
    app_client,
)

SERVICE = GalaxyCredential(kind="service", secret="k")
USER = GalaxyCredential(kind="user", secret="tok", user_sub="sub-1")


class FakeCache:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key):
        value = self.store.get(key)
        return json.loads(value) if value else None

    async def set(self, key, value, ttl=3600):
        self.store[key] = json.dumps(value)
        self.ttls[key] = ttl
        return True

    async def set_if_absent(self, key, value, ttl):
        if key in self.store:
            return False
        self.store[key] = json.dumps(value)
        self.ttls[key] = ttl
        return True

    async def delete(self, key):
        return self.store.pop(key, None) is not None

    async def exists(self, key):
        return key in self.store


@pytest.fixture()
def galaxy(app_client, monkeypatch):  # noqa: F811 -- fixture
    """A stub Galaxy that leaves the first submit queued, with a real-ish cache."""
    app, client = app_client
    service = _stub_service(SERVICE)
    service.cache = FakeCache()
    service.target.base_url = "https://galaxy.example"
    service.submit_kmindex_query = AsyncMock(
        side_effect=ToolRequestPending("aaaaaaaaaaaaaaaa", 25)
    )
    service.check_tool_request = AsyncMock(return_value=None)
    app.dependency_overrides[get_galaxy_service] = lambda: service
    recorded = AsyncMock()
    monkeypatch.setattr(kmindex_booking, "record_submission", recorded)
    service.recorded = recorded
    return service, client


def _submit(client, payload=SUBMISSION_PAYLOAD):
    return client.post("/api/v1/galaxy/kmindex/submit", json=payload)


def _poll(client, tool_request_id="aaaaaaaaaaaaaaaa"):
    return client.get(f"/api/v1/galaxy/kmindex/requests/{tool_request_id}")


def test_a_request_galaxy_is_still_holding_is_handed_back(galaxy):
    service, client = galaxy

    response = _submit(client)

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued"
    assert body["tool_request_id"] == "aaaaaaaaaaaaaaaa"
    # The page gives up at 120 s, so the backend has to answer well before.
    wait = service.submit_kmindex_query.await_args.kwargs["wait"]
    assert wait < 60


def test_the_pending_record_outlasts_a_long_galaxy_stall(galaxy):
    service, client = galaxy

    _submit(client)

    # usegalaxy.org held requests for five and a half hours.
    assert service.cache.ttls
    assert min(service.cache.ttls.values()) >= 12 * 3600


def test_the_pending_record_never_holds_the_credential(galaxy):
    service, client = galaxy
    service.credential = GalaxyCredential(
        kind="user", secret="secret-bearer-token", user_sub="sub-1"
    )

    _submit(client)

    record = json.loads(service.cache.store["kmindex:pending:request:aaaaaaaaaaaaaaaa"])
    assert record["identity"] == "user"
    assert record["user_sub"] == "sub-1"
    assert "secret-bearer-token" not in json.dumps(service.cache.store)


def test_resubmitting_a_queued_search_does_not_queue_it_again(galaxy):
    service, client = galaxy
    _submit(client)

    again = _submit(client)

    assert again.status_code == 202
    assert again.json()["tool_request_id"] == "aaaaaaaaaaaaaaaa"
    assert service.submit_kmindex_query.await_count == 1


def test_resubmitting_once_the_job_exists_returns_the_job(galaxy):
    service, client = galaxy
    _submit(client)
    service.check_tool_request.return_value = "job1"

    again = _submit(client)

    assert again.status_code == 200
    assert again.json()["job_id"] == "job1"
    assert service.submit_kmindex_query.await_count == 1
    service.recorded.assert_awaited_once()
    assert service.recorded.await_args.kwargs["galaxy_job_id"] == "job1"


def test_a_different_search_is_not_attached_to_the_queued_one(galaxy):
    service, client = galaxy
    _submit(client)

    _submit(client, {**SUBMISSION_PAYLOAD, "sequence": "TTTT"})

    assert service.submit_kmindex_query.await_count == 2


def test_resubmitting_after_galaxy_failed_the_request_starts_afresh(galaxy):
    service, client = galaxy
    _submit(client)
    service.check_tool_request.side_effect = GalaxySubmitNotStarted("bad input")
    service.submit_kmindex_query.side_effect = None
    service.submit_kmindex_query.return_value = GalaxyJobResponse(job_id="job2")

    again = _submit(client)

    assert again.status_code == 200
    assert again.json()["job_id"] == "job2"
    assert service.submit_kmindex_query.await_count == 2


def test_resubmitting_when_galaxy_cant_say_does_not_queue_it_again(galaxy):
    service, client = galaxy
    _submit(client)
    service.check_tool_request.side_effect = RuntimeError("galaxy down")

    again = _submit(client)

    assert again.status_code == 202
    assert service.submit_kmindex_query.await_count == 1


def _redis_down(cache):
    # What CacheService does with Redis gone: get, set and delete log and
    # miss; only set_if_absent lets the error through.
    cache.get = AsyncMock(return_value=None)
    cache.set = AsyncMock(return_value=False)
    cache.delete = AsyncMock(return_value=False)
    cache.set_if_absent = AsyncMock(side_effect=RedisError("redis down"))


def test_a_cache_that_wont_write_still_hands_the_request_back(galaxy):
    service, client = galaxy
    _redis_down(service.cache)

    response = _submit(client)

    assert response.status_code == 202
    assert response.json()["tool_request_id"] == "aaaaaaaaaaaaaaaa"


def test_a_job_found_while_redis_is_down_is_handed_back_unbooked(galaxy):
    service, client = galaxy
    _submit(client)
    record = service.cache.store["kmindex:pending:request:aaaaaaaaaaaaaaaa"]
    _redis_down(service.cache)
    service.cache.get = AsyncMock(return_value=json.loads(record))
    service.check_tool_request.return_value = "job1"

    response = _poll(client)

    assert response.json()["job_id"] == "job1"
    # Better a row missing from the stats than the same search counted twice.
    service.recorded.assert_not_awaited()


def test_a_copy_sent_mid_submit_attaches_once_the_first_is_handed_back(galaxy):
    # The second copy's claim lost to the first, which has since come back
    # with a queued request: attach to that rather than refuse.
    service, client = galaxy
    _submit(client)
    search = next(k for k in service.cache.store if ":search:" in k)
    held = service.cache.store[search]
    service.cache.get = AsyncMock(side_effect=[None, json.loads(held)])

    again = _submit(client)

    assert again.status_code == 202
    assert again.json()["tool_request_id"] == "aaaaaaaaaaaaaaaa"
    assert service.submit_kmindex_query.await_count == 1


def test_polling_without_galaxy_configured_is_unavailable(galaxy):
    service, client = galaxy
    service.is_available.return_value = False

    assert _poll(client).status_code == 503
    service.check_tool_request.assert_not_awaited()


def test_polling_a_queued_request_says_so(galaxy):
    service, client = galaxy
    _submit(client)

    response = _poll(client)

    assert response.status_code == 200
    assert response.json()["status"] == "queued"
    assert response.json()["job_id"] is None


def test_polling_finds_the_job_and_records_it_once(galaxy):
    service, client = galaxy
    _submit(client)
    service.check_tool_request.return_value = "job1"

    first = _poll(client)
    second = _poll(client)

    for response in (first, second):
        assert response.status_code == 200
        assert response.json() == {
            "job_id": "job1",
            "status": "submitted",
            "tool_request_id": "aaaaaaaaaaaaaaaa",
        }
    service.recorded.assert_awaited_once()
    kwargs = service.recorded.await_args.kwargs
    assert kwargs["source"] == "native"
    assert kwargs["submission"].indexes == SUBMISSION_PAYLOAD["indexes"]


def test_a_late_job_lands_in_the_signed_in_visitors_account(galaxy, monkeypatch):
    service, client = galaxy
    service.credential = USER
    _submit(client)
    service.check_tool_request.return_value = "job1"
    own = AsyncMock()
    monkeypatch.setattr(kmindex_booking, "record_ownership", own)

    _poll(client)

    own.assert_awaited_once()
    assert own.await_args.kwargs["user_sub"] == "sub-1"
    assert own.await_args.kwargs["galaxy_job_id"] == "job1"
    credential = service.recorded.await_args.kwargs["credential"]
    assert credential.kind == "user"
    assert credential.user_sub == "sub-1"


def test_a_resubmit_attaching_to_the_job_takes_the_search_off_hold(galaxy):
    # Once the job exists the page follows the job; the same search sent
    # after that is a new search, as it always was.
    service, client = galaxy
    _submit(client)
    service.check_tool_request.return_value = "job1"
    _poll(client)
    service.submit_kmindex_query.side_effect = None
    service.submit_kmindex_query.return_value = GalaxyJobResponse(job_id="job2")

    again = _submit(client)

    assert again.json()["job_id"] == "job2"


def test_polling_a_request_galaxy_failed_is_an_error_to_stop_on(galaxy):
    service, client = galaxy
    _submit(client)
    service.check_tool_request.side_effect = GalaxySubmitNotStarted("bad input")

    response = _poll(client)

    assert response.status_code == 422
    # Nothing is running, so the same search sent again goes to Galaxy.
    assert not service.cache.store


def test_polling_a_request_galaxy_has_no_record_of_is_not_found(galaxy):
    service, client = galaxy
    service.check_tool_request.side_effect = ToolRequestNotFound("nope")

    response = _poll(client)

    # The page stops for good on this 404, so it has to be this route's and
    # not FastAPI's for a path it doesn't know.
    assert response.status_code == 404
    assert response.json()["detail"] == "Galaxy has no such queued search"
    service.check_tool_request.assert_awaited_once()


def test_polling_when_galaxy_cant_answer_is_worth_trying_again(galaxy):
    service, client = galaxy
    service.check_tool_request.side_effect = RuntimeError("galaxy down")

    assert _poll(client).status_code == 502


def test_a_short_request_id_is_read_on_the_primary_galaxy(galaxy):
    # Tool request ids are 16 characters, the length prod reads as a legacy
    # job id and sends to the old Galaxy.
    service, client = galaxy

    _poll(client, "0123456789abcdef")

    service.check_tool_request.assert_awaited_once_with("0123456789abcdef")
    service.for_job.assert_not_called()


def test_a_malformed_request_id_is_refused(galaxy):
    _service, client = galaxy

    assert _poll(client, "not-an-id").status_code == 422


def test_someone_elses_identical_search_is_not_attached_to_yours(galaxy):
    service, client = galaxy
    _submit(client)
    service.credential = USER

    _submit(client)

    assert service.submit_kmindex_query.await_count == 2


def test_a_submit_galaxy_never_accepted_is_still_a_failure(galaxy):
    service, client = galaxy
    service.submit_kmindex_query.side_effect = RuntimeError("boom")

    assert _submit(client).status_code == 500
    assert not any("search" in key for key in service.cache.store)


def test_resubmitting_a_request_galaxy_no_longer_has_starts_afresh(galaxy):
    service, client = galaxy
    _submit(client)
    service.check_tool_request.side_effect = ToolRequestNotFound("gone")
    service.submit_kmindex_query.side_effect = None
    service.submit_kmindex_query.return_value = GalaxyJobResponse(job_id="job2")

    again = _submit(client)

    assert again.status_code == 200
    assert again.json()["job_id"] == "job2"


def test_a_signed_in_search_polled_without_that_session_keeps_waiting(galaxy):
    # The session lapsed, so this poll runs on the service key, which couldn't
    # follow the sender's job once Galaxy makes it. Signing in picks it up.
    service, client = galaxy
    service.credential = USER
    _submit(client)
    service.credential = SERVICE

    response = _poll(client)

    assert response.status_code == 403
    assert "Sign in" in response.json()["detail"]
    service.check_tool_request.assert_not_awaited()
    service.credential = USER
    assert _poll(client).status_code == 200


def test_a_signed_in_search_polled_by_its_sender_asks_galaxy(galaxy):
    service, client = galaxy
    service.credential = USER
    _submit(client)

    assert _poll(client).status_code == 200
    service.check_tool_request.assert_awaited_once()


def test_the_same_search_sent_while_the_first_is_still_going_isnt_sent_twice(
    galaxy,
):
    # A second tab, or a reload mid-submit: the first is still inside its
    # wait, so nothing has been handed back to attach to yet.
    service, client = galaxy
    mid_submit = {}

    async def galaxy_still_answering(submission, wait):
        mid_submit.update(
            store=dict(service.cache.store), ttls=dict(service.cache.ttls)
        )
        return GalaxyJobResponse(job_id="job1")

    service.submit_kmindex_query.side_effect = galaxy_still_answering

    assert _submit(client).status_code == 200
    # The claim goes once the job is there, as for any search that started
    # on time.
    assert not service.cache.store
    # And a claim a crashed worker leaves behind doesn't lock the search out.
    assert mid_submit["ttls"] and max(mid_submit["ttls"].values()) <= 300

    service.cache.store.update(mid_submit["store"])
    again = _submit(client)

    assert again.status_code == 409
    assert service.submit_kmindex_query.await_count == 1


@pytest.mark.parametrize(
    "old_request_answer",
    [lambda: "job1", lambda: (_ for _ in ()).throw(GalaxySubmitNotStarted("bad"))],
    ids=["found", "failed"],
)
def test_a_stale_tab_polling_an_old_request_leaves_the_newer_one_held(
    galaxy, old_request_answer
):
    # The old request's record lives on for a day after its search key was
    # let go, and the same search may be held again under a new request.
    service, client = galaxy
    _submit(client)
    service.check_tool_request.return_value = "job1"
    _poll(client)
    service.submit_kmindex_query.side_effect = ToolRequestPending(
        "bbbbbbbbbbbbbbbb", 25
    )
    _submit(client)

    async def answer(tool_request_id):
        if tool_request_id == "aaaaaaaaaaaaaaaa":
            return old_request_answer()
        return None

    service.check_tool_request.side_effect = answer
    _poll(client, "aaaaaaaaaaaaaaaa")
    again = _submit(client)

    assert again.status_code == 202
    assert again.json()["tool_request_id"] == "bbbbbbbbbbbbbbbb"
    assert service.submit_kmindex_query.await_count == 2


def test_a_kept_search_that_no_longer_reads_still_hands_back_its_job(galaxy):
    # Say a deploy inside the record's day tightened the submission model.
    service, client = galaxy
    _submit(client)
    key = "kmindex:pending:request:aaaaaaaaaaaaaaaa"
    record = json.loads(service.cache.store[key])
    service.cache.store[key] = json.dumps({**record, "submission": {}})
    service.check_tool_request.return_value = "job1"

    response = _poll(client)

    assert response.status_code == 200
    assert response.json()["job_id"] == "job1"
    service.recorded.assert_not_awaited()


def test_a_poll_whose_record_is_gone_still_hands_back_the_job(galaxy, caplog):
    # Redis lost the record during a long wait, or it outlived its day.
    service, client = galaxy
    service.check_tool_request.return_value = "job1"

    with caplog.at_level("WARNING"):
        response = _poll(client)

    assert response.status_code == 200
    assert response.json()["job_id"] == "job1"
    service.recorded.assert_not_awaited()
    # Otherwise a search that never reaches the stats leaves no trace.
    assert "aaaaaaaaaaaaaaaa" in caplog.text


def test_a_held_search_is_booked_as_its_sender_not_its_poller(galaxy, monkeypatch):
    # Galaxy shows a tool request to any credential, so an anonymous search
    # can be polled by a visitor who has since signed in. It stays theirs as
    # sent: anonymous, and out of the account they signed in to.
    service, client = galaxy
    _submit(client)
    service.credential = USER
    service.check_tool_request.return_value = "job1"
    own = AsyncMock()
    monkeypatch.setattr(kmindex_booking, "record_ownership", own)

    assert _poll(client).json()["job_id"] == "job1"

    own.assert_not_awaited()
    credential = service.recorded.await_args.kwargs["credential"]
    assert credential.kind == "service"
    assert credential.user_sub is None


@pytest.mark.parametrize(
    "gone",
    [ToolRequestNotFound("gone"), GalaxySubmitNotStarted("bad input")],
    ids=["not-found", "failed"],
)
def test_a_dead_hold_whose_record_was_evicted_still_lets_the_search_go_again(
    galaxy, gone
):
    # Redis evicted the request's record but not its search's hold, so the
    # hold is the only place that knows which search to let go.
    service, client = galaxy
    _submit(client)
    del service.cache.store["kmindex:pending:request:aaaaaaaaaaaaaaaa"]
    service.check_tool_request.side_effect = gone
    service.submit_kmindex_query.side_effect = None
    service.submit_kmindex_query.return_value = GalaxyJobResponse(job_id="job2")

    again = _submit(client)

    assert again.status_code == 200
    assert again.json()["job_id"] == "job2"
