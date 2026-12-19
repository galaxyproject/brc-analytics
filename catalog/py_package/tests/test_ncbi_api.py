from types import SimpleNamespace

import pytest
import requests
from catalog_build.load import ncbi_api


def replies(*statuses):
    """A request that answers with each status in turn, counting its calls."""
    calls = []

    def raise_for_status(status):
        if status >= 400:
            raise requests.HTTPError(f"{status} from NCBI")

    def request():
        status = statuses[len(calls)]
        calls.append(status)
        return SimpleNamespace(
            status_code=status,
            headers={},
            raise_for_status=lambda: raise_for_status(status),
        )

    return request, calls


@pytest.fixture
def waits(monkeypatch):
    waited = []
    monkeypatch.setattr(ncbi_api.time, "sleep", waited.append)
    return waited


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_a_reply_that_says_ask_later_is_retried(status, waits):
    request, calls = replies(status, 200)
    assert ncbi_api.rate_limit_handler(request).status_code == 200
    assert calls == [status, 200]
    assert waits == [2]


def test_a_reply_that_says_ask_later_every_time_still_fails(waits):
    request, calls = replies(*[502] * 6)
    with pytest.raises(requests.HTTPError, match="502"):
        ncbi_api.rate_limit_handler(request)
    assert len(calls) == 6
    assert waits == [2, 4, 8, 16, 32]


@pytest.mark.parametrize("status", [400, 404])
def test_a_reply_that_says_the_request_is_wrong_fails_at_once(status, waits):
    request, calls = replies(status, 200)
    with pytest.raises(requests.HTTPError):
        ncbi_api.rate_limit_handler(request)
    assert calls == [status]
    assert waits == []
