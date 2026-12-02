"""Telling "Galaxy is down" apart from Galaxy saying no."""

from unittest.mock import MagicMock

import pytest
import requests
from bioblend import ConnectionError as BioblendConnectionError
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError

from app.core.config import get_settings
from app.services import galaxy_service
from app.services.galaxy_service import (
    GalaxySubmitNotStarted,
    ToolRequestUnconfirmed,
    galaxy_never_got_it,
    is_galaxy_outage,
)

GALAXY_404 = '{"err_msg": "Object not found", "err_code": 404001}'
GALAXY_400 = '{"err_msg": "Invalid tool state", "err_code": 400008}'


def _bioblend(status, body=""):
    return BioblendConnectionError("failed", body=body, status_code=status)


def _wrapped(inner, *outers):
    """inner raised and re-raised through each outer, innermost first."""
    error = inner
    for outer in outers:
        try:
            raise outer from error
        except type(outer) as e:
            error = e
    return error


def _html_200():
    """What reading a maintenance page that answers 200 as JSON raises."""
    page = requests.models.Response()
    page.status_code = 200
    page._content = b"<html>Down for maintenance</html>"
    try:
        page.json()
    except requests.exceptions.JSONDecodeError as e:
        return e


@pytest.mark.parametrize(
    "error, outage",
    [
        # Nothing answered: the VM is off, or the network is.
        (requests.exceptions.ConnectTimeout("timed out"), True),
        (requests.exceptions.ConnectionError("refused"), True),
        (requests.exceptions.ReadTimeout("silent socket"), True),
        # Something answered, but not Galaxy.
        (_bioblend(502, "<html>Bad Gateway</html>"), True),
        (_bioblend(503, "<html>Maintenance</html>"), True),
        (_bioblend(504, ""), True),
        (_bioblend(500, '{"err_msg": "boom", "err_code": 0}'), True),
        (_bioblend(404, "<html>Not Found</html>"), True),
        (_bioblend(403, "<html>Forbidden by WAF</html>"), True),
        (_bioblend(None, "not json"), True),
        # A history lookup that got a 200 page Galaxy didn't write.
        (_wrapped(_html_200(), GalaxySubmitNotStarted("lookup failed")), True),
        # Galaxy's own answers: nothing to wait for.
        (_bioblend(400, GALAXY_400), False),
        (_bioblend(404, GALAXY_404), False),
        (_bioblend(401, '{"err_msg": "bad key", "err_code": 401001}'), False),
        (_bioblend(403, '{"err_msg": "no", "err_code": 403001}'), False),
        (_bioblend(429, "slow down"), False),
        (ValueError("our own bug"), False),
    ],
)
def test_bare_errors(error, outage):
    assert is_galaxy_outage(error) is outage


@pytest.mark.parametrize(
    "error, outage",
    [
        # A tool request POST that never connected, as submit_kmindex_query
        # raises it.
        (
            _wrapped(
                requests.exceptions.ConnectTimeout("timed out"),
                ToolRequestUnconfirmed("timed out"),
                Exception("kmindex query submission failed"),
            ),
            True,
        ),
        # The shared history lookup failing first.
        (
            _wrapped(
                _bioblend(502, "<html>Bad Gateway</html>"),
                GalaxySubmitNotStarted("submission failed"),
            ),
            True,
        ),
        # Galaxy refused the search.
        (
            _wrapped(
                _bioblend(400, GALAXY_400),
                GalaxySubmitNotStarted("submission failed"),
            ),
            False,
        ),
        # Galaxy failed the tool request itself.
        (GalaxySubmitNotStarted("Galaxy failed the request"), False),
        # An answer Galaxy sent but we couldn't read.
        (ToolRequestUnconfirmed("No tool request id in {}"), True),
    ],
)
def test_errors_as_the_submit_path_raises_them(error, outage):
    assert is_galaxy_outage(error) is outage


def _requests_error(cls, reason):
    """A requests error shaped the way requests raises it over urllib3."""
    return cls(MaxRetryError(None, "/api/jobs", reason=reason))


_REFUSED = _requests_error(
    requests.exceptions.ConnectionError, NewConnectionError(None, "refused")
)


def _unconfirmed(inner):
    """inner, as submit_kmindex_query raises it from the tool request POST."""
    return _wrapped(
        inner, ToolRequestUnconfirmed("lost"), Exception("submission failed")
    )


@pytest.mark.parametrize(
    "error, never_got_it",
    [
        # No connection opened, so the POST never left.
        (_unconfirmed(requests.exceptions.ConnectTimeout("timed out")), True),
        (_unconfirmed(_REFUSED), True),
        # Failed before the tool request was sent.
        (
            _wrapped(
                _bioblend(502, "<html>Bad Gateway</html>"),
                GalaxySubmitNotStarted("submission failed"),
            ),
            True,
        ),
        # The POST went out; Galaxy may have queued it.
        (_unconfirmed(requests.exceptions.ReadTimeout("silent")), False),
        (
            _unconfirmed(requests.exceptions.ConnectionError(ProtocolError("aborted"))),
            False,
        ),
        (_unconfirmed(_bioblend(504, "")), False),
        (_unconfirmed(_bioblend(502, "<html>Bad Gateway</html>")), False),
    ],
)
def test_galaxy_never_got_it(error, never_got_it):
    assert galaxy_never_got_it(error) is never_got_it


def test_a_down_galaxy_costs_the_connect_timeout_not_the_read_timeout():
    connect, read = galaxy_service.GALAXY_REQUEST_TIMEOUT
    assert connect == galaxy_service.GALAXY_CONNECT_TIMEOUT <= 5
    assert read == 30


@pytest.fixture()
def service(monkeypatch):
    monkeypatch.setenv("GALAXY_API_KEY", "test-key")

    get_settings.cache_clear()
    svc = galaxy_service.GalaxyService(MagicMock())
    svc.gi = MagicMock()
    svc.gi.url = "https://galaxy.example/api"
    yield svc
    get_settings.cache_clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer, reachable",
    [
        ((200, b'{"version_major": "25.1", "version_minor": "0"}'), True),
        ((502, b"<html>Bad Gateway</html>"), False),
        # A maintenance page that answers 200 isn't Galaxy back.
        ((200, b"<html>Down for maintenance</html>"), False),
        ((200, b'"ok"'), False),
        (requests.exceptions.ConnectTimeout("timed out"), False),
    ],
)
async def test_is_reachable_probes_the_version(service, answer, reachable):
    if isinstance(answer, Exception):
        service.gi.make_get_request.side_effect = answer
    else:
        page = requests.models.Response()
        page.status_code, page._content = answer
        service.gi.make_get_request.return_value = page

    assert await service.is_reachable() is reachable
    service.gi.make_get_request.assert_called_once_with(
        "https://galaxy.example/api/version"
    )


@pytest.mark.asyncio
async def test_a_bug_in_the_probe_raises_rather_than_reading_as_down(service):
    # "Galaxy is down" stops every held send, booking and email, so only a
    # transport or parsing failure may mean it.
    service.gi.make_get_request.side_effect = AttributeError("make_get_request")

    with pytest.raises(AttributeError):
        await service.is_reachable()
