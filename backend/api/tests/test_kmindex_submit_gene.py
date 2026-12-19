"""A web search for a gene: the server looks its DNA up and sends all of it."""

import json
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.core.dependencies import (
    check_rate_limit,
    check_submit_rate_limit,
    get_gene_catalog_service,
)
from app.models.galaxy import MAX_QUERY_BASES, GalaxyJobResponse
from app.services import kmindex_holds, kmindex_notifier
from app.services.gene_catalog import GeneCatalogService
from tests.genes_helpers import altered_snapshot
from tests.test_galaxy_submit_ownership import app_client  # noqa: F401 -- fixture
from tests.test_kmindex_hold_submit import _holds, held  # noqa: F401 -- fixture
from tests.test_kmindex_notify_submit import notify  # noqa: F401 -- fixture
from tests.test_kmindex_submit_pending import _poll, galaxy  # noqa: F401 -- fixture

LOCUS_TAG = "PF3D7_1133400"
# Longer than a pasted query may be, or than its request body may be.
BASES = MAX_QUERY_BASES * 5
FASTA = (
    f">{LOCUS_TAG} longest coding sequence, {BASES} bases\n{'ACGTT' * MAX_QUERY_BASES}"
)


@pytest.fixture()
def genes(app_client, tmp_path, gene_snapshot_path):  # noqa: F811 -- fixture
    """The app's gene data, with AMA1 made longer than a query may be."""
    app, _ = app_client
    service = altered_snapshot(
        tmp_path,
        gene_snapshot_path,
        f"""UPDATE coding_dna
        SET bases = {BASES}, dna = repeat('ACGTT', {MAX_QUERY_BASES})
        WHERE gene_uid = (SELECT gene_uid FROM gene WHERE locus_tag = '{LOCUS_TAG}')""",
    )
    app.dependency_overrides[get_gene_catalog_service] = lambda: service
    yield service
    service.close()


def _uid(genes, locus_tag):
    with genes._cursor() as cur:
        return str(
            cur.execute(
                "SELECT gene_uid FROM gene WHERE locus_tag = ?", [locus_tag]
            ).fetchone()[0]
        )


def _submit(client, gene_uid, **settings):
    payload = {"gene_uid": gene_uid, "indexes": ["GENOMIC_INV"], **settings}
    return client.post("/api/v1/galaxy/kmindex/submit-gene", json=payload)


def _accept(service):
    service.submit_kmindex_query = AsyncMock(
        return_value=GalaxyJobResponse(job_id="job1")
    )


def test_a_gene_is_sent_whole_with_the_settings_asked_for(galaxy, genes):  # noqa: F811
    service, client = galaxy
    _accept(service)

    response = _submit(client, _uid(genes, LOCUS_TAG), threshold=0.7, zvalue=5)

    assert response.status_code == 200
    assert response.json()["job_id"] == "job1"
    sent = service.submit_kmindex_query.await_args.args[0]
    assert sent.sequence.strip() == FASTA
    assert (sent.indexes, sent.threshold, sent.zvalue) == (["GENOMIC_INV"], 0.7, 5)


def test_the_same_dna_pasted_is_still_refused(galaxy, genes):  # noqa: F811
    service, client = galaxy
    _accept(service)
    # Whole, then short enough to pass the limit on the request's size.
    for sequence in (FASTA, FASTA[: MAX_QUERY_BASES + 100]):
        response = client.post(
            "/api/v1/galaxy/kmindex/submit",
            json={"sequence": sequence, "indexes": ["GENOMIC_INV"]},
        )
        assert response.status_code == 422
    service.submit_kmindex_query.assert_not_awaited()


def test_dna_sent_along_with_a_gene_is_ignored(galaxy, genes):  # noqa: F811
    service, client = galaxy
    _accept(service)

    _submit(client, _uid(genes, LOCUS_TAG), sequence=">mine\nGGGG")

    assert service.submit_kmindex_query.await_args.args[0].sequence.strip() == FASTA


def test_a_queued_gene_search_is_booked_once_it_has_a_job(galaxy, genes):  # noqa: F811
    # Its kept record is read back, which the limit on pasted DNA would refuse.
    service, client = galaxy
    assert _submit(client, _uid(genes, LOCUS_TAG)).json()["status"] == "queued"
    service.check_tool_request.return_value = "job1"

    assert _poll(client).json()["job_id"] == "job1"

    booked = service.recorded.await_args.kwargs["submission"]
    assert booked.sequence.strip() == FASTA


@pytest.mark.asyncio
async def test_a_gene_search_held_through_an_outage_is_sent_whole(
    held,  # noqa: F811
    genes,
    monkeypatch,
):
    service, client, factory = held
    assert _submit(client, _uid(genes, LOCUS_TAG)).json()["status"] == "held"
    [hold] = await _holds(factory)
    assert json.loads(hold.submission)["sequence"].strip() == FASTA

    _accept(service)
    # `held` has put its own database behind kmindex_holds.
    monkeypatch.setattr(kmindex_notifier, "db_session", kmindex_holds.db_session)
    assert await kmindex_notifier.send_held_searches(service) == 1
    assert service.submit_kmindex_query.await_args.args[0].sequence.strip() == FASTA


def test_a_gene_search_can_ask_for_an_email(notify, genes):  # noqa: F811
    service, client, saves, _ = notify
    _accept(service)

    _submit(client, _uid(genes, LOCUS_TAG), notify_email="ana@example.org")

    assert saves.await_args.kwargs["address"] == "ana@example.org"


@pytest.mark.parametrize("limit", [check_rate_limit, check_submit_rate_limit])
def test_a_gene_search_counts_against_the_rate_limits(
    app_client,  # noqa: F811
    galaxy,  # noqa: F811
    genes,
    limit,
):
    def over_the_limit():
        raise HTTPException(status_code=429)

    app, _ = app_client
    service, client = galaxy
    app.dependency_overrides[limit] = over_the_limit

    assert _submit(client, _uid(genes, LOCUS_TAG)).status_code == 429
    service.submit_kmindex_query.assert_not_awaited()


@pytest.mark.parametrize("locus_tag", ["PF3D7_0203500", None])
def test_a_gene_with_no_coding_dna_or_that_does_not_exist(
    galaxy,  # noqa: F811
    genes,
    locus_tag,
):
    service, client = galaxy
    uid = _uid(genes, locus_tag) if locus_tag else str(uuid.uuid4())

    response = _submit(client, uid)

    assert response.status_code == 404
    assert response.json()["detail"] == f"Gene {uid} has no coding DNA"
    service.submit_kmindex_query.assert_not_awaited()


def test_a_gene_search_without_gene_data(app_client, galaxy, tmp_path):  # noqa: F811
    app, client = app_client
    none = GeneCatalogService.local(str(tmp_path / "none.duckdb"), "")
    app.dependency_overrides[get_gene_catalog_service] = lambda: none

    response = _submit(client, str(uuid.uuid4()))

    assert response.status_code == 503
    assert response.json()["detail"] == "Gene data is unavailable"
