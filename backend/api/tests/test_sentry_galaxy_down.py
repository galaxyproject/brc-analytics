"""A Galaxy outage answers 503 with Retry-After on purpose. Sentry's FastAPI
integration reports every 5xx HTTPException, so without a filter each of
those answers became an issue of its own; other 5xx answers still must."""

import sys

import pytest
import sentry_sdk
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.v1 import galaxy as galaxy_routes
from app.core.errors import GalaxyDownHTTPException
from app.core.sentry import before_send
from app.services import logan_jobs
from tests.test_kmindex_hold_submit import _down
from tests.test_mcp_sentry_noise import sentry_events  # noqa: F401


def _hint(exc: BaseException) -> dict:
    try:
        raise exc
    except BaseException:
        return {"exc_info": sys.exc_info()}


def _event() -> dict:
    return {"exception": {"values": [{"type": "HTTPException", "value": "x"}]}}


def test_a_galaxy_down_503_is_dropped():
    down = GalaxyDownHTTPException(
        status_code=503, detail="Galaxy isn't answering", headers={"Retry-After": "1"}
    )

    assert before_send(_event(), _hint(down)) is None


@pytest.mark.parametrize(
    "error",
    [
        HTTPException(
            status_code=503,
            detail="Could not reserve the Idempotency-Key; try again shortly",
        ),
        HTTPException(status_code=503, detail="Galaxy service is not available"),
        HTTPException(status_code=502, detail="Failed to get job status"),
        HTTPException(status_code=500, detail="Failed to submit kmindex query"),
    ],
    ids=["idempotency", "not-configured", "502", "500"],
)
def test_other_server_errors_still_reach_sentry(error):
    assert before_send(_event(), _hint(error)) is not None


def test_through_the_fastapi_integration_only_the_plain_503_is_sent(
    sentry_events,  # noqa: F811
):
    app = FastAPI()

    @app.get("/down")
    def down():
        raise GalaxyDownHTTPException(status_code=503, detail="down")

    @app.get("/plain")
    def plain():
        raise HTTPException(status_code=503, detail="plain")

    client = TestClient(app)
    assert client.get("/down").status_code == 503
    assert client.get("/plain").status_code == 503
    sentry_sdk.flush()

    assert [e["exception"]["values"][-1]["value"] for e in sentry_events] == ["plain"]


def test_the_partner_and_mcp_outage_503_is_marked():
    down = logan_jobs.galaxy_down(_down())

    assert isinstance(down, GalaxyDownHTTPException)
    assert down.status_code == 503
    assert down.headers["Retry-After"]


def test_the_queue_outage_503_is_marked():
    down = galaxy_routes._queue_unreadable(Exception("timed out"))

    assert isinstance(down, GalaxyDownHTTPException)
    assert down.status_code == 503


def test_the_native_submit_outage_503_is_marked():
    down = galaxy_routes._galaxy_down()

    assert isinstance(down, GalaxyDownHTTPException)
    assert down.status_code == 503


def test_the_status_outage_503_is_marked():
    down = galaxy_routes.status_unreadable("0123456789abcdef", Exception("timed out"))

    assert isinstance(down, GalaxyDownHTTPException)
    assert down.status_code == 503
