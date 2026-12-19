import pytest
import requests
from catalog_build.load import ncbi_api


def replies(*statuses):
    """A request that answers with each status in turn, counting its calls."""
    calls = []

    def request():
        response = requests.Response()
        response.status_code = statuses[len(calls)]
        calls.append(response.status_code)
        return response

    return request, calls


@pytest.fixture
def waits(monkeypatch):
    waited = []
    monkeypatch.setattr(ncbi_api.time, "sleep", waited.append)
    return waited


def test_a_rate_limit_is_retried(waits):
    request, calls = replies(429, 200)
    assert ncbi_api.rate_limit_handler(request).status_code == 200
    assert calls == [429, 200]
    assert waits == [2]


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_a_server_error_fails_at_once_by_default(status, waits):
    # post_ncbi_request answers it by halving its batch.
    request, calls = replies(status, 200)
    with pytest.raises(requests.HTTPError):
        ncbi_api.rate_limit_handler(request)
    assert calls == [status]


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_a_busy_server_is_retried_when_asked(status, waits):
    request, calls = replies(status, 200)
    response = ncbi_api.rate_limit_handler(request, retry_statuses=ncbi_api.SERVER_BUSY)
    assert response.status_code == 200
    assert calls == [status, 200]
    assert waits == [2]


def test_a_busy_server_every_time_still_fails(waits):
    request, calls = replies(*[502] * 6)
    with pytest.raises(requests.HTTPError, match="502"):
        ncbi_api.rate_limit_handler(request, retry_statuses=ncbi_api.SERVER_BUSY)
    assert len(calls) == 6
    assert waits == [2, 4, 8, 16, 32]


@pytest.mark.parametrize("status", [400, 404])
def test_a_reply_that_says_the_request_is_wrong_fails_at_once(status, waits):
    request, calls = replies(status, 200)
    with pytest.raises(requests.HTTPError):
        ncbi_api.rate_limit_handler(request, retry_statuses=ncbi_api.SERVER_BUSY)
    assert calls == [status]
    assert waits == []
