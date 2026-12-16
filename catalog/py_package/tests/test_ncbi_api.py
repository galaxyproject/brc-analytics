from types import SimpleNamespace

import pytest
from catalog_build.load import ncbi_api
from catalog_build.load.ncbi_api import fetch_genome_reports


def report(accession, **fields):
    return {"accession": accession, **fields}


@pytest.fixture
def ncbi(monkeypatch):
    """NCBI answering the dataset report queries it's sent with the pages
    `answer` makes from each query's body."""
    state = SimpleNamespace(bodies=[], answer=None)

    def post(url, json, timeout):
        assert url == ncbi_api.DATASET_REPORT_URL
        assert timeout == ncbi_api.TIMEOUT
        state.bodies.append(json)
        page = state.answer(json)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: page)

    monkeypatch.setattr(ncbi_api.session, "post", post)
    return state


def one_page(body):
    reports = [report(accession) for accession in body["accessions"]]
    return {"reports": reports, "total_count": len(reports)}


def test_accessions_are_requested_in_batches(ncbi, monkeypatch):
    monkeypatch.setattr(ncbi_api, "BATCH_SIZE", 2)
    ncbi.answer = one_page
    accessions = ["GCA_1.1", "GCA_2.1", "GCA_3.1", "GCA_4.1", "GCA_5.1"]

    reports = list(fetch_genome_reports(accessions))

    assert [r["accession"] for r in reports] == accessions
    assert [b["accessions"] for b in ncbi.bodies] == [
        ["GCA_1.1", "GCA_2.1"],
        ["GCA_3.1", "GCA_4.1"],
        ["GCA_5.1"],
    ]
    for body in ncbi.bodies:
        assert body["filters"] == {"assembly_version": "all_assemblies"}
        assert body["page_size"] == 2


def paged(page_size, *, token_after_last=False):
    """Pages of `page_size` reports, as NCBI gives them: with a token after
    each page but the last, and, when the last page is full, after it too."""

    def answer(body):
        accessions = body["accessions"]
        start = int(body.get("page_token", 0))
        page = accessions[start : start + page_size]
        result = {"total_count": len(accessions)}
        if page:
            result["reports"] = [report(accession) for accession in page]
        end = start + page_size
        if end < len(accessions) or (token_after_last and page):
            result["next_page_token"] = str(end)
        return result

    return answer


def test_pages_are_followed(ncbi):
    ncbi.answer = paged(2)

    reports = list(fetch_genome_reports(["GCA_1.1", "GCA_2.1", "GCA_3.1"]))

    assert [r["accession"] for r in reports] == ["GCA_1.1", "GCA_2.1", "GCA_3.1"]
    assert [b.get("page_token") for b in ncbi.bodies] == [None, "2"]


def test_a_token_after_the_last_page_isnt_followed(ncbi):
    # NCBI gives a token after a last page that is full; the page it leads to
    # has a total_count but no reports.
    ncbi.answer = paged(2, token_after_last=True)

    reports = list(fetch_genome_reports(["GCA_1.1", "GCA_2.1"]))

    assert [r["accession"] for r in reports] == ["GCA_1.1", "GCA_2.1"]
    assert len(ncbi.bodies) == 1


def test_a_page_without_reports_ends_the_batch(ncbi, capsys):
    # As if NCBI counted more reports than it gives.
    def answer(body):
        if "page_token" in body:
            return {"total_count": 3}
        return {
            "reports": [report("GCA_1.1")],
            "total_count": 3,
            "next_page_token": "x",
        }

    ncbi.answer = answer

    reports = list(fetch_genome_reports(["GCA_1.1", "GCA_2.1", "GCA_3.1"]))

    assert [r["accession"] for r in reports] == ["GCA_1.1"]
    assert len(ncbi.bodies) == 2
    assert "counted 3 reports, but gave 1" in capsys.readouterr().out


def test_accessions_ncbi_has_no_reports_for_are_left_out(ncbi):
    # NCBI answers a query with no reports with an empty object.
    ncbi.answer = lambda body: {}

    assert list(fetch_genome_reports(["GCA_999999999.1"])) == []
    assert len(ncbi.bodies) == 1


def test_reports_with_errors_are_skipped(ncbi, capsys):
    ncbi.answer = lambda body: {
        "reports": [report("GCA_1.1"), report("GCA_2.1", errors=["bad"])],
        "total_count": 2,
    }

    reports = list(fetch_genome_reports(["GCA_1.1", "GCA_2.1"]))

    assert [r["accession"] for r in reports] == ["GCA_1.1"]
    assert "Skipping GCA_2.1's report" in capsys.readouterr().out


def test_failed_requests_are_retried():
    retry = ncbi_api.session.get_adapter(ncbi_api.DATASET_REPORT_URL).max_retries
    assert retry.total == 5
    assert retry.allowed_methods is None
    assert set(retry.status_forcelist) == {429, 500, 502, 503, 504}
    assert retry.respect_retry_after_header
    # Retry-After may be a number of seconds or an HTTP date.
    assert retry.parse_retry_after("7") == 7
    assert retry.parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0
