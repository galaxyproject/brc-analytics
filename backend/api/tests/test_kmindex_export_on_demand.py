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
async def test_cached_aggregate_without_file_is_dropped_and_remerged(
    service, tmp_path
):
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
