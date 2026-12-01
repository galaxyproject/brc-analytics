"""The kmindex export is there for any finished job, opened in a browser or not.

The export file is only written when a job's shards are merged, and until now
only a results or summary read started that merge. A search submitted by a
script and handed straight to a download had no file, so /export said 404 for a
job that exists.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import galaxy_service
from app.services.galaxy_service import (
    GalaxyJobNotComplete,
    GalaxyService,
    KmindexExportTooLarge,
)
from app.services.sra_mirror import export_file_path

AVAILABLE = {"export": {"rows": 3, "status": "available"}}


@pytest.fixture()
def service(monkeypatch, tmp_path):
    """A GalaxyService with a stub Galaxy and cache, exporting into tmp_path."""
    monkeypatch.setenv("GALAXY_API_KEY", "test-key")
    from app.core.config import get_settings

    get_settings.cache_clear()
    cache = MagicMock()
    cache.claim = AsyncMock(return_value=True)
    cache.delete = AsyncMock(return_value=True)
    cache.get = AsyncMock(return_value=None)
    cache.set = AsyncMock(return_value=True)
    svc = GalaxyService(cache)
    svc.gi = MagicMock()
    svc._galaxy_available = True
    monkeypatch.setattr(svc.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
    # A file on disk is current unless a test says otherwise; the parquet
    # footer check itself is sra_mirror's to test.
    monkeypatch.setattr(galaxy_service, "export_is_current", lambda p: p.is_file())
    svc.source_job_id = AsyncMock(side_effect=lambda job_id: job_id)
    yield svc
    get_settings.cache_clear()


def write_file(tmp_path, job_id):
    """Put an export for job_id on disk, as a merge would."""
    path = export_file_path(str(tmp_path), job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"PAR1")
    return path


@pytest.mark.asyncio
async def test_missing_export_merges_and_returns_path(service, tmp_path):
    async def merge(job_id, lane="native", wait=None):
        write_file(tmp_path, "orig1")
        return AVAILABLE, "orig1"

    service._load_aggregate = AsyncMock(side_effect=merge)

    path = await service.ensure_kmindex_export("job1")

    service._load_aggregate.assert_awaited_once_with("job1", lane="native", wait=False)
    assert path == export_file_path(str(tmp_path), "orig1")


@pytest.mark.asyncio
async def test_cached_aggregate_without_file_is_dropped_and_remerged(service, tmp_path):
    calls = []

    async def merge(job_id, lane="native", wait=None):
        calls.append(job_id)
        # The first read is a cached aggregate whose file was swept; only the
        # re-merge after the drop writes it again.
        if len(calls) == 2:
            write_file(tmp_path, "job1")
        return AVAILABLE, "job1"

    service._load_aggregate = AsyncMock(side_effect=merge)

    path = await service.ensure_kmindex_export("job1")

    service.cache.delete.assert_any_await(service._agg_cache_key("job1"))
    assert len(calls) == 2
    assert path == export_file_path(str(tmp_path), "job1")


@pytest.mark.asyncio
async def test_remerge_happens_at_most_once(service, tmp_path):
    service._load_aggregate = AsyncMock(return_value=(AVAILABLE, "job1"))

    with pytest.raises(galaxy_service.KmindexFiltersUnavailable):
        await service.ensure_kmindex_export("job1")

    assert service._load_aggregate.await_count == 2


@pytest.mark.asyncio
async def test_too_large_raises(service):
    service._load_aggregate = AsyncMock(
        return_value=({"export": {"status": "too_large"}}, "job1")
    )

    with pytest.raises(KmindexExportTooLarge):
        await service.ensure_kmindex_export("job1")

    service._load_aggregate.assert_awaited_once()


@pytest.mark.asyncio
async def test_running_job_propagates_not_complete(service):
    service._load_aggregate = AsyncMock(side_effect=GalaxyJobNotComplete("running"))

    with pytest.raises(GalaxyJobNotComplete):
        await service.ensure_kmindex_export("job1")


@pytest.mark.asyncio
async def test_current_file_returns_without_merging(service, tmp_path):
    write_file(tmp_path, "job1")
    service._load_aggregate = AsyncMock()

    path = await service.ensure_kmindex_export("job1")

    service._load_aggregate.assert_not_awaited()
    assert path == export_file_path(str(tmp_path), "job1")


@pytest.mark.asyncio
async def test_copy_uses_its_originals_file_without_merging(service, tmp_path):
    write_file(tmp_path, "orig1")
    service.source_job_id = AsyncMock(return_value="orig1")
    service._load_aggregate = AsyncMock()

    path = await service.ensure_kmindex_export("copy1")

    service._load_aggregate.assert_not_awaited()
    assert path == export_file_path(str(tmp_path), "orig1")


@pytest.mark.asyncio
async def test_no_export_dir_is_unavailable(service, monkeypatch):
    monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", "")
    service._load_aggregate = AsyncMock()

    with pytest.raises(galaxy_service.KmindexFiltersUnavailable):
        await service.ensure_kmindex_export("job1")

    service._load_aggregate.assert_not_awaited()


# --- the route -------------------------------------------------------------


def export_client(tmp_path, monkeypatch, galaxy):
    """A client over the galaxy router alone, exporting into tmp_path."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.v1 import galaxy as galaxy_api
    from app.core.config import get_settings
    from app.core.dependencies import check_rate_limit

    monkeypatch.setenv("KMINDEX_EXPORT_DIR", str(tmp_path))
    get_settings.cache_clear()
    app = FastAPI()
    app.include_router(galaxy_api.router, prefix="/galaxy")
    app.dependency_overrides[check_rate_limit] = lambda: None
    app.dependency_overrides[galaxy_api.get_galaxy_service] = lambda: galaxy
    return TestClient(app)


def stub_galaxy(**ensure):
    """A service with no file anywhere, whose ensure_kmindex_export does ensure."""
    galaxy = MagicMock()
    galaxy.for_job.return_value = galaxy
    galaxy.source_job_id = AsyncMock(side_effect=lambda job_id: job_id)
    galaxy.ensure_kmindex_export = AsyncMock(**ensure)
    return galaxy


def write_parquet(path):
    import duckdb

    from app.services.sra_mirror import EXPORT_COLUMNS

    values = {"accession": "'SRR1'", "score": "1.0", "shard": "'IDX_1'"}
    row = ", ".join(f"{values.get(c, 'NULL')} AS {c}" for c in EXPORT_COLUMNS)
    duckdb.sql(f"COPY (SELECT {row}) TO '{path}' (FORMAT parquet)")
    return path


@pytest.mark.parametrize(
    "error",
    [
        GalaxyJobNotComplete("Job job1 is still running"),
        galaxy_service.GalaxyJobAggregating("Results for job job1 are being merged"),
    ],
)
def test_export_not_ready_is_202_with_retry_after(tmp_path, monkeypatch, error):
    client = export_client(tmp_path, monkeypatch, stub_galaxy(side_effect=error))

    response = client.get("/galaxy/kmindex/jobs/job1/export?format=parquet")

    assert response.status_code == 202
    assert response.headers["Retry-After"] == "30"
    assert response.json()["detail"] == str(error)


def test_export_unknown_job_is_404(tmp_path, monkeypatch):
    galaxy = stub_galaxy(side_effect=galaxy_service.GalaxyJobNotFound("No job job1"))
    client = export_client(tmp_path, monkeypatch, galaxy)

    assert client.get("/galaxy/kmindex/jobs/job1/export").status_code == 404


def test_export_failed_job_is_422(tmp_path, monkeypatch):
    galaxy = stub_galaxy(side_effect=galaxy_service.GalaxyJobFailed("Job failed"))
    client = export_client(tmp_path, monkeypatch, galaxy)

    assert client.get("/galaxy/kmindex/jobs/job1/export").status_code == 422


def test_export_too_large_is_409(tmp_path, monkeypatch):
    galaxy = stub_galaxy(side_effect=KmindexExportTooLarge("too many runs"))
    client = export_client(tmp_path, monkeypatch, galaxy)

    response = client.get("/galaxy/kmindex/jobs/job1/export")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "export_too_large"


def test_export_still_unavailable_after_merge_is_404(tmp_path, monkeypatch):
    galaxy = stub_galaxy(
        side_effect=galaxy_service.KmindexFiltersUnavailable("no file")
    )
    client = export_client(tmp_path, monkeypatch, galaxy)

    assert client.get("/galaxy/kmindex/jobs/job1/export").status_code == 404


def test_export_galaxy_unreachable_is_502(tmp_path, monkeypatch):
    galaxy = stub_galaxy(side_effect=RuntimeError("connection refused"))
    client = export_client(tmp_path, monkeypatch, galaxy)

    assert client.get("/galaxy/kmindex/jobs/job1/export").status_code == 502


def test_export_merged_on_demand_streams_file(tmp_path, monkeypatch):
    path = tmp_path / "job1.parquet"
    lanes = []

    # The file only appears once the merge runs, so a 200 means the route
    # merged rather than serving from its own fast path.
    async def merge(job_id, lane="native", wait=False):
        lanes.append(lane)
        return write_parquet(path)

    client = export_client(tmp_path, monkeypatch, stub_galaxy(side_effect=merge))

    response = client.get("/galaxy/kmindex/jobs/job1/export?format=parquet")

    assert response.status_code == 200
    assert response.content == path.read_bytes()
    assert lanes == ["native"]
    assert "logan-job1-1-runs.parquet" in response.headers["content-disposition"]


def test_existing_file_never_merges(tmp_path, monkeypatch):
    write_parquet(tmp_path / "job1.parquet")
    galaxy = stub_galaxy(side_effect=AssertionError("merged"))
    client = export_client(tmp_path, monkeypatch, galaxy)

    assert client.get("/galaxy/kmindex/jobs/job1/export").status_code == 200
    galaxy.ensure_kmindex_export.assert_not_awaited()


def test_partner_export_uses_partner_lane(monkeypatch):
    import asyncio

    from app.api.v1 import partner as partner_module

    seen = {}

    async def serve(job_id, format, galaxy, filters=None, lane="native"):
        seen["lane"] = lane
        return "ok"

    monkeypatch.setattr(partner_module, "serve_kmindex_export", serve)

    asyncio.run(partner_module.job_export(job_id="job1", format="tsv", galaxy=None))

    assert seen["lane"] == "partner"
