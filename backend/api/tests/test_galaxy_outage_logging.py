"""A Galaxy outage is expected, so it's logged as a warning: the logging
integration turns every error record into a Sentry event, and one outage used
to land as several issues per attempt. Failures that are ours, or that may
have left a search running, still log as errors."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests
from fastapi import HTTPException

from app.api.v1 import galaxy as galaxy_routes
from app.api.v1 import partner as partner_module
from app.core import dependencies
from app.core.galaxy_credential import GalaxyCredential
from app.services import logan_jobs
from app.services.galaxy_service import (
    GalaxyService,
    GalaxySubmitNotStarted,
    outage_cause,
)
from tests.test_galaxy_credential import _known_indexes, _submission  # noqa: F401
from tests.test_galaxy_outage import _bioblend, _wrapped
from tests.test_galaxy_submit_ownership import app_client  # noqa: F401
from tests.test_kmindex_hold_submit import _down
from tests.test_kmindex_submit_pending import galaxy  # noqa: F401
from tests.test_partner_api import (  # noqa: F401
    BASE,
    HEADERS,
    JOB_ID,
    PAYLOAD,
    _maybe_received_error,
    partner_env,
)

STATUS_PATH = f"/api/v1/galaxy/jobs/{JOB_ID}/status"
DETAILS_PATH = f"/api/v1/galaxy/jobs/{JOB_ID}"


def _levels(caplog, logger_name):
    return [r.levelno for r in caplog.records if r.name == logger_name]


class TestServiceSubmit:
    def _service(self):
        with patch("app.services.galaxy_service.GalaxyInstance"):
            return GalaxyService(
                MagicMock(), credential=GalaxyCredential(kind="service", secret="k")
            )

    @pytest.mark.asyncio
    async def test_galaxy_not_answering_is_a_warning(self, caplog):
        svc = self._service()
        svc._get_or_create_shared_history = AsyncMock(
            side_effect=requests.exceptions.ConnectTimeout("timed out")
        )

        with caplog.at_level(logging.WARNING, logger="app.services.galaxy_service"):
            with pytest.raises(GalaxySubmitNotStarted):
                await svc.submit_kmindex_query(_submission())

        levels = _levels(caplog, "app.services.galaxy_service")
        assert logging.WARNING in levels
        assert logging.ERROR not in levels

    @pytest.mark.asyncio
    async def test_any_other_failure_is_still_an_error(self, caplog):
        svc = self._service()
        svc._get_or_create_shared_history = AsyncMock(side_effect=RuntimeError("boom"))

        with caplog.at_level(logging.WARNING, logger="app.services.galaxy_service"):
            with pytest.raises(GalaxySubmitNotStarted):
                await svc.submit_kmindex_query(_submission())

        assert logging.ERROR in _levels(caplog, "app.services.galaxy_service")


class TestPartnerSubmit:
    @pytest.mark.parametrize(
        "failure, status, level",
        [
            (_down(), 503, logging.WARNING),
            (GalaxySubmitNotStarted("history lookup failed"), 502, logging.ERROR),
            # It connected, so Galaxy may have the search after all.
            (_maybe_received_error(), 502, logging.ERROR),
        ],
        ids=["outage", "not-started", "ambiguous"],
    )
    def test_only_an_outage_is_a_warning(
        self,
        partner_env,  # noqa: F811
        caplog,
        failure,
        status,
        level,
    ):
        client, galaxy, _ = partner_env
        galaxy.submit_kmindex_query.side_effect = failure

        with caplog.at_level(logging.WARNING, logger=logan_jobs.logger.name):
            response = client.post(f"{BASE}/jobs", json=PAYLOAD, headers=HEADERS)

        assert response.status_code == status
        assert _levels(caplog, logan_jobs.logger.name) == [level]


class TestAnonymousSubmit:
    @pytest.mark.parametrize(
        "failure, status, level",
        [
            (_down(), 503, logging.WARNING),
            (GalaxySubmitNotStarted("history lookup failed"), 502, logging.ERROR),
            (_maybe_received_error(), 502, logging.ERROR),
        ],
        ids=["outage", "not-started", "ambiguous"],
    )
    @pytest.mark.asyncio
    async def test_only_an_outage_is_a_warning(
        self, monkeypatch, caplog, failure, status, level
    ):
        limiter = MagicMock()
        limiter.check = AsyncMock(return_value={})
        monkeypatch.setattr(
            dependencies, "get_submit_rate_limiter", MagicMock(return_value=limiter)
        )
        galaxy = MagicMock()
        galaxy.is_available.return_value = True
        galaxy.submit_kmindex_query = AsyncMock(side_effect=failure)

        with caplog.at_level(logging.WARNING, logger=logan_jobs.logger.name):
            with pytest.raises(HTTPException) as raised:
                await logan_jobs.submit_anonymous_job(
                    MagicMock(), _submission(), galaxy
                )

        assert raised.value.status_code == status
        assert _levels(caplog, logan_jobs.logger.name) == [level]


# What GalaxyService.get_job_status raises when usegalaxy.org stops answering.
def _status_timeout():
    return _wrapped(
        requests.exceptions.ReadTimeout("read timed out"),
        Exception("Failed to get job status using BioBLEND: read timed out"),
    )


def _status_refused():
    return _wrapped(
        _bioblend(429, "slow down"),
        Exception("Failed to get job status using BioBLEND: 429"),
    )


class TestServiceStatusRead:
    def _service(self):
        with patch("app.services.galaxy_service.GalaxyInstance"):
            svc = GalaxyService(
                MagicMock(), credential=GalaxyCredential(kind="service", secret="k")
            )
        svc.cache.make_key = MagicMock(return_value="k")
        svc.cache.get = AsyncMock(return_value=None)
        return svc

    @pytest.mark.parametrize(
        "failure, level",
        [
            (requests.exceptions.ReadTimeout("read timed out"), logging.WARNING),
            (requests.exceptions.ConnectTimeout("timed out"), logging.WARNING),
            (_bioblend(429, "slow down"), logging.ERROR),
        ],
        ids=["read-timeout", "connect-timeout", "refused"],
    )
    @pytest.mark.asyncio
    async def test_only_galaxy_not_answering_is_a_warning(self, caplog, failure, level):
        svc = self._service()
        svc.gi.jobs.show_job = MagicMock(side_effect=failure)

        with caplog.at_level(logging.WARNING, logger="app.services.galaxy_service"):
            with pytest.raises(Exception, match="Failed to get job status"):
                await svc.get_job_status("0123456789abcdef")

        assert _levels(caplog, "app.services.galaxy_service") == [level]


class TestNativeStatusRoutes:
    def _client(self, app_client, failure):  # noqa: F811
        from app.api.v1.galaxy import get_galaxy_service

        app, client = app_client
        service = MagicMock()
        service.for_job.return_value = service
        service.is_available.return_value = True
        service.get_job_status = AsyncMock(side_effect=failure)
        app.dependency_overrides[get_galaxy_service] = lambda: service
        return client

    @pytest.mark.parametrize("path", [STATUS_PATH, DETAILS_PATH])
    def test_galaxy_not_answering_is_a_503_to_retry(
        self,
        app_client,  # noqa: F811
        caplog,
        path,
    ):
        client = self._client(app_client, _status_timeout())

        with caplog.at_level(logging.WARNING, logger=galaxy_routes.logger.name):
            response = client.get(path)

        assert response.status_code == 503
        assert int(response.headers["Retry-After"]) > 0
        assert "status can't be read" in response.json()["detail"]
        assert _levels(caplog, galaxy_routes.logger.name) == [logging.WARNING]

    @pytest.mark.parametrize("path", [STATUS_PATH, DETAILS_PATH])
    def test_any_other_failure_is_still_an_error(
        self,
        app_client,  # noqa: F811
        caplog,
        path,
    ):
        client = self._client(app_client, _status_refused())

        with caplog.at_level(logging.WARNING, logger=galaxy_routes.logger.name):
            response = client.get(path)

        assert response.status_code == 500
        assert _levels(caplog, galaxy_routes.logger.name) == [logging.ERROR]


class TestQueuedRequestPoll:
    def test_galaxy_not_answering_is_a_503_to_retry(
        self,
        galaxy,  # noqa: F811
        caplog,
    ):
        service, client = galaxy
        service.check_tool_request.side_effect = _wrapped(
            requests.exceptions.ConnectTimeout("timed out"), Exception("no answer")
        )

        with caplog.at_level(logging.WARNING, logger=galaxy_routes.logger.name):
            response = client.get("/api/v1/galaxy/kmindex/requests/aaaaaaaaaaaaaaaa")

        assert response.status_code == 503
        assert int(response.headers["Retry-After"]) > 0
        assert _levels(caplog, galaxy_routes.logger.name) == [logging.WARNING]


class TestPartnerStatus:
    def test_galaxy_not_answering_is_a_503_to_retry(
        self,
        partner_env,  # noqa: F811
        caplog,
    ):
        client, galaxy, _ = partner_env
        galaxy.get_job_status = AsyncMock(side_effect=_status_timeout())

        with caplog.at_level(logging.WARNING):
            response = client.get(f"{BASE}/jobs/{JOB_ID}", headers=HEADERS)

        assert response.status_code == 503
        assert int(response.headers["Retry-After"]) > 0
        assert "status can't be read" in response.json()["detail"]
        # Logged by the shared helper in the native router.
        assert _levels(caplog, galaxy_routes.logger.name) == [logging.WARNING]
        assert _levels(caplog, partner_module.logger.name) == []

    def test_any_other_failure_is_still_a_502(
        self,
        partner_env,  # noqa: F811
    ):
        client, galaxy, _ = partner_env
        galaxy.get_job_status = AsyncMock(side_effect=_status_refused())

        response = client.get(f"{BASE}/jobs/{JOB_ID}", headers=HEADERS)

        assert response.status_code == 502


# What a proxy in front of a down Galaxy answers with; it reaches the error as
# its body, and an outage logs a warning on every poll.
PROXY_PAGE = "<html><body>usegalaxy.org is down for maintenance</body></html>"


def _proxy_502():
    return _bioblend(502, PROXY_PAGE)


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


class TestOutageWarningsNameTheCauseOnly:
    def test_the_innermost_cause_and_its_status(self):
        wrapped = _wrapped(_proxy_502(), Exception(f"wrapper: {PROXY_PAGE}"))

        assert outage_cause(wrapped) == "ConnectionError (HTTP 502)"
        assert outage_cause(_down()) == "ConnectTimeout"

    @pytest.mark.asyncio
    async def test_service_submit(self, caplog):
        svc = TestServiceSubmit()._service()
        svc._get_or_create_shared_history = AsyncMock(side_effect=_proxy_502())

        with caplog.at_level(logging.WARNING, logger="app.services.galaxy_service"):
            with pytest.raises(GalaxySubmitNotStarted):
                await svc.submit_kmindex_query(_submission())

        assert _warnings(caplog)
        assert not any("maintenance" in m for m in _warnings(caplog))

    @pytest.mark.asyncio
    async def test_service_status_read(self, caplog):
        svc = TestServiceStatusRead()._service()
        svc.gi.jobs.show_job = MagicMock(side_effect=_proxy_502())

        with caplog.at_level(logging.WARNING, logger="app.services.galaxy_service"):
            with pytest.raises(Exception, match="Failed to get job status"):
                await svc.get_job_status("0123456789abcdef")

        assert _warnings(caplog)
        assert not any("maintenance" in m for m in _warnings(caplog))

    def test_status_route(self, app_client, caplog):  # noqa: F811
        failure = _wrapped(
            _proxy_502(),
            Exception(f"Failed to get job status using BioBLEND: {PROXY_PAGE}"),
        )
        client = TestNativeStatusRoutes()._client(app_client, failure)

        with caplog.at_level(logging.WARNING, logger=galaxy_routes.logger.name):
            assert client.get(STATUS_PATH).status_code == 503

        assert _warnings(caplog)
        assert not any("maintenance" in m for m in _warnings(caplog))

    def test_partner_submit(self, partner_env, caplog):  # noqa: F811
        client, galaxy, _ = partner_env
        galaxy.submit_kmindex_query.side_effect = _wrapped(
            _proxy_502(), GalaxySubmitNotStarted(f"history lookup: {PROXY_PAGE}")
        )

        with caplog.at_level(logging.WARNING, logger=logan_jobs.logger.name):
            response = client.post(f"{BASE}/jobs", json=PAYLOAD, headers=HEADERS)

        assert response.status_code == 503
        assert _warnings(caplog)
        assert not any("maintenance" in m for m in _warnings(caplog))
