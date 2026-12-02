"""The kmindex export is there for any finished job, opened in a browser or not.

The export file is only written when a job's shards are merged, and until now
only a results or summary read started that merge. A search submitted by a
script and handed straight to a download had no file, so /export said 404 for a
job that exists.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.v1 import galaxy as galaxy_api
from app.services import galaxy_service
from app.services.galaxy_service import (
    GalaxyJobNotComplete,
    GalaxyService,
    KmindexExportTooLarge,
)
from app.services.sra_mirror import export_file_path
from tests.test_partner_api import BASE as PARTNER_BASE
from tests.test_partner_api import HEADERS as PARTNER_HEADERS
from tests.test_partner_api import JOB_ID as PARTNER_JOB
from tests.test_partner_api import partner_env  # noqa: F401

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


class DictCache:
    """Just enough of CacheService for _load_aggregate to run for real."""

    def __init__(self):
        self.values = {}

    def make_key(self, prefix, params):
        return f"{prefix}:{sorted(params.items())}"

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ttl=None):
        self.values[key] = value
        return True

    async def delete(self, key):
        return self.values.pop(key, None) is not None

    async def claim(self, key, ttl=None):
        if key in self.values:
            return False
        self.values[key] = 1
        return True


HIT = {"accession": "SRR1", "score": 1.0}


@pytest.fixture()
def merging(monkeypatch, tmp_path):
    """A service whose real _load_aggregate runs over a dict cache.

    Only the shard merge itself is faked. merges lists every merge it ran;
    set result to the aggregate the next merge produces, and write to what
    leaves its export file behind (False for a merge that writes none).
    """
    monkeypatch.setenv("GALAXY_API_KEY", "test-key")
    from app.core.config import get_settings

    get_settings.cache_clear()
    svc = GalaxyService(DictCache())
    svc.gi = MagicMock()
    svc._galaxy_available = True
    monkeypatch.setattr(svc.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
    stale = set()
    monkeypatch.setattr(
        galaxy_service,
        "export_is_current",
        lambda p: p.is_file() and p not in stale,
    )
    svc._resolve_source = AsyncMock(side_effect=lambda job_id: (job_id, None))
    svc.source_job_id = AsyncMock(side_effect=lambda job_id: job_id)
    state = {"result": {**AVAILABLE, "hits": [HIT]}, "write": write_file}
    merges = []

    async def aggregate_shards(job_id, status=None):
        merges.append(job_id)
        if state["write"]:
            state["write"](tmp_path, job_id)
            stale.discard(export_file_path(str(tmp_path), job_id))
        result = dict(state["result"])
        await svc.cache.set(svc._agg_cache_key(job_id), result)
        return result

    svc._aggregate_shards = aggregate_shards
    yield svc, merges, state, stale
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_missing_export_merges_and_returns_path(merging, tmp_path):
    svc, merges, _, _ = merging

    path = await svc.ensure_kmindex_export("job1")

    assert merges == ["job1"]
    assert path == export_file_path(str(tmp_path), "job1")


@pytest.mark.asyncio
async def test_cached_claim_without_file_is_remerged_once(merging, tmp_path):
    # The aggregate outlived its file: swept, or a redeployed volume.
    svc, merges, _, _ = merging
    await svc.cache.set(svc._agg_cache_key("job1"), {**AVAILABLE, "hits": [HIT]})

    path = await svc.ensure_kmindex_export("job1")

    assert merges == ["job1"]
    assert path == export_file_path(str(tmp_path), "job1")


@pytest.mark.asyncio
async def test_stale_file_behind_cached_claim_is_remerged(merging, tmp_path):
    # Written before the score correction: on disk, but not current.
    svc, merges, _, stale = merging
    stale.add(write_file(tmp_path, "job1"))
    await svc.cache.set(svc._agg_cache_key("job1"), {**AVAILABLE, "hits": [HIT]})

    path = await svc.ensure_kmindex_export("job1")

    assert merges == ["job1"]
    assert path == export_file_path(str(tmp_path), "job1")


@pytest.mark.asyncio
async def test_export_that_was_never_written_is_not_remerged(merging):
    # No export capability, or the write failed: merging again can't help,
    # and the cached aggregate is what the results page serves from.
    svc, merges, state, _ = merging
    state.update(result={"export": None, "hits": [HIT]}, write=False)

    for _ in range(3):
        with pytest.raises(galaxy_service.KmindexFiltersUnavailable):
            await svc.ensure_kmindex_export("job1")

    assert merges == ["job1"]


@pytest.mark.asyncio
async def test_zero_hits_is_empty_not_unavailable(merging):
    svc, merges, state, _ = merging
    state.update(result={"export": None, "hits": []}, write=False)

    for _ in range(2):
        with pytest.raises(galaxy_service.KmindexExportEmpty):
            await svc.ensure_kmindex_export("job1")

    assert merges == ["job1"]


@pytest.mark.asyncio
async def test_zero_hits_with_shards_missing_is_not_a_final_empty(merging):
    # Shards that failed to download may hold the hits, and the partial is
    # only cached for an hour: "matched no runs" would be a final answer to a
    # question that hasn't been answered yet.
    svc, _, state, _ = merging
    state.update(
        result={"export": None, "hits": [], "shards_failed": 7, "shards_searched": 84},
        write=False,
    )

    with pytest.raises(galaxy_service.KmindexFiltersUnavailable) as raised:
        await svc.ensure_kmindex_export("job1")

    assert not isinstance(raised.value, galaxy_service.KmindexExportEmpty)


@pytest.mark.asyncio
async def test_copy_with_both_claims_cached_remerges_its_original(merging, tmp_path):
    svc, merges, _, _ = merging
    svc._resolve_source = AsyncMock(side_effect=lambda job_id: ("orig1", None))
    svc.source_job_id = AsyncMock(return_value="orig1")
    for job_id in ("copy1", "orig1"):
        await svc.cache.set(svc._agg_cache_key(job_id), {**AVAILABLE, "hits": [HIT]})

    path = await svc.ensure_kmindex_export("copy1")

    assert merges == ["orig1"]
    assert path == export_file_path(str(tmp_path), "orig1")


@pytest.mark.asyncio
async def test_too_large_raises_without_remerging(merging):
    svc, merges, state, _ = merging
    state.update(result={"export": {"status": "too_large"}, "hits": [HIT]}, write=False)

    with pytest.raises(KmindexExportTooLarge):
        await svc.ensure_kmindex_export("job1")

    assert merges == ["job1"]


@pytest.mark.asyncio
async def test_busy_lane_answers_aggregating_without_merging(merging):
    svc, merges, _, _ = merging
    slots = galaxy_service._AGGREGATION_LANES["partner"]
    held = 0
    while not slots.locked():
        await slots.acquire()
        held += 1
    try:
        with pytest.raises(galaxy_service.GalaxyJobAggregating):
            await svc.ensure_kmindex_export("job1", lane="partner")
    finally:
        for _ in range(held):
            slots.release()

    assert merges == []


@pytest.mark.asyncio
async def test_busy_web_lane_answers_aggregating_without_queueing(merging):
    # The web export polls like a script does, so a full lane sends it away
    # rather than parking the request behind other merges.
    svc, merges, _, _ = merging
    slots = galaxy_service._AGGREGATION_LANES["native"]
    held = 0
    while not slots.locked():
        await slots.acquire()
        held += 1
    try:
        with pytest.raises(galaxy_service.GalaxyJobAggregating):
            await asyncio.wait_for(svc.ensure_kmindex_export("job1"), timeout=2)
    finally:
        for _ in range(held):
            slots.release()

    assert merges == []


def test_a_file_that_is_not_parquet_is_not_usable(tmp_path):
    path = write_file(tmp_path, "job1")

    assert galaxy_service.usable_export_file(path) is False


def test_a_missing_file_is_not_usable(tmp_path):
    assert galaxy_service.usable_export_file(tmp_path / "none.parquet") is False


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
    detail = response.json()["detail"]
    assert detail["code"] == "export_too_large"
    # The service's reason is written for the filter panel; a download gets
    # its own.
    assert "download" in detail["reason"]
    assert "Filtering" not in detail["reason"]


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


def test_export_without_galaxy_is_503_unless_the_file_is_there(tmp_path, monkeypatch):
    # No Galaxy to merge from is the 503 the results routes answer, not a 502
    # that reads as "ask again"; a file already on disk is still served.
    monkeypatch.delenv("GALAXY_API_KEY", raising=False)
    client = export_client(tmp_path, monkeypatch, MagicMock())
    # Built after export_client has pointed the settings at tmp_path.
    galaxy = GalaxyService(DictCache())
    client.app.dependency_overrides[galaxy_api.get_galaxy_service] = lambda: galaxy
    write_parquet(tmp_path / "job2.parquet")

    assert client.get("/galaxy/kmindex/jobs/job1/export").status_code == 503
    assert client.get("/galaxy/kmindex/jobs/job2/export").status_code == 200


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


def test_a_copys_merge_is_served_from_its_originals_file(
    merging, tmp_path, monkeypatch
):
    # The route over the real service: the merge writes the file under the
    # original, and the copy that was asked for is served that file.
    svc, merges, state, _ = merging
    svc._resolve_source = AsyncMock(side_effect=lambda job_id: ("orig1", None))
    svc.source_job_id = AsyncMock(return_value="orig1")
    state["write"] = lambda export_dir, job_id: write_parquet(
        export_file_path(str(export_dir), job_id)
    )
    client = export_client(tmp_path, monkeypatch, svc)

    response = client.get("/galaxy/kmindex/jobs/copy1/export?format=parquet")

    assert response.status_code == 200
    assert merges == ["orig1"]
    assert response.content == export_file_path(str(tmp_path), "orig1").read_bytes()
    assert "logan-copy1-1-runs.parquet" in response.headers["content-disposition"]


def test_filtered_download_merges_on_demand_too(tmp_path, monkeypatch):
    # The filter bar's TSV link goes through the same route, so a job with no
    # file is merged for it as well.
    path = tmp_path / "job1.parquet"

    async def merge(job_id, lane="native"):
        return write_parquet(path)

    galaxy = stub_galaxy(side_effect=merge)
    client = export_client(tmp_path, monkeypatch, galaxy)

    response = client.get("/galaxy/kmindex/jobs/job1/export?format=tsv&f.score=0.5")

    galaxy.ensure_kmindex_export.assert_awaited_once_with("job1", lane="native")
    assert response.status_code == 200
    assert "SRR1" in response.text
    assert "logan-job1-1-filtered-runs.tsv" in response.headers["content-disposition"]


def test_existing_file_never_merges(tmp_path, monkeypatch):
    write_parquet(tmp_path / "job1.parquet")
    galaxy = stub_galaxy(side_effect=AssertionError("merged"))
    client = export_client(tmp_path, monkeypatch, galaxy)

    assert client.get("/galaxy/kmindex/jobs/job1/export").status_code == 200
    galaxy.ensure_kmindex_export.assert_not_awaited()


def test_export_with_no_hits_is_404_no_hits(tmp_path, monkeypatch):
    galaxy = stub_galaxy(side_effect=galaxy_service.KmindexExportEmpty("no runs"))
    client = export_client(tmp_path, monkeypatch, galaxy)

    response = client.get("/galaxy/kmindex/jobs/job1/export")

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "no_hits"


def test_partner_export_polls_on_the_partner_lane(partner_env, monkeypatch, tmp_path):
    from app.core.config import get_settings

    client, galaxy, _ = partner_env
    monkeypatch.setenv("KMINDEX_EXPORT_DIR", str(tmp_path))
    get_settings.cache_clear()
    galaxy.ensure_kmindex_export = AsyncMock(
        side_effect=galaxy_service.GalaxyJobAggregating(
            "Results for job job1 are queued behind other merges"
        )
    )

    response = client.get(
        f"{PARTNER_BASE}/jobs/{PARTNER_JOB}/export", headers=PARTNER_HEADERS
    )

    assert response.status_code == 202
    assert response.headers["Retry-After"] == "30"
    galaxy.ensure_kmindex_export.assert_awaited_once_with(PARTNER_JOB, lane="partner")
