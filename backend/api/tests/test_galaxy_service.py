"""Tests for the Galaxy/kmindex service layer.

These cover the failure modes where an incomplete result could be presented --
or worse, cached -- as a complete one, plus the merge-time bookkeeping. They
stub bioblend rather than touching a real Galaxy instance.

Mocked job statuses carry job=None, which models a status that did not come
with the job's dict -- one served from the status cache, where the field
is excluded. The code under test then falls back to the stubbed show_job, which
is the path most of these tests are exercising. TestJobMetadataIsFetchedOnce
covers the other side, where the parameters are carried and no fetch happens.
"""

import asyncio
import dataclasses
import json
import logging
import time
from typing import get_args
from unittest.mock import AsyncMock, MagicMock, call

import pytest
import requests
from pydantic import ValidationError

from app.core.cache import CacheTTL
from app.core.galaxy_credential import GalaxyCredential
from app.models.galaxy import (
    MAX_QUERY_BASES,
    UNNAMED_QUERY,
    GalaxyJobState,
    GalaxyJobStatus,
    KmindexHit,
    KmindexQuerySubmission,
    KmindexSort,
    query_bases,
)
from app.services import galaxy_service
from app.services.galaxy_service import (
    KMINDEX_AGG_CACHE_PREFIX,
    KMINDEX_AGGREGATING_PREFIX,
    KMINDEX_INDEX_CACHE_PREFIX,
    KMINDEX_INDEX_COOLDOWN_PREFIX,
    KMINDEX_INDEX_COOLDOWN_SECONDS,
    KMINDEX_INDEX_LAST_GOOD_PREFIX,
    KMINDEX_ORDER_CACHE_PREFIX,
    KMINDEX_UNATTRIBUTED,
    GalaxyJobAggregating,
    GalaxyJobFailed,
    GalaxyJobNotComplete,
    GalaxyJobNotFound,
    GalaxyService,
    KmindexExportTooLarge,
    KmindexFiltersUnavailable,
    _default_order,
    _submitted_index_names,
    _submitted_threshold,
    _submitted_zvalue,
)
from app.services.kmindex_filters import KmindexFilters
from app.services.kmindex_indexes import FALLBACK_INDEX_NAMES
from app.services.sra_mirror import _SORTABLE_COLUMNS


@pytest.fixture()
def service(monkeypatch):
    """A GalaxyService with a stub Galaxy connection and a no-op cache."""
    monkeypatch.setenv("GALAXY_API_KEY", "test-key")
    from app.core.config import get_settings

    get_settings.cache_clear()

    cache = MagicMock()
    cache.claim = AsyncMock(return_value=True)
    cache.delete = AsyncMock(return_value=True)
    cache.get = AsyncMock(return_value=None)
    cache.set = AsyncMock(return_value=True)
    cache.make_key = MagicMock(return_value="k")

    svc = GalaxyService(cache)
    svc.gi = MagicMock()
    svc._galaxy_available = True
    yield svc
    get_settings.cache_clear()


class TestJobOutputsFailFast:
    """A failure reading outputs must not look like 'this job had no outputs'."""

    @pytest.mark.asyncio
    async def test_outputs_come_from_the_job_dict_without_a_get_per_output(
        self, service
    ):
        # An all-index search has thousands of outputs. One show_dataset each,
        # on the poll that sees the job finish, is the burst Galaxy 429s.
        service.gi.jobs.show_job = MagicMock(
            return_value={"outputs": {f"out{i}": {"id": f"ds{i}"} for i in range(2869)}}
        )
        service.gi.datasets.show_dataset = MagicMock()

        outputs = await service._get_job_outputs("job1")

        assert len(outputs) == 2869
        assert (outputs[7].name, outputs[7].dataset.id) == ("out7", "ds7")
        service.gi.datasets.show_dataset.assert_not_called()

    @pytest.mark.asyncio
    async def test_show_job_failure_raises(self, service):
        service.gi.jobs.show_job = MagicMock(side_effect=RuntimeError("boom"))

        with pytest.raises(Exception, match="Failed to get outputs"):
            await service._get_job_outputs("job1")


class TestJobStatusStates:
    """Which Galaxy states end polling, which are cached, and what an unknown
    one does."""

    @staticmethod
    def _job(state):
        return {"create_time": "t0", "outputs": {}, "state": state, "update_time": "t1"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "state", ["paused", "stopped", "skipped", "failed", "deleted_new"]
    )
    async def test_a_job_that_will_not_progress_ends_polling_as_a_failure(
        self, service, state
    ):
        # Left out of is_complete, the results endpoint answers 202 for good
        # and the page polls every three seconds forever.
        service.gi.jobs.show_job = MagicMock(return_value=self._job(state))

        status = await service.get_job_status("job1")

        assert status.is_complete and not status.is_successful

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "state", ["new", "resubmitted", "queued", "running", "deleting", "stop"]
    )
    async def test_a_job_still_moving_keeps_polling(self, service, state):
        service.gi.jobs.show_job = MagicMock(return_value=self._job(state))

        status = await service.get_job_status("job1")

        assert not status.is_complete

    @pytest.mark.asyncio
    async def test_a_failed_job_carries_its_stderr(self, service):
        # Galaxy only returns stderr in the full job dict, so without the
        # second fetch every "failed" answer has no reason attached.
        full = {**self._job("error"), "exit_code": 139, "stderr": "Segmentation fault"}
        service.gi.jobs.show_job = MagicMock(
            side_effect=lambda job_id, full_details=False: (
                full if full_details else self._job("error")
            )
        )

        status = await service.get_job_status("job1")

        assert status.stderr == "Segmentation fault"
        assert status.exit_code == 139

    @pytest.mark.asyncio
    async def test_a_failed_full_fetch_still_answers_failed(self, service, caplog):
        # The reason is a nice-to-have; the state is what ends the polling.
        def show_job(job_id, full_details=False):
            if full_details:
                raise RuntimeError("galaxy timed out")
            return self._job("error")

        service.gi.jobs.show_job = MagicMock(side_effect=show_job)

        with caplog.at_level("WARNING", logger=galaxy_service.logger.name):
            status = await service.get_job_status("job1")

        assert status.is_complete and not status.is_successful
        assert status.stderr is None
        assert "galaxy timed out" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["ok", "running"])
    async def test_only_a_failed_job_pays_for_the_full_fetch(self, service, state):
        # Every open search polls this; the full dict is only worth it once.
        service.gi.jobs.show_job = MagicMock(return_value=self._job(state))
        service._get_job_outputs = AsyncMock(return_value=[])

        await service.get_job_status("job1")

        service.gi.jobs.show_job.assert_called_once_with("job1")

    @pytest.mark.asyncio
    async def test_a_state_the_enum_does_not_list_is_not_a_500(self, service):
        service.gi.jobs.show_job = MagicMock(
            return_value=self._job("some_future_state")
        )

        status = await service.get_job_status("job1")

        assert status.state == "some_future_state"
        assert not status.is_complete

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["ok", "error", "deleted"])
    async def test_a_settled_status_is_served_from_cache(self, service, state):
        service.cache.get = AsyncMock(
            return_value={
                "created_time": "t0",
                "is_complete": True,
                "is_successful": state == "ok",
                "job_id": "job1",
                "state": state,
                "updated_time": "t1",
            }
        )
        service.gi.jobs.show_job = MagicMock()

        status = await service.get_job_status("job1")

        assert status.state == state
        service.gi.jobs.show_job.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["paused", "queued", "running"])
    async def test_an_unsettled_job_is_cached_only_briefly(self, service, state):
        # Paused can be resumed and the others are still moving, so none of
        # them earns the hour a settled state gets -- but every open search
        # polls, and a few seconds of staleness is what keeps that off Galaxy.
        service.gi.jobs.show_job = MagicMock(return_value=self._job(state))

        await service.get_job_status("job1")

        service.cache.set.assert_awaited_once()
        assert service.cache.set.await_args.args[2] == (
            galaxy_service.LIVE_JOB_STATUS_TTL
        )

    @pytest.mark.asyncio
    async def test_a_briefly_cached_running_status_is_served_without_galaxy(
        self, service
    ):
        service.cache.get = AsyncMock(
            return_value={
                "created_time": "t0",
                "is_complete": False,
                "is_successful": False,
                "job_id": "job1",
                "state": "running",
                "updated_time": "t1",
            }
        )
        service.gi.jobs.show_job = MagicMock()

        status = await service.get_job_status("job1")

        assert status.state == "running"
        service.gi.jobs.show_job.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "code, body, confirmed",
        [
            (404, '{"err_msg": "Object not found", "err_code": 404001}', True),
            (400, b'{"err_msg": "Malformed id", "err_code": 400009}', True),
            # A proxy or a maintenance page: a 404, but not Galaxy's word.
            (404, "<html><body>Down for maintenance</body></html>", False),
            (404, b"", False),
        ],
    )
    async def test_an_id_galaxy_does_not_know_is_not_found(
        self, service, code, body, confirmed
    ):
        from bioblend import ConnectionError as BioblendConnectionError

        service.gi.jobs.show_job = MagicMock(
            side_effect=BioblendConnectionError("nope", status_code=code, body=body)
        )

        with pytest.raises(GalaxyJobNotFound) as caught:
            await service.get_job_status("0123456789abcdef")

        assert caught.value.confirmed is confirmed

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "code, body",
        [
            (502, "Bad Gateway"),
            (400, '{"err_msg": "Request validation failed", "err_code": 400008}'),
        ],
    )
    async def test_other_galaxy_errors_are_not_mistaken_for_a_missing_job(
        self, service, code, body
    ):
        from bioblend import ConnectionError as BioblendConnectionError

        service.gi.jobs.show_job = MagicMock(
            side_effect=BioblendConnectionError("down", status_code=code, body=body)
        )

        with pytest.raises(Exception) as excinfo:
            await service.get_job_status("0123456789abcdef")

        assert not isinstance(excinfo.value, GalaxyJobNotFound)

    @pytest.mark.asyncio
    async def test_only_a_successful_job_fetches_its_outputs(self, service):
        # Nothing reads a failed job's outputs, and a paused one isn't cached,
        # so fetching them would repeat on every poll -- and one failed
        # show_dataset would 500 the status and restart the polling.
        job = self._job("paused")
        job["outputs"] = {"out0": {"id": "ds0"}}
        service.gi.jobs.show_job = MagicMock(return_value=job)
        service.gi.datasets.show_dataset = MagicMock(side_effect=RuntimeError("429"))

        status = await service.get_job_status("job1")

        assert status.is_complete and status.outputs == []
        service.gi.datasets.show_dataset.assert_not_called()

    async def _paused_poll_errors(self, service, caplog):
        service.gi.jobs.show_job = MagicMock(return_value=self._job("paused"))
        with caplog.at_level(logging.ERROR, logger="app.services.galaxy_service"):
            await service.get_job_status("job1")
        return [r for r in caplog.records if r.levelno >= logging.ERROR]

    @pytest.mark.asyncio
    async def test_a_paused_job_is_reported_as_an_error_with_the_quota(
        self, service, caplog
    ):
        # Galaxy pauses an over-quota user's jobs; for the shared service
        # account that silently fails every search, so it has to reach Sentry.
        service.gi.users.get_current_user = MagicMock(
            return_value={"quota_percent": 100.0}
        )

        errors = await self._paused_poll_errors(service, caplog)

        assert len(errors) == 1
        assert "paused" in errors[0].getMessage()
        assert "100.0%" in errors[0].getMessage()

    @pytest.mark.asyncio
    async def test_a_pause_already_reported_this_hour_is_not_reported_again(
        self, service, caplog
    ):
        service.cache.claim = AsyncMock(return_value=False)

        assert not await self._paused_poll_errors(service, caplog)
        service.gi.users.get_current_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_paused_job_under_a_user_credential_is_not_reported(
        self, service, caplog
    ):
        service.credential = GalaxyCredential(kind="user", secret="tok")

        assert not await self._paused_poll_errors(service, caplog)

    @pytest.mark.asyncio
    async def test_a_paused_job_is_reported_even_if_the_quota_read_fails(
        self, service, caplog
    ):
        service.gi.users.get_current_user = MagicMock(side_effect=RuntimeError("429"))

        assert await self._paused_poll_errors(service, caplog)

    @pytest.mark.asyncio
    async def test_a_status_poll_logs_nothing_at_info(self, service, caplog):
        # Every search polls every three seconds, and the job dict carries the
        # tool's parameters.
        service.gi.jobs.show_job = MagicMock(return_value=self._job("running"))

        with caplog.at_level(logging.INFO, logger="app.services.galaxy_service"):
            await service.get_job_status("job1")

        assert not [r for r in caplog.records if r.levelno >= logging.INFO]


class TestAggregateRefusesEmptyOutputs:
    """A successful kmindex job always writes shards; zero means we misread."""

    @pytest.mark.asyncio
    async def test_successful_job_with_no_outputs_is_refused(self, service):
        status = MagicMock(is_complete=True, is_successful=True, state="ok", outputs=[])
        service.get_job_status = AsyncMock(return_value=status)

        with pytest.raises(Exception, match="exposed no output datasets"):
            await service._aggregate_shards("job1")

        # The point of raising is that nothing gets written to the cache.
        service.cache.set.assert_not_called()


class TestMergeBookkeeping:
    """Shard accounting and ordering across the merged hit list."""

    @staticmethod
    def _status(shard_count):
        outputs = [MagicMock() for _ in range(shard_count)]
        for i, o in enumerate(outputs):
            o.dataset.id = f"ds{i}"
        return MagicMock(
            is_complete=True,
            is_successful=True,
            state="ok",
            outputs=outputs,
            job=None,
        )

    @pytest.mark.asyncio
    async def test_shards_with_hits_counts_shards_not_query_pairs(self, service):
        # One shard carrying two query records must still count once.
        shard = {
            "IDX_1": {
                "queryA": {"SRR1": 0.9},
                "queryB": {"SRR2": 0.8},
            }
        }
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(return_value=shard)

        aggregate = await service._aggregate_shards("job1")

        assert aggregate["shards_searched"] == 1
        assert aggregate["shards_with_hits"] == 1
        assert aggregate["shards_with_hits"] <= aggregate["shards_searched"]

    @pytest.mark.asyncio
    async def test_hits_are_merged_off_the_event_loop(self, service, monkeypatch):
        # A million-hit merge on the loop would stall every status poll while
        # it ran, and with partner merges overlapping that stall would stack.
        import threading

        merged_on = []
        real = galaxy_service._merge_shard_hits

        def _spy(*args):
            merged_on.append(threading.get_ident())
            return real(*args)

        monkeypatch.setattr(galaxy_service, "_merge_shard_hits", _spy)
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={"IDX_1": {"q": {"SRR1": 0.9}}}
        )

        aggregate = await service._aggregate_shards("job1")

        assert aggregate["total_matches"] == 1
        assert merged_on and merged_on[0] != threading.get_ident()

    @pytest.mark.asyncio
    async def test_equal_scores_order_deterministically(self, service):
        # Same hits, shards arriving in opposite order, must page identically.
        shard_a = {"IDX_1": {"q": {"SRRb": 0.5, "SRRa": 0.5}}}
        shard_b = {"IDX_2": {"q": {"SRRd": 0.5, "SRRc": 0.5}}}

        service.get_job_status = AsyncMock(return_value=self._status(2))

        service._download_shard = AsyncMock(side_effect=[shard_a, shard_b])
        first = await service._aggregate_shards("job1")

        service._download_shard = AsyncMock(side_effect=[shard_b, shard_a])
        second = await service._aggregate_shards("job1")

        assert [h["accession"] for h in first["hits"]] == [
            h["accession"] for h in second["hits"]
        ]

    @pytest.mark.asyncio
    async def test_failed_shards_are_counted_and_cached_for_an_hour(self, service):
        # A search over every index is thousands of downloads, so repeating all
        # of them on the next request to recover one shard costs far more than
        # it buys. An hour is long enough to stop the repeat and short enough
        # that a transient failure still heals.
        service.get_job_status = AsyncMock(return_value=self._status(2))
        service._download_shard = AsyncMock(
            side_effect=[{"IDX_1": {"q": {"SRR1": 0.9}}}, None, None]
        )

        aggregate = await service._aggregate_shards("job1")

        assert aggregate["shards_failed"] == 1
        service.cache.set.assert_called_once()
        _key, value, ttl = service.cache.set.call_args.args
        assert ttl == CacheTTL.ONE_HOUR
        assert value["shards_failed"] == 1


class TestQueryValidation:
    """One sequence per query -- see the merge note on KmindexQuerySubmission."""

    def test_multi_record_fasta_rejected(self):
        with pytest.raises(ValidationError, match="one sequence per query"):
            KmindexQuerySubmission(
                sequence=">a\nACGT\n>b\nTTTT\n", indexes=["GENOMIC_BCT"]
            )

    def test_single_record_accepted(self):
        submission = KmindexQuerySubmission(
            sequence=">a\nACGT\n", indexes=["GENOMIC_BCT"]
        )
        assert submission.indexes == ["GENOMIC_BCT"]

    def test_headerless_sequence_accepted(self):
        assert KmindexQuerySubmission(sequence="ACGT", indexes=["GENOMIC_BCT"])

    def test_headerless_sequence_gets_a_header(self):
        # kmindex segfaults on a query with no header line, so a bare pasted
        # sequence has to reach Galaxy as a one-record FASTA.
        submission = KmindexQuerySubmission(
            sequence="ACGT\nTTGA\n", indexes=["GENOMIC_BCT"]
        )
        assert submission.sequence == f">{UNNAMED_QUERY}\nACGT\nTTGA\n"

    def test_existing_header_is_kept(self):
        submission = KmindexQuerySubmission(
            sequence="\n>mine\nACGT\n", indexes=["GENOMIC_BCT"]
        )
        assert submission.sequence == ">mine\nACGT\n"

    def test_indented_header_is_kept(self):
        # The form sends the textarea as typed, so a paste can start with
        # spaces before the ">".
        submission = KmindexQuerySubmission(
            sequence="  >mine desc\nACGT\n", indexes=["GENOMIC_BCT"]
        )
        assert submission.sequence == ">mine desc\nACGT\n"
        assert query_bases(submission.sequence) == 4

    def test_the_added_name_reads_as_no_name(self):
        # kmindex reports hits under the header's name. Ours is a placeholder,
        # so the results page falls back to the job id and the assistant hears
        # "unnamed" rather than a name the user never chose.
        shard = {"GENOMIC_VRL": {UNNAMED_QUERY: {"SRR1": 0.9}}}
        _, query_name, *_ = galaxy_service._merge_shard_hits([shard], 0.5)
        assert query_name is None

    def test_a_query_the_user_named_query_keeps_its_name(self):
        shard = {"GENOMIC_VRL": {"query": {"SRR1": 0.9}}}
        _, query_name, *_ = galaxy_service._merge_shard_hits([shard], 0.5)
        assert query_name == "query"

    def test_blank_sequence_gets_no_header(self):
        # A made-up header would hide the blank input from the empty check
        # and send a header alone to Galaxy.
        submission = KmindexQuerySubmission(sequence="  \n", indexes=["GENOMIC_BCT"])
        assert submission.sequence == "  \n"

    def test_an_indented_first_header_does_not_slip_a_second_record_in(self):
        with pytest.raises(ValidationError, match="one sequence per query"):
            KmindexQuerySubmission(sequence="  >a\nAC\n>b\nGT", indexes=["GENOMIC_BCT"])


class TestQueryLengthCap:
    """The UI enforces the same ceiling, but the UI is not the only caller."""

    def test_over_limit_rejected(self):
        with pytest.raises(ValidationError, match="the limit is 5000"):
            KmindexQuerySubmission(
                sequence=">q\n" + "A" * (MAX_QUERY_BASES + 1), indexes=["GENOMIC_BCT"]
            )

    def test_at_limit_accepted(self):
        assert KmindexQuerySubmission(
            sequence=">q\n" + "A" * MAX_QUERY_BASES, indexes=["GENOMIC_BCT"]
        )

    def test_header_and_newlines_do_not_count_toward_the_limit(self):
        """A long header shouldn't push an otherwise-legal query over."""
        wrapped = "\n".join("A" * 60 for _ in range(MAX_QUERY_BASES // 60))
        assert KmindexQuerySubmission(
            sequence=">" + "n" * 200 + "\n" + wrapped, indexes=["GENOMIC_BCT"]
        )

    def test_oversized_payload_rejected_before_parsing(self):
        """max_length guards against a multi-megabyte body reaching the validators."""
        with pytest.raises(ValidationError):
            KmindexQuerySubmission(sequence="A" * 100_000, indexes=["GENOMIC_BCT"])


class TestThreshold:
    """Range and default follow logan-search.org."""

    def test_default_is_half(self):
        submission = KmindexQuerySubmission(sequence="ACGT", indexes=["GENOMIC_BCT"])
        assert submission.threshold == 0.5

    def test_floor_accepted(self):
        assert KmindexQuerySubmission(
            sequence="ACGT", indexes=["GENOMIC_BCT"], threshold=0.25
        )

    def test_below_floor_rejected(self):
        with pytest.raises(ValidationError):
            KmindexQuerySubmission(
                sequence="ACGT", indexes=["GENOMIC_BCT"], threshold=0.2
            )


class TestIndexSelection:
    """kmindex_query's select is multiple="true"; any combination is a job."""

    def test_multiple_indexes_accepted(self):
        submission = KmindexQuerySubmission(
            sequence="ACGT", indexes=["GENOMIC_BCT", "METAGENOMIC_ENV"]
        )
        assert submission.indexes == ["GENOMIC_BCT", "METAGENOMIC_ENV"]

    def test_duplicates_collapse(self):
        """A repeated index would merge its hits into the ranked list twice."""
        submission = KmindexQuerySubmission(
            sequence="ACGT", indexes=["GENOMIC_BCT", "GENOMIC_BCT"]
        )
        assert submission.indexes == ["GENOMIC_BCT"]

    def test_blanks_dropped(self):
        submission = KmindexQuerySubmission(
            sequence="ACGT", indexes=["  GENOMIC_BCT  ", "", "   "]
        )
        assert submission.indexes == ["GENOMIC_BCT"]

    def test_selection_order_preserved(self):
        submission = KmindexQuerySubmission(
            sequence="ACGT", indexes=["METAGENOMIC_ENV", "GENOMIC_BCT"]
        )
        assert submission.indexes == ["METAGENOMIC_ENV", "GENOMIC_BCT"]

    def test_empty_list_rejected(self):
        with pytest.raises(ValidationError):
            KmindexQuerySubmission(sequence="ACGT", indexes=[])

    def test_all_blank_rejected(self):
        with pytest.raises(ValidationError):
            KmindexQuerySubmission(sequence="ACGT", indexes=["", "  "])

    def test_every_registered_index_accepted(self):
        # 109 is the size of the registered list on Galaxy Test (2026-09-10);
        # the point is that nothing in the model bounds it.
        names = [f"IDX_{n}" for n in range(109)]
        submission = KmindexQuerySubmission(sequence="ACGT", indexes=names)
        assert submission.indexes == names


class TestTieBreakIsArchiveNeutral:
    """
    Equal scores are the common case, not an edge case.

    A conserved query against GENOMIC_BCT returned 305,061 hits scoring exactly
    1.0 against a 50,000 cap, so the cap boundary falls inside one tie band and
    the tie-break alone chooses the result set. Ordering by accession orders by
    archive prefix, and the prefix predicts submitting country.
    """

    @staticmethod
    def _status(shard_count):
        outputs = [MagicMock() for _ in range(shard_count)]
        for i, o in enumerate(outputs):
            o.dataset.id = f"ds{i}"
        return MagicMock(
            is_complete=True,
            is_successful=True,
            state="ok",
            outputs=outputs,
            job=None,
        )

    @pytest.mark.asyncio
    async def test_all_archives_survive_a_tie_band(self, service):
        # Every hit scores the same, so ordering is entirely the tie-break.
        # Alphabetically DRR < ERR < SRR, so an accession sort keeps only DRR.
        hits = {}
        for prefix in ("DRR", "ERR", "SRR"):
            for n in range(300):
                hits[f"{prefix}{n:06d}"] = 1.0
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(return_value={"IDX_1": {"q": hits}})

        aggregate = await service._aggregate_shards("job1")

        head = [h["accession"][:3] for h in aggregate["hits"][:300]]
        assert set(head) == {"DRR", "ERR", "SRR"}, (
            f"one archive monopolises the head of the tie band; got {sorted(set(head))}"
        )
        # Proportional to within a wide margin -- this guards against a
        # systematic bias, not against sampling noise.
        for prefix in ("DRR", "ERR", "SRR"):
            assert 50 < head.count(prefix) < 150

    @pytest.mark.asyncio
    async def test_ordering_is_still_deterministic(self, service):
        hits = {f"SRR{n:06d}": 0.5 for n in range(50)}
        service.get_job_status = AsyncMock(return_value=self._status(1))

        service._download_shard = AsyncMock(return_value={"IDX_1": {"q": hits}})
        first = await service._aggregate_shards("job1")
        service._download_shard = AsyncMock(return_value={"IDX_1": {"q": hits}})
        second = await service._aggregate_shards("job1")

        assert [h["accession"] for h in first["hits"]] == [
            h["accession"] for h in second["hits"]
        ]


class TestCapReporting:
    """
    The cap has to be legible from the response, not merely applied.

    One real job matched 1,133,516 accessions against the 50,000 cap. Reporting
    the cap as the hit count presents 4.4% of the answer as the whole of it,
    and a caller has no way to tell that from an uncapped search.
    """

    @staticmethod
    def _status(shard_count):
        outputs = [MagicMock() for _ in range(shard_count)]
        for i, o in enumerate(outputs):
            o.dataset.id = f"ds{i}"
        return MagicMock(
            is_complete=True,
            is_successful=True,
            state="ok",
            outputs=outputs,
            job=None,
        )

    @staticmethod
    def _job(indexes):
        # The shape both real probe jobs came back in: Galaxy echoes the whole
        # db_opts conditional as one JSON string rather than the flat key the
        # job was submitted with.
        return {
            "params": {
                "db_opts": json.dumps(
                    {
                        "__current_case__": 1,
                        "db_opts_selector": "db",
                        "kmindex": indexes,
                    }
                )
            }
        }

    @pytest.mark.asyncio
    async def test_total_matches_exceeds_total_hits_when_truncated(
        self, service, monkeypatch
    ):
        # Shrink the cap rather than build 50,001 hits; the reporting is what's
        # under test, not the constant.
        monkeypatch.setattr(galaxy_service, "KMINDEX_MAX_HITS", 10)
        service.gi.jobs.show_job = MagicMock(return_value=self._job(["GENOMIC_BCT"]))
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={
                "GENOMIC_BCT_10_null": {"q": {f"SRR{n:06d}": 1.0 for n in range(25)}}
            }
        )

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        assert results.truncated is True
        # total_hits is what's pageable, so it stays post-cap.
        assert results.total_hits == 10
        assert results.total_matches == 25

    @pytest.mark.asyncio
    async def test_total_matches_equals_total_hits_when_not_truncated(self, service):
        service.gi.jobs.show_job = MagicMock(return_value=self._job(["GENOMIC_BCT"]))
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={
                "GENOMIC_BCT_10_null": {"q": {f"SRR{n:06d}": 1.0 for n in range(25)}}
            }
        )

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        assert results.truncated is False
        assert results.total_matches == results.total_hits == 25

    @pytest.mark.asyncio
    async def test_per_index_counts_sum_to_the_totals(self, service, monkeypatch):
        monkeypatch.setattr(galaxy_service, "KMINDEX_MAX_HITS", 10)
        # The big index outscores the small one throughout, which is what a
        # single global score sort does to a small index in practice.
        big = {f"SRR{n:06d}": 0.9 for n in range(20)}
        small = {f"ERR{n:06d}": 0.2 for n in range(8)}
        service.gi.jobs.show_job = MagicMock(
            return_value=self._job(["GENOMIC_BCT", "METATRANSCRIPTOMIC_BCT"])
        )
        service.get_job_status = AsyncMock(return_value=self._status(2))
        service._download_shard = AsyncMock(
            side_effect=[
                {"GENOMIC_BCT_2": {"q": big}},
                {"METATRANSCRIPTOMIC_BCT_31": {"q": small}},
            ]
        )

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        assert results.total_matches == 28
        assert (
            sum(s.hits_before_cap for s in results.per_index) == results.total_matches
        )
        assert sum(s.hits_after_cap for s in results.per_index) == results.total_hits

        by_index = {s.index: s for s in results.per_index}
        assert by_index["GENOMIC_BCT"].hits_before_cap == 20
        assert by_index["METATRANSCRIPTOMIC_BCT"].hits_before_cap == 8
        # The small index contributed nothing pageable, which is exactly the
        # thing the breakdown exists to say out loud.
        assert by_index["METATRANSCRIPTOMIC_BCT"].hits_after_cap == 0


class TestSubmittedIndexNames:
    """
    The submitted list is read off the job, so every shape it arrives in counts.

    Both real probe jobs echoed the db_opts conditional as one JSON string
    carrying a list, but the flat key is what the job is submitted with and a
    select that took one value can come back as a bare name.
    """

    def test_nested_json_encoded_section(self):
        params = {
            "db_opts": json.dumps(
                {
                    "__current_case__": 1,
                    "db_opts_selector": "db",
                    "kmindex": ["GENOMIC_BCT", "METATRANSCRIPTOMIC_BCT"],
                }
            )
        }

        assert _submitted_index_names(params) == [
            "GENOMIC_BCT",
            "METATRANSCRIPTOMIC_BCT",
        ]

    def test_nested_section_already_decoded(self):
        params = {"db_opts": {"kmindex": ["GENOMIC_BCT"]}}

        assert _submitted_index_names(params) == ["GENOMIC_BCT"]

    def test_flat_key_carrying_a_list(self):
        params = {"db_opts|kmindex": ["GENOMIC_BCT", "GENOMIC_VRL"]}

        assert _submitted_index_names(params) == ["GENOMIC_BCT", "GENOMIC_VRL"]

    def test_single_index_echoed_as_a_bare_string(self):
        assert _submitted_index_names({"db_opts|kmindex": "GENOMIC_BCT"}) == [
            "GENOMIC_BCT"
        ]

    def test_json_encoded_list_under_the_flat_key(self):
        params = {"db_opts|kmindex": '["GENOMIC_BCT", "GENOMIC_VRL"]'}

        assert _submitted_index_names(params) == ["GENOMIC_BCT", "GENOMIC_VRL"]

    def test_blanks_dropped(self):
        params = {"db_opts|kmindex": ["  GENOMIC_BCT  ", "", "   "]}

        assert _submitted_index_names(params) == ["GENOMIC_BCT"]

    def test_unreadable_params_are_none_not_an_empty_selection(self):
        # None rather than [], because the caller decides whether to cache on
        # exactly this distinction: [] is a selection that named nothing, while
        # None is "this job carries no readable selection".
        assert _submitted_index_names(None) is None
        assert _submitted_index_names({}) is None
        assert _submitted_index_names({"db_opts": "not json"}) is None
        assert _submitted_index_names({"db_opts|kmindex": {"unexpected": 1}}) is None

    def test_histdb_job_carrying_no_kmindex_key_is_unreadable(self):
        # The tool's db_opts conditional has a second case: a user-supplied
        # index file, which carries no kmindex key at all. The results endpoint
        # accepts an arbitrary job id, so this shape is reachable rather than
        # hypothetical -- and it used to parse as [].
        params = {
            "db_opts": json.dumps(
                {
                    "__current_case__": 0,
                    "db_opts_selector": "histdb",
                    "histdb": {"values": [{"id": "abc123", "src": "hda"}]},
                }
            )
        }

        assert _submitted_index_names(params) is None

    def test_an_explicitly_empty_selection_is_readable_and_empty(self):
        # Parsed, so it is a list -- the other half of the distinction above.
        assert _submitted_index_names({"db_opts|kmindex": []}) == []
        assert _submitted_index_names({"db_opts|kmindex": ["  ", ""]}) == []


class TestIndexAttribution:
    """
    Whose hits the cap dropped, answered from the job's own submitted list.

    Shard keys are the only per-hit provenance kmindex gives us, so attribution
    is a name match -- and the names have to come from the job rather than from
    a live tool lookup, which needs a history and answers for the instance's
    configuration today rather than for this job.
    """

    @staticmethod
    def _status(shard_count):
        outputs = [MagicMock() for _ in range(shard_count)]
        for i, o in enumerate(outputs):
            o.dataset.id = f"ds{i}"
        return MagicMock(
            is_complete=True,
            is_successful=True,
            state="ok",
            outputs=outputs,
            job=None,
        )

    @staticmethod
    def _job(indexes):
        return {
            "params": {
                "db_opts": json.dumps(
                    {
                        "__current_case__": 1,
                        "db_opts_selector": "db",
                        "kmindex": indexes,
                    }
                )
            }
        }

    @pytest.mark.asyncio
    async def test_attribution_handles_all_three_shard_key_forms(self, service):
        # One job emitted "GENOMIC_BCT_10_null", "GENOMIC_BCT_2" and
        # "GENOMIC_BCT_21_0" side by side, and index names contain underscores,
        # so nothing but a match against the submitted names recovers the index.
        service.gi.jobs.show_job = MagicMock(
            return_value=self._job(["GENOMIC_BCT", "METATRANSCRIPTOMIC_BCT"])
        )
        service.get_job_status = AsyncMock(return_value=self._status(4))
        service._download_shard = AsyncMock(
            side_effect=[
                {"GENOMIC_BCT_10_null": {"q": {"SRR1": 0.9}}},
                {"GENOMIC_BCT_2": {"q": {"SRR2": 0.9}}},
                {"GENOMIC_BCT_21_0": {"q": {"SRR3": 0.9}}},
                {"METATRANSCRIPTOMIC_BCT_10": {"q": {"SRR4": 0.9}}},
            ]
        )

        aggregate = await service._aggregate_shards("job1")

        counts = {s["index"]: s["hits_before_cap"] for s in aggregate["per_index"]}
        assert counts == {"GENOMIC_BCT": 3, "METATRANSCRIPTOMIC_BCT": 1}

    @pytest.mark.asyncio
    async def test_longest_index_name_wins_the_shard(self, service):
        # METATRANSCRIPTOMIC_BCT's shards must not be claimed by a shorter name
        # that happens to prefix it.
        service.gi.jobs.show_job = MagicMock(
            return_value=self._job(["METATRANSCRIPTOMIC", "METATRANSCRIPTOMIC_BCT"])
        )
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={"METATRANSCRIPTOMIC_BCT_31": {"q": {"SRR1": 0.9}}}
        )

        aggregate = await service._aggregate_shards("job1")

        counts = {s["index"]: s["hits_before_cap"] for s in aggregate["per_index"]}
        assert counts == {"METATRANSCRIPTOMIC_BCT": 1, "METATRANSCRIPTOMIC": 0}

    @pytest.mark.asyncio
    async def test_submitted_index_that_matched_nothing_still_gets_a_row(self, service):
        # The eight-index job searched METAGENOMIC_UNKNOWN and the cap took all
        # 39 of its hits. Dropping the row entirely makes "I added an index and
        # got nothing back" indistinguishable from never having searched it --
        # which is the case this breakdown exists to expose.
        service.gi.jobs.show_job = MagicMock(
            return_value=self._job(["GENOMIC_BCT", "METAGENOMIC_UNKNOWN"])
        )
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={"GENOMIC_BCT_2": {"q": {"SRR1": 0.9}}}
        )

        aggregate = await service._aggregate_shards("job1")

        assert aggregate["per_index"] == [
            {"hits_after_cap": 1, "hits_before_cap": 1, "index": "GENOMIC_BCT"},
            {
                "hits_after_cap": 0,
                "hits_before_cap": 0,
                "index": "METAGENOMIC_UNKNOWN",
            },
        ]
        assert (
            sum(s["hits_before_cap"] for s in aggregate["per_index"])
            == aggregate["total_matches"]
        )

    @pytest.mark.asyncio
    async def test_shard_matching_no_submitted_name_is_named_not_dropped(self, service):
        # The breakdown is only worth trusting if it accounts for every row, so
        # a shard we can't place has to show up rather than shrink the totals.
        service.gi.jobs.show_job = MagicMock(return_value=self._job(["GENOMIC_BCT"]))
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={"MYSTERY_9": {"q": {"SRR1": 0.9, "SRR2": 0.8}}}
        )

        aggregate = await service._aggregate_shards("job1")

        counts = {s["index"]: s["hits_before_cap"] for s in aggregate["per_index"]}
        assert counts == {KMINDEX_UNATTRIBUTED: 2, "GENOMIC_BCT": 0}
        assert (
            sum(s["hits_before_cap"] for s in aggregate["per_index"])
            == aggregate["total_matches"]
        )

    @pytest.mark.asyncio
    async def test_unreadable_submitted_list_is_not_cached(self, service):
        # Everything lands in the unattributed bucket, which is honest but not
        # worth keeping for a day beside a hit list that is otherwise fine --
        # there would be no way to refresh it.
        service.gi.jobs.show_job = MagicMock(side_effect=RuntimeError("no galaxy"))
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={"GENOMIC_BCT_2": {"q": {"SRR1": 0.9}}}
        )

        aggregate = await service._aggregate_shards("job1")

        assert [s["index"] for s in aggregate["per_index"]] == [KMINDEX_UNATTRIBUTED]
        service.cache.set.assert_not_called()

    @pytest.mark.asyncio
    async def test_histdb_job_is_not_cached_as_all_unattributed(self, service):
        """A job whose parameters carry no kmindex key must not be cached.

        The names used to come back as [] for every shape that could not be
        parsed, which sailed past the `is None` guard and wrote a
        100%-(unattributed) breakdown with a one-day TTL and no refresh path --
        precisely the state that guard exists to prevent.
        """
        service.gi.jobs.show_job = MagicMock(
            return_value={
                "params": {
                    "db_opts": json.dumps(
                        {
                            "__current_case__": 0,
                            "db_opts_selector": "histdb",
                            "histdb": {"values": [{"id": "abc123", "src": "hda"}]},
                        }
                    )
                }
            }
        )
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={"GENOMIC_BCT_2": {"q": {"SRR1": 1.0, "SRR2": 0.9}}}
        )

        aggregate = await service._aggregate_shards("job1")

        # Still served: the hits are real, only the attribution is unknown.
        assert [s["index"] for s in aggregate["per_index"]] == [KMINDEX_UNATTRIBUTED]
        assert aggregate["total_matches"] == 2
        # But not frozen that way for a day.
        service.cache.set.assert_not_called()

    @pytest.mark.asyncio
    async def test_readable_but_empty_selection_with_hits_is_not_cached(self, service):
        # Distinguishable from unreadable, but it still attributes every hit to
        # nothing, which is the same unrefreshable state -- so the same refusal.
        service.gi.jobs.show_job = MagicMock(
            return_value={"params": {"db_opts|kmindex": []}}
        )
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={"GENOMIC_BCT_2": {"q": {"SRR1": 1.0}}}
        )

        aggregate = await service._aggregate_shards("job1")

        assert [s["index"] for s in aggregate["per_index"]] == [KMINDEX_UNATTRIBUTED]
        service.cache.set.assert_not_called()

    @pytest.mark.asyncio
    async def test_results_path_creates_no_history(self, service):
        # Reading the tool's option list needs a history, and that lookup's
        # error path creates a fresh timestamped one on every call. A results
        # read is not allowed to write to Galaxy.
        service.gi.jobs.show_job = MagicMock(return_value=self._job(["GENOMIC_BCT"]))
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={"GENOMIC_BCT_2": {"q": {"SRR1": 0.9}}}
        )

        results = await service.get_kmindex_results("job1")

        assert [s.index for s in results.per_index] == ["GENOMIC_BCT"]
        service.gi.histories.create_history.assert_not_called()
        service.gi.histories.get_histories.assert_not_called()
        service.gi.tools.build.assert_not_called()


class TestVersionedAggregateCacheKey:
    """
    An aggregate cached before the breakdown existed has to read as a miss.

    clear_caches() does not reach this namespace and the entries live a day, so
    after a deploy the only thing standing between a warm pre-change entry and
    a response claiming 50,000 matches with none of them missing is the key.
    """

    @staticmethod
    def _status(shard_count):
        outputs = [MagicMock() for _ in range(shard_count)]
        for i, o in enumerate(outputs):
            o.dataset.id = f"ds{i}"
        return MagicMock(
            is_complete=True,
            is_successful=True,
            state="ok",
            outputs=outputs,
            job=None,
        )

    @staticmethod
    def _job(indexes):
        return {
            "params": {
                "db_opts": json.dumps(
                    {
                        "__current_case__": 1,
                        "db_opts_selector": "db",
                        "kmindex": indexes,
                    }
                )
            }
        }

    @pytest.mark.parametrize(
        "stale_key",
        # Every prefix that has ever been written. v2 is the one that matters
        # now: it carries a correct hit list and no geography at all, so
        # reading it back would render an empty world map as a fact about the
        # cohort rather than about the cache.
        ["galaxy:kmindex_agg:job1", "galaxy:kmindex_agg:v2:job1"],
    )
    @pytest.mark.asyncio
    async def test_pre_version_entry_is_a_miss_and_is_recomputed(
        self, service, stale_key
    ):
        stale = {
            "hits": [{"accession": "SRR9", "score": 0.9, "shard": "GENOMIC_BCT_2"}],
            "query_name": "q",
            "shards_failed": 0,
            "shards_searched": 1,
            "shards_with_hits": 1,
            "truncated": True,
        }
        store = {stale_key: stale}
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))
        service.cache.set = AsyncMock(
            side_effect=lambda key, value, ttl: store.__setitem__(key, value)
        )
        service.cache.delete = AsyncMock(side_effect=lambda key: store.pop(key, None))
        service.gi.jobs.show_job = MagicMock(return_value=self._job(["GENOMIC_BCT"]))
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={"GENOMIC_BCT_2": {"q": {"SRR1": 0.9, "SRR2": 0.8}}}
        )

        results = await service.get_kmindex_results("job1")

        # The stale entry is untouched and the recomputed one lands beside it.
        assert store[stale_key] is stale
        assert "galaxy:kmindex_agg:v4:job1" in store
        # Recomputed, so the pre-cap count is real rather than the cap restated.
        assert results.total_matches == results.total_hits == 2
        assert results.truncated is False
        assert [s.index for s in results.per_index] == ["GENOMIC_BCT"]


def _cohort_payload(total: int, in_mirror: int) -> dict:
    """A cohort shaped like the mirror really returns one.

    Counts reconcile the way the real query guarantees -- values + other +
    unknown == in_mirror on every facet -- and the country facet carries SRA's
    'uncalculated' sentinel in `unknown` rather than as a value, which is the
    thing that would otherwise render as a top-three country.

    @param total: hits before the cap, i.e. total_matches.
    @param in_mirror: how many of those the mirror knows.
    @returns: the cohort dict as the mirror service hands it over.
    """
    return {
        "bioprojects": 19014,
        "countries": 186,
        "facets": [
            {
                "name": "country",
                "other": 4,
                "unknown": 6,
                "values": [
                    {"count": in_mirror - 12, "value": "USA"},
                    {"count": 2, "value": "United Kingdom"},
                ],
            },
            {
                "name": "platform",
                "other": 0,
                "unknown": 0,
                "values": [{"count": in_mirror, "value": "ILLUMINA"}],
            },
        ],
        "in_mirror": in_mirror,
        "organisms": 10927,
        "studies": 19148,
        "top_organisms": [{"count": in_mirror, "value": "Salmonella enterica"}],
        "total": total,
    }


def _geography_payload(in_mirror: int) -> dict:
    """Geography shaped like the mirror really returns it.

    The parts reconcile the way the real query guarantees -- drawn +
    unplaceable + unknown == in_mirror -- and both kinds of unplaceable are
    present: Singapore, which is a country with no shape at 1:110m, and
    Borneo, which is not a country.

    Coordinates cut across that split rather than being a subset of it: the
    Pittsburgh point is an institutional default in a country that is drawn,
    and null island has no country at all.

    @param in_mirror: matched accessions the mirror knows.
    @returns: the geography dict as the mirror service hands it over.
    """
    # 2 runs with no country, 3 from Singapore (a country with no shape at
    # 1:110m) and 2 from Borneo (not a country at all); the rest drawable.
    drawn = in_mirror - 7
    return {
        "countries": [
            {
                "count": drawn,
                "iso_a3": "USA",
                "iso_n3": "840",
                "value": "United States of America",
            }
        ],
        "in_mirror": in_mirror,
        "recorded": in_mirror - 2,
        "unknown": 2,
        "unmapped_countries": [
            {"count": 3, "value": "Singapore"},
            {"count": 2, "value": "Borneo"},
        ],
        "located": 5,
        "locations": [
            {"avg_score": 0.71, "lat": 40.4406, "lon": -79.9959, "n": 3},
            {"avg_score": 0.63, "lat": 0.0, "lon": 0.0, "n": 2},
        ],
        "locations_precision": None,
        "locations_total": 2,
        "locations_truncated": 0,
    }


def duckdb_binder_error() -> Exception:
    """The shape a mirror on an older schema fails with, every single call."""
    return RuntimeError(
        'Binder Error: Referenced column "geo_loc_name_country_calc" not found'
    )


class TestCohortOverTheFullHitSet:
    """
    The cohort has to describe the query, not the cap.

    The visible rows are the top of a global score sort, so counting them
    counts the truncation: on the real 1,133,516-hit job the surviving 50,000
    reported E. coli first at 70.2% when the true leader was Salmonella
    enterica at 29.2% -- which the capped set does not contain at all -- and
    947 organisms where the full set has 10,927.
    """

    @staticmethod
    def _status(shard_count):
        outputs = [MagicMock() for _ in range(shard_count)]
        for i, o in enumerate(outputs):
            o.dataset.id = f"ds{i}"
        return MagicMock(
            is_complete=True,
            is_successful=True,
            state="ok",
            outputs=outputs,
            job=None,
        )

    @staticmethod
    def _job(indexes):
        return {
            "params": {
                "db_opts": json.dumps(
                    {
                        "__current_case__": 1,
                        "db_opts_selector": "db",
                        "kmindex": indexes,
                    }
                )
            }
        }

    def _mirror(self, service, cohort=None, side_effect=None):
        """Attach a stub SRA mirror to `service`.

        @param service: the GalaxyService under test.
        @param cohort: dict the mirror returns for the full hit set.
        @param side_effect: raise this instead, to model a broken read.
        @returns: the stub, so a test can inspect the call it received.
        """
        mirror = MagicMock()
        mirror.is_available = MagicMock(return_value=True)
        mirror.has_capability = MagicMock(return_value=True)
        mirror.cohort_for_accessions = MagicMock(
            return_value=cohort, side_effect=side_effect
        )
        mirror.geography_for_hits = MagicMock(
            return_value=_geography_payload(24) if cohort else None
        )
        service.sra_mirror = mirror
        return mirror

    def _wire(self, service, hits=25):
        """Point the service at one shard carrying `hits` equal-scoring hits."""
        service.gi.jobs.show_job = MagicMock(return_value=self._job(["GENOMIC_BCT"]))
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={
                "GENOMIC_BCT_10_null": {"q": {f"SRR{n:06d}": 1.0 for n in range(hits)}}
            }
        )

    @pytest.mark.asyncio
    async def test_cohort_is_computed_from_every_hit_not_the_capped_page(
        self, service, monkeypatch
    ):
        monkeypatch.setattr(galaxy_service, "KMINDEX_MAX_HITS", 10)
        mirror = self._mirror(service, _cohort_payload(total=25, in_mirror=24))
        self._wire(service, hits=25)

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        # The whole point: the mirror saw all 25, not the 10 that survived.
        (accessions,) = mirror.cohort_for_accessions.call_args.args
        assert len(accessions) == 25
        assert results.total_hits == 10
        assert results.cohort.total == results.total_matches == 25

    @pytest.mark.asyncio
    async def test_cohort_facets_reconcile_on_the_wire(self, service):
        self._mirror(service, _cohort_payload(total=25, in_mirror=24))
        self._wire(service, hits=25)

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        for facet in results.cohort.facets:
            listed = sum(v.count for v in facet.values)
            assert listed + facet.other + facet.unknown == results.cohort.in_mirror
        country = next(f for f in results.cohort.facets if f.name == "country")
        assert "uncalculated" not in [v.value for v in country.values]

    @pytest.mark.asyncio
    async def test_no_mirror_yields_no_cohort_and_still_caches(self, service):
        service.sra_mirror = None
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        assert results.cohort is None
        # A missing mirror is a steady state, not a transient failure -- there
        # is nothing to retry, so the hit list is still worth caching.
        service.cache.set.assert_called_once()

    @pytest.mark.asyncio
    async def test_unavailable_mirror_yields_no_cohort(self, service):
        mirror = MagicMock()
        mirror.is_available = MagicMock(return_value=False)
        service.sra_mirror = mirror
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")

        assert service._page_kmindex(aggregate, "job1", 5, 0).cohort is None
        mirror.cohort_for_accessions.assert_not_called()

    @pytest.mark.asyncio
    async def test_capability_the_mirror_cannot_serve_is_skipped_not_attempted(
        self, service
    ):
        # A mirror older than the query is a steady state, not a transient
        # failure: the columns are not going to appear between polls. Skip the
        # read, cache for a day, and do not spend an hourly re-aggregation on
        # a query that cannot succeed.
        mirror = self._mirror(service, _cohort_payload(total=5, in_mirror=5))
        mirror.has_capability = MagicMock(
            side_effect=lambda capability: capability != "cohort"
        )
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")

        assert service._page_kmindex(aggregate, "job1", 5, 0).cohort is None
        mirror.cohort_for_accessions.assert_not_called()
        _key, _value, ttl = service.cache.set.call_args.args
        assert ttl == galaxy_service.KMINDEX_AGG_TTL

    @pytest.mark.asyncio
    async def test_failed_cohort_read_still_caches_the_correct_hit_list(self, service):
        self._mirror(service, side_effect=RuntimeError("mirror read failed"))
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        # Nothing partial is served...
        assert results.cohort is None
        # ...but the hit list, the breakdown and total_matches are all correct.
        # The cohort is an optional enrichment, so letting it veto the cache of
        # a correct result would invert the cost -- see the re-aggregation test
        # below for what that cost actually is.
        service.cache.set.assert_called_once()
        _key, _value, ttl = service.cache.set.call_args.args
        # Short, so the read is retried rather than abandoned for a day.
        assert ttl == CacheTTL.ONE_HOUR

    @pytest.mark.asyncio
    async def test_deterministic_cohort_failure_aggregates_once_not_per_request(
        self, service
    ):
        """A cohort read that fails the same way every time must not re-download
        every shard on every poll.

        Deterministic causes are reachable. The one that produced this test --
        a mirror whose schema predates a column the query names -- is now
        caught at startup by the per-capability column check, so it never
        reaches the query. What that check cannot see remains: a corrupt page,
        a revoked file handle, a duckdb version disagreement. Every results
        poll and every page click would otherwise re-download all 84 shard
        datasets from Galaxy, each time taking one of the few merge slots.
        """
        store = {}
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))
        service.cache.set = AsyncMock(
            side_effect=lambda key, value, ttl: store.__setitem__(key, value)
        )
        service.cache.delete = AsyncMock(side_effect=lambda key: store.pop(key, None))
        mirror = self._mirror(
            service,
            side_effect=duckdb_binder_error(),
        )
        self._wire(service, hits=5)

        for _ in range(3):
            results = await service.get_kmindex_results("job1")

        # The hit list is still correct and still served, just without a cohort.
        assert results.cohort is None
        assert results.total_matches == 5
        # One aggregation for three polls: the failure is retried on a timer,
        # not on every request.
        assert service._download_shard.await_count == 1
        assert mirror.cohort_for_accessions.call_count == 1

    @pytest.mark.asyncio
    async def test_cohort_survives_the_cache_round_trip(self, service):
        store = {}
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))
        service.cache.set = AsyncMock(
            side_effect=lambda key, value, ttl: store.__setitem__(key, value)
        )
        service.cache.delete = AsyncMock(side_effect=lambda key: store.pop(key, None))
        mirror = self._mirror(service, _cohort_payload(total=5, in_mirror=5))
        self._wire(service, hits=5)

        first = await service.get_kmindex_results("job1")
        second = await service.get_kmindex_results("job1")

        assert first.cohort == second.cohort
        # The mirror is only asked once: the second call reads the cached
        # aggregate, which is the only place the cohort still exists.
        assert mirror.cohort_for_accessions.call_count == 1

    @pytest.mark.asyncio
    async def test_aggregate_cached_before_cohorts_reads_as_no_cohort(self, service):
        # A v2 entry written before this existed is not wrong, just silent --
        # so it stays readable rather than forcing every warm job to
        # re-download its shards from a rate-limited Galaxy.
        aggregate = {
            "hits": [{"accession": "SRR9", "score": 0.9, "shard": "GENOMIC_BCT_2"}],
            "per_index": [
                {"hits_after_cap": 1, "hits_before_cap": 1, "index": "GENOMIC_BCT"}
            ],
            "query_name": "q",
            "shards_failed": 0,
            "shards_searched": 1,
            "shards_with_hits": 1,
            "total_matches": 1,
            "truncated": False,
        }

        results = service._page_kmindex(aggregate, "job1", 5, 0)

        assert results.cohort is None
        assert results.total_matches == 1


class TestGeographyInTheAggregationWindow:
    """Geography is computed where the cohort and the export are, and for the
    same reason: the pre-cap hit list exists in that window and nowhere else.

    After aggregation returns, the aggregate holds 50,000 hits and the other
    million are only recoverable by re-downloading 84-280 shard datasets from
    a rate-limited Galaxy behind a process-wide lock.
    """

    _status = staticmethod(TestCohortOverTheFullHitSet._status)
    _job = staticmethod(TestCohortOverTheFullHitSet._job)
    _mirror = TestCohortOverTheFullHitSet._mirror
    _wire = TestCohortOverTheFullHitSet._wire

    @pytest.mark.asyncio
    async def test_geography_is_computed_from_every_hit_not_the_capped_page(
        self, service, monkeypatch
    ):
        monkeypatch.setattr(galaxy_service, "KMINDEX_MAX_HITS", 10)
        mirror = self._mirror(service, _cohort_payload(total=25, in_mirror=24))
        self._wire(service, hits=25)

        aggregate = await service._aggregate_shards("job1")

        # Hits rather than accessions, because the point layer colours by
        # score and the score only exists on the hit.
        (hits,) = mirror.geography_for_hits.call_args.args
        assert len(hits) == 25
        assert {"accession", "score"} <= set(hits[0])
        assert aggregate["geography"]["in_mirror"] == 24

    @pytest.mark.asyncio
    async def test_no_mirror_yields_no_geography_and_still_caches(self, service):
        service.sra_mirror = None
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")

        assert aggregate["geography"] is None
        service.cache.set.assert_called_once()

    @pytest.mark.asyncio
    async def test_geography_closes_alone_when_the_mirror_is_behind(self, service):
        # The live case for a phase 1 deploy that lands ahead of a mirror
        # rebuild. Geography goes dark; the cohort and the export do not.
        mirror = self._mirror(service, _cohort_payload(total=5, in_mirror=5))
        mirror.has_capability = MagicMock(
            side_effect=lambda capability: capability != "geography"
        )
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")

        assert aggregate["geography"] is None
        mirror.geography_for_hits.assert_not_called()
        assert aggregate["cohort"]["in_mirror"] == 5
        mirror.cohort_for_accessions.assert_called_once()
        # A steady state, so it is cached for a day rather than retried hourly.
        _key, _value, ttl = service.cache.set.call_args.args
        assert ttl == galaxy_service.KMINDEX_AGG_TTL

    @pytest.mark.asyncio
    async def test_a_broken_geography_read_shortens_the_ttl_like_the_cohort(
        self, service
    ):
        mirror = self._mirror(service, _cohort_payload(total=5, in_mirror=5))
        mirror.geography_for_hits = MagicMock(
            side_effect=RuntimeError("geography read failed")
        )
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")

        # The hit list and the cohort are both correct and both still served.
        assert aggregate["geography"] is None
        assert aggregate["cohort"]["in_mirror"] == 5
        assert aggregate["total_matches"] == 5
        service.cache.set.assert_called_once()
        _key, _value, ttl = service.cache.set.call_args.args
        assert ttl == CacheTTL.ONE_HOUR

    @pytest.mark.asyncio
    async def test_a_broken_read_is_reported_with_the_error_that_broke_it(
        self, service, caplog
    ):
        mirror = self._mirror(service, _cohort_payload(total=5, in_mirror=5))
        broken = RuntimeError("geography read failed")
        mirror.geography_for_hits = MagicMock(side_effect=broken)
        self._wire(service, hits=5)

        with caplog.at_level(logging.ERROR, logger=galaxy_service.logger.name):
            await service._aggregate_shards("job1")

        # One event for the degraded aggregate, with the failure on it. Logged
        # only as a warning, the cause reached Sentry as a breadcrumb and the
        # event itself said no more than "geography query failed".
        (record,) = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert "geography query failed" in record.getMessage()
        assert record.exc_info[1] is broken

    @pytest.mark.asyncio
    async def test_two_broken_reads_are_one_event_carrying_the_first(
        self, service, caplog
    ):
        cohort_broken = RuntimeError("cohort read failed")
        mirror = self._mirror(service, side_effect=cohort_broken)
        mirror.geography_for_hits = MagicMock(
            side_effect=RuntimeError("geography read failed")
        )
        self._wire(service, hits=5)

        with caplog.at_level(logging.ERROR, logger=galaxy_service.logger.name):
            await service._aggregate_shards("job1")

        (record,) = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert "cohort query and geography query failed" in record.getMessage()
        assert record.exc_info[1] is cohort_broken

    @pytest.mark.parametrize(
        "problem, message",
        [
            ("index list unreadable", "index list unreadable"),
            ("index list empty", "index list parsed as empty"),
            ("shard failed", "1/2 shards failed to download"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_broken_read_rides_on_the_event_when_the_hit_list_is_wrong_too(
        self, service, caplog, monkeypatch, problem, message
    ):
        # Each of these logs its own error and skips the branch that names
        # degraded reads, so that event is the only one there is.
        mirror = self._mirror(service, _cohort_payload(total=5, in_mirror=5))
        broken = RuntimeError("geography read failed")
        mirror.geography_for_hits = MagicMock(side_effect=broken)
        self._wire(service, hits=5)
        if problem == "index list unreadable":
            service.gi.jobs.show_job = MagicMock(return_value={"params": {}})
        elif problem == "index list empty":
            service.gi.jobs.show_job = MagicMock(return_value=self._job([]))
        else:
            # The second shard fails on the first pass and on the retry sweep.
            monkeypatch.setattr(galaxy_service, "KMINDEX_RETRY_SWEEP_DELAY", 0)
            shard = service._download_shard.return_value
            service.get_job_status = AsyncMock(return_value=self._status(2))
            service._download_shard = AsyncMock(side_effect=[shard, None, None])

        with caplog.at_level(logging.ERROR, logger=galaxy_service.logger.name):
            await service._aggregate_shards("job1")

        (record,) = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert message in record.getMessage()
        assert record.exc_info[1] is broken

    @pytest.mark.asyncio
    async def test_a_wider_mirror_invalidates_what_the_narrow_one_cached(self, service):
        """The rollout this whole mechanism exists to serve.

        A capability the mirror cannot answer is skipped, and the aggregate is
        cached for a day -- right, while that process runs, since a file
        cannot grow a column underneath it. But the window it is right in ends
        with a restart onto the rebuilt mirror, and keyed on job id alone
        every aggregate computed during the window would go on serving without
        geography for up to 24 hours after the mirror that has it went live.
        The mirror's capability fingerprint is in the key, so that restart is
        a miss.
        """
        store = {}
        service.cache.make_key = MagicMock(
            # Only the aggregate is keyed on the mirror too; keep the KeyError
            # that says its fingerprint is in the key.
            side_effect=lambda prefix, params: (
                f"{prefix}:{params['job_id']}:{params['mirror']}"
                if prefix == KMINDEX_AGG_CACHE_PREFIX
                else f"{prefix}:{params['job_id']}"
            )
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))
        service.cache.set = AsyncMock(
            side_effect=lambda key, value, ttl: store.__setitem__(key, value)
        )
        service.cache.delete = AsyncMock(side_effect=lambda key: store.pop(key, None))

        narrow = self._mirror(service, _cohort_payload(total=5, in_mirror=5))
        narrow.has_capability = MagicMock(
            side_effect=lambda capability: capability != "geography"
        )
        narrow.capability_fingerprint = MagicMock(return_value="3:cohort+export")
        self._wire(service, hits=5)

        first = await service.get_kmindex_results("job1")
        assert first.geography is None
        # Cached for a day, because nothing about it is going to change while
        # this process is up.
        (_key, _value, ttl) = service.cache.set.call_args.args
        assert ttl == galaxy_service.KMINDEX_AGG_TTL

        # The mirror is rebuilt and the backend restarts onto it.
        wide = self._mirror(service, _cohort_payload(total=5, in_mirror=5))
        wide.capability_fingerprint = MagicMock(
            return_value="6:cohort+export+geography"
        )
        second = await service.get_kmindex_results("job1")

        assert second.geography is not None
        assert wide.geography_for_hits.called
        # The old entry is left alone rather than overwritten -- a rollback to
        # the narrow mirror finds its own aggregate still warm.
        assert len(store) == 2

    @pytest.mark.asyncio
    async def test_the_same_mirror_keeps_serving_one_cached_aggregate(self, service):
        # The fingerprint must not churn the key on its own; only a genuine
        # change of mirror may cost a re-aggregation.
        store = {}
        service.cache.make_key = MagicMock(
            # Only the aggregate is keyed on the mirror too; keep the KeyError
            # that says its fingerprint is in the key.
            side_effect=lambda prefix, params: (
                f"{prefix}:{params['job_id']}:{params['mirror']}"
                if prefix == KMINDEX_AGG_CACHE_PREFIX
                else f"{prefix}:{params['job_id']}"
            )
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))
        service.cache.set = AsyncMock(
            side_effect=lambda key, value, ttl: store.__setitem__(key, value)
        )
        service.cache.delete = AsyncMock(side_effect=lambda key: store.pop(key, None))
        mirror = self._mirror(service, _cohort_payload(total=5, in_mirror=5))
        mirror.capability_fingerprint = MagicMock(return_value="3:cohort+geography")
        self._wire(service, hits=5)

        await service.get_kmindex_results("job1")
        await service.get_kmindex_results("job1")

        assert len(store) == 1
        assert service._download_shard.await_count == 1

    @pytest.mark.asyncio
    async def test_geography_reaches_the_response_model_intact(self, service):
        mirror = self._mirror(service, _cohort_payload(total=25, in_mirror=24))
        self._wire(service, hits=25)

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        assert results.geography is not None
        assert results.geography.in_mirror == results.cohort.in_mirror == 24
        drawn = sum(c.count for c in results.geography.countries)
        unplaceable = sum(c.count for c in results.geography.unmapped_countries)
        assert drawn + unplaceable + results.geography.unknown == 24
        # The numeric id is what the choropleth joins on, so it has to survive
        # serialization rather than being reconstructed in the browser.
        assert results.geography.countries[0].iso_n3 == "840"
        # The point layer reaches the model with its own denominator: five
        # runs carry a position, out of the same 24 the countries are out of,
        # and nothing about that is derivable from `recorded`.
        assert results.geography.located == 5
        assert results.geography.locations[0].n == 3
        assert results.geography.locations[0].avg_score == 0.71
        assert results.geography.locations_precision is None
        assert results.geography.locations_truncated == 0
        assert mirror.geography_for_hits.called

    @pytest.mark.asyncio
    async def test_an_aggregate_without_geography_reads_as_absent(self, service):
        # Belt and braces behind the v3 prefix: even if such an entry existed,
        # it must read as "no geography here", not as a shell of zeroes.
        aggregate = {
            "hits": [{"accession": "SRR9", "score": 0.9, "shard": "GENOMIC_BCT_2"}],
            "per_index": [
                {"hits_after_cap": 1, "hits_before_cap": 1, "index": "GENOMIC_BCT"}
            ],
            "query_name": "q",
            "shards_failed": 0,
            "shards_searched": 1,
            "shards_with_hits": 1,
            "total_matches": 1,
            "truncated": False,
        }

        assert service._page_kmindex(aggregate, "job1", 5, 0).geography is None

    @pytest.mark.asyncio
    async def test_a_pre_point_entry_reads_as_unasked_not_as_unrecorded(self, service):
        # The capability fingerprint does not change when the point layer
        # lands on a mirror that has no coordinates -- an unavailable
        # capability is absent from it either way -- so entries cached before
        # this deploy go on being served. They must read as "this mirror
        # cannot be asked", which on a schema_version 3 file is true, rather
        # than as "no matched run recorded a position", which is a claim about
        # the cohort.
        aggregate = {
            "geography": {
                "countries": [],
                "in_mirror": 4,
                "recorded": 0,
                "unknown": 4,
                "unmapped_countries": [],
            },
            "hits": [{"accession": "SRR9", "score": 0.9, "shard": "GENOMIC_BCT_2"}],
            "per_index": [
                {"hits_after_cap": 1, "hits_before_cap": 1, "index": "GENOMIC_BCT"}
            ],
            "query_name": "q",
            "shards_failed": 0,
            "shards_searched": 1,
            "shards_with_hits": 1,
            "total_matches": 1,
            "truncated": False,
        }

        geography = service._page_kmindex(aggregate, "job1", 5, 0).geography

        assert geography.unknown == 4
        assert geography.located is None
        assert geography.locations is None

    @pytest.mark.asyncio
    async def test_geography_survives_the_cache_round_trip(self, service):
        store = {}
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))
        service.cache.set = AsyncMock(
            side_effect=lambda key, value, ttl: store.__setitem__(key, value)
        )
        service.cache.delete = AsyncMock(side_effect=lambda key: store.pop(key, None))
        mirror = self._mirror(service, _cohort_payload(total=5, in_mirror=5))
        self._wire(service, hits=5)

        await service.get_kmindex_results("job1")
        await service.get_kmindex_results("job1")

        (cached,) = store.values()
        assert cached["geography"] == mirror.geography_for_hits.return_value
        # Asked once: the second read comes off the cached aggregate, which is
        # the only place geography still exists.
        assert mirror.geography_for_hits.call_count == 1


class TestJobMetadataIsFetchedOnce:
    """
    One cold results request should make one show_job GET, not three.

    get_job_status already holds the full job dict, params included;
    _get_job_outputs re-fetched it and the index-name read fetched it a third
    time purely for params it could have been handed. That third call had no
    retry budget -- unlike the seven attempts plus 20s straggler sweep every
    shard download gets -- and its failure discarded the whole aggregation. At
    280 shards throttled to two concurrent, that is minutes of rate-limited
    work thrown away because a metadata GET blipped.
    """

    @staticmethod
    def _wire(service, shard_count=3):
        """Stub a complete job whose show_job answers status, outputs and params.

        @param service: the GalaxyService under test.
        @param shard_count: how many output datasets the job exposes.
        @returns: None; the service is mutated in place.
        """
        service.gi.jobs.show_job = MagicMock(
            return_value={
                "state": "ok",
                "create_time": "t0",
                "update_time": "t1",
                "outputs": {f"out{i}": {"id": f"ds{i}"} for i in range(shard_count)},
                "params": {
                    "db_opts": json.dumps(
                        {
                            "__current_case__": 1,
                            "db_opts_selector": "db",
                            "kmindex": ["GENOMIC_BCT"],
                        }
                    )
                },
            }
        )
        service.gi.datasets.show_dataset = MagicMock(
            side_effect=lambda ds_id: {
                "id": ds_id,
                "name": ds_id,
                "state": "ok",
                "file_ext": "json",
            }
        )
        service._download_shard = AsyncMock(
            side_effect=lambda ds_id, sem: {
                f"GENOMIC_BCT_{ds_id[2:]}": {"q": {f"SRR{ds_id[2:]}": 1.0}}
            }
        )

    @pytest.mark.asyncio
    async def test_one_show_job_per_cold_results_request(self, service):
        service.sra_mirror = None
        self._wire(service)

        results = await service.get_kmindex_results("job1", limit=25, offset=0)

        assert service.gi.jobs.show_job.call_count == 1
        # And that single fetch still attributed every shard, so the round trips
        # were redundant rather than load-bearing.
        assert [s.index for s in results.per_index] == ["GENOMIC_BCT"]
        assert results.total_matches == 3

    @pytest.mark.asyncio
    async def test_status_without_params_falls_back_to_one_fetch(self, service):
        # A status served from the status cache carries no params, since the
        # field is excluded from model_dump. The index list stays readable --
        # at the cost of the one round trip, not three.
        service.sra_mirror = None
        self._wire(service)
        cached_shape = (await service.get_job_status("job1")).model_copy(
            update={"job": None}
        )
        service.gi.jobs.show_job.reset_mock()
        service.get_job_status = AsyncMock(return_value=cached_shape)

        aggregate = await service._aggregate_shards("job1")

        assert service.gi.jobs.show_job.call_count == 1
        assert [s["index"] for s in aggregate["per_index"]] == ["GENOMIC_BCT"]

    def test_params_reach_neither_the_wire_nor_the_status_cache(self):
        status = GalaxyJobStatus(
            job_id="job1",
            state=GalaxyJobState.OK,
            created_time="t0",
            updated_time="t1",
            job={"params": {"db_opts|kmindex": ["GENOMIC_BCT"]}},
        )

        # Carried in-process for the aggregation path...
        assert status.job == {"params": {"db_opts|kmindex": ["GENOMIC_BCT"]}}
        # ...but excluded from the public response model and from the dict the
        # status cache stores, so a job's raw tool parameters stay internal.
        assert "job" not in status.model_dump()
        assert "GENOMIC_BCT" not in status.model_dump_json()


class TestExportOfTheFullMatchSet:
    """
    The download has to be written while the full hit list is alive.

    The aggregate keeps 50,000 hits and joins metadata onto the 25 on screen,
    so "every match, with its metadata" exists for exactly the span
    _aggregate_shards runs in. After that, rebuilding it means re-downloading
    84-280 shard datasets from a rate-limited Galaxy behind a process-wide
    lock. These cover that it is written from the whole list, that a failure
    costs nobody their search, and that a day-old cache entry cannot advertise
    a file that is no longer there.
    """

    @staticmethod
    def _status(shard_count):
        outputs = [MagicMock() for _ in range(shard_count)]
        for i, o in enumerate(outputs):
            o.dataset.id = f"ds{i}"
        return MagicMock(
            is_complete=True,
            is_successful=True,
            state="ok",
            outputs=outputs,
            job=None,
        )

    @staticmethod
    def _job(indexes):
        return {
            "params": {
                "db_opts": json.dumps(
                    {
                        "__current_case__": 1,
                        "db_opts_selector": "db",
                        "kmindex": indexes,
                    }
                )
            }
        }

    def _mirror(self, service, record=None, side_effect=None):
        """Attach a stub SRA mirror whose export_hits returns `record`.

        @param service: the GalaxyService under test.
        @param record: what materialization reports back.
        @param side_effect: raise this instead, to model a broken write.
        @returns: the stub, so a test can inspect the call it received.
        """
        mirror = MagicMock()
        mirror.is_available = MagicMock(return_value=True)
        mirror.has_capability = MagicMock(return_value=True)
        mirror.cohort_for_accessions = MagicMock(return_value=None)
        mirror.geography_for_hits = MagicMock(return_value=None)
        mirror.export_hits = MagicMock(return_value=record, side_effect=side_effect)
        service.sra_mirror = mirror
        return mirror

    def _wire(self, service, hits=25):
        """Point the service at one shard carrying `hits` equal-scoring hits."""
        service.gi.jobs.show_job = MagicMock(return_value=self._job(["GENOMIC_BCT"]))
        service.get_job_status = AsyncMock(return_value=self._status(1))
        service._download_shard = AsyncMock(
            return_value={
                "GENOMIC_BCT_10_null": {"q": {f"SRR{n:06d}": 1.0 for n in range(hits)}}
            }
        )

    @staticmethod
    def _materialize(directory, job_id="job1", rows=25):
        """Put a file where the export for `job_id` would have been written."""
        path = directory / f"{job_id}.parquet"
        path.write_bytes(b"PAR1" * rows)
        return path

    @pytest.mark.asyncio
    async def test_no_export_directory_writes_nothing_and_offers_nothing(self, service):
        # The default deployment. Nothing is materialized, nothing is claimed,
        # and no error is raised on the way past.
        mirror = self._mirror(service)
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        mirror.export_hits.assert_not_called()
        assert results.export_status == "unavailable"
        assert results.export_rows is None
        assert results.export_bytes is None
        assert results.total_matches == 5

    @pytest.mark.asyncio
    async def test_unavailable_mirror_writes_nothing(
        self, service, monkeypatch, tmp_path
    ):
        # There is no export without the mirror: the join is the whole point.
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        mirror = self._mirror(service)
        mirror.is_available = MagicMock(return_value=False)
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")

        mirror.export_hits.assert_not_called()
        assert service._page_kmindex(aggregate, "job1", 5, 0).export_status == (
            "unavailable"
        )

    @pytest.mark.asyncio
    async def test_export_is_written_from_every_hit_not_the_capped_page(
        self, service, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        monkeypatch.setattr(galaxy_service, "KMINDEX_MAX_HITS", 10)
        mirror = self._mirror(service, {"rows": 25, "status": "available"})
        self._wire(service, hits=25)
        self._materialize(tmp_path)

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        # The file was written from all 25, not the 10 that survived the cap.
        _job_id, hits, _dir = mirror.export_hits.call_args.args
        assert len(hits) == 25
        assert results.total_hits == 10
        assert results.export_rows == results.total_matches == 25

    @pytest.mark.asyncio
    async def test_export_runs_off_the_event_loop(self, service, monkeypatch, tmp_path):
        # It is a ~1.5s DuckDB write on a million-hit job, which is far too
        # long to spend on the loop.
        import threading

        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        seen = {}
        mirror = self._mirror(service, {"rows": 5, "status": "available"})
        mirror.export_hits = MagicMock(
            side_effect=lambda *args, **kwargs: seen.setdefault(
                "thread", threading.get_ident()
            )
            and {"rows": 5, "status": "available"}
        )
        self._wire(service, hits=5)

        await service._aggregate_shards("job1")

        assert seen["thread"] != threading.get_ident()

    @pytest.mark.asyncio
    async def test_a_failed_write_leaves_the_search_working(
        self, service, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        self._mirror(service, side_effect=OSError("No space left on device"))
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        # The hit list, the breakdown and total_matches are all still correct;
        # the download is simply not on offer.
        assert results.total_matches == 5
        assert len(results.hits) == 5
        assert results.export_status == "unavailable"
        # Cached, because re-aggregation costs 84-280 shard downloads -- but
        # only for an hour, because the file can only ever be written from a
        # hit list that no longer exists once this returns.
        service.cache.set.assert_called_once()
        _key, _value, ttl = service.cache.set.call_args.args
        assert ttl == CacheTTL.ONE_HOUR

    @pytest.mark.asyncio
    async def test_a_hit_set_over_the_ceiling_says_so_and_is_cached_for_a_day(
        self, service, monkeypatch, tmp_path
    ):
        # Nothing to retry: the query matched more than is worth materializing,
        # and it will match the same number tomorrow.
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        self._mirror(service, {"rows": None, "status": "too_large"})
        self._wire(service, hits=5)

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        assert results.export_status == "too_large"
        assert results.export_rows is None
        _key, _value, ttl = service.cache.set.call_args.args
        assert ttl == galaxy_service.KMINDEX_AGG_TTL

    @pytest.mark.asyncio
    async def test_a_swept_file_is_not_advertised_by_the_cached_aggregate(
        self, service, monkeypatch, tmp_path
    ):
        # The aggregate lives a day; retention and a redeployed volume do not
        # respect it. The cached record is a claim, the filesystem is the
        # authority -- otherwise the UI shows a link that 404s.
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        self._mirror(service, {"rows": 25, "status": "available"})
        self._wire(service, hits=25)
        path = self._materialize(tmp_path)

        aggregate = await service._aggregate_shards("job1")
        assert service._page_kmindex(aggregate, "job1", 5, 0).export_status == (
            "available"
        )

        path.unlink()
        stale = service._page_kmindex(aggregate, "job1", 5, 0)
        assert stale.export_status == "unavailable"
        assert stale.export_rows is None
        assert stale.export_bytes is None

    @pytest.mark.asyncio
    async def test_size_is_read_from_the_file_being_offered(
        self, service, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        self._mirror(service, {"rows": 25, "status": "available"})
        self._wire(service, hits=25)
        path = self._materialize(tmp_path)

        aggregate = await service._aggregate_shards("job1")
        results = service._page_kmindex(aggregate, "job1", 5, 0)

        assert results.export_bytes == path.stat().st_size

    @pytest.mark.asyncio
    async def test_export_is_written_once_and_survives_the_cache_round_trip(
        self, service, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        store = {}
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))
        service.cache.set = AsyncMock(
            side_effect=lambda key, value, ttl: store.__setitem__(key, value)
        )
        service.cache.delete = AsyncMock(side_effect=lambda key: store.pop(key, None))
        mirror = self._mirror(service, {"rows": 5, "status": "available"})
        self._wire(service, hits=5)
        self._materialize(tmp_path, rows=5)

        first = await service.get_kmindex_results("job1")
        second = await service.get_kmindex_results("job1")

        assert first.export_rows == second.export_rows == 5
        # Written once: the second call reads the cached aggregate, and the
        # file it points at is still on disk.
        assert mirror.export_hits.call_count == 1

    def test_an_unrecognised_cached_status_reads_as_unavailable(self, service):
        # The aggregate outlives the code that wrote it by up to a day. A
        # status from another version is worth "no download", not a 500 on the
        # results endpoint.
        aggregate = {
            "export": {"rows": 5, "status": "materialising"},
            "hits": [],
            "per_index": [],
            "query_name": "q",
            "total_matches": 0,
        }

        assert service._page_kmindex(aggregate, "job1", 5, 0).export_status == (
            "unavailable"
        )

    @pytest.mark.asyncio
    async def test_aggregate_cached_before_exports_reads_as_unavailable(self, service):
        # A v2 entry written before this existed is not wrong, just silent --
        # so it stays readable rather than forcing every warm job to
        # re-download its shards from a rate-limited Galaxy.
        aggregate = {
            "hits": [{"accession": "SRR9", "score": 0.9, "shard": "GENOMIC_BCT_2"}],
            "per_index": [
                {"hits_after_cap": 1, "hits_before_cap": 1, "index": "GENOMIC_BCT"}
            ],
            "query_name": "q",
            "shards_failed": 0,
            "shards_searched": 1,
            "shards_with_hits": 1,
            "total_matches": 1,
            "truncated": False,
        }

        results = service._page_kmindex(aggregate, "job1", 5, 0)

        assert results.export_status == "unavailable"
        assert results.export_rows is None


class TestExportEndpoint:
    """Serving a materialized export.

    The file is a finished artifact: the endpoint never needs the mirror, and
    Galaxy only to follow a job-cache copy to its original, so a job whose
    export exists stays downloadable even while both are down.
    """

    @staticmethod
    def _client(export_dir, monkeypatch, galaxy=None):
        """A test client over the galaxy router alone, with the export
        directory configured.

        @param export_dir: value for KMINDEX_EXPORT_DIR, or None to leave it
            unset.
        @param monkeypatch: the test's monkeypatch fixture.
        @param galaxy: the service the endpoint gets; by default one that
            knows of no copies, so no test here can reach a real Galaxy.
        @returns: a TestClient.
        """
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.api.v1 import galaxy as galaxy_api
        from app.core.config import get_settings
        from app.core.dependencies import check_rate_limit

        if export_dir is not None:
            monkeypatch.setenv("KMINDEX_EXPORT_DIR", str(export_dir))
        get_settings.cache_clear()

        if galaxy is None:
            galaxy = MagicMock()
            galaxy.for_job.return_value = galaxy
            galaxy.source_job_id = AsyncMock(side_effect=lambda job_id: job_id)
        app = FastAPI()
        app.include_router(galaxy_api.router, prefix="/galaxy")
        app.dependency_overrides[check_rate_limit] = lambda: None
        app.dependency_overrides[galaxy_api.get_galaxy_service] = lambda: galaxy
        return TestClient(app)

    @staticmethod
    def _copy_of(original):
        """A service that knows every job asked about is a copy of original."""
        galaxy = MagicMock()
        galaxy.for_job.return_value = galaxy
        galaxy.source_job_id = AsyncMock(return_value=original)
        return galaxy

    @staticmethod
    def _never_asked():
        galaxy = MagicMock()
        galaxy.for_job.return_value = galaxy
        galaxy.source_job_id = AsyncMock(side_effect=AssertionError("asked Galaxy"))
        return galaxy

    @staticmethod
    def _export(directory, job_id="job1", accessions=("SRR1", "SRR2"), columns=None):
        """Write an export-shaped parquet where the endpoint will look.

        @param directory: the configured export directory.
        @param job_id: the job the file belongs to.
        @param accessions: one row per accession.
        @param columns: the columns to write, defaulting to what this version
            of the writer produces. Passing fewer models a file left behind by
            an older one.
        """
        import duckdb

        from app.services.sra_mirror import EXPORT_COLUMNS

        columns = EXPORT_COLUMNS if columns is None else columns

        def _row(acc):
            # Named off EXPORT_COLUMNS rather than off the first three
            # positions, so a column added to the export does not quietly
            # turn this fixture into a differently shaped file.
            values = {"accession": f"'{acc}'", "score": "1.0", "shard": "'IDX_1'"}
            return "SELECT " + ", ".join(
                f"{values.get(name, 'NULL')} AS {name}" for name in columns
            )

        rows = " UNION ALL ".join(_row(acc) for acc in accessions)
        con = duckdb.connect()
        try:
            con.execute(
                f"COPY ({rows}) TO '{directory / f'{job_id}.parquet'}' (FORMAT parquet)"
            )
        finally:
            con.close()

    def test_a_job_with_no_file_is_merged_on_demand(self, tmp_path, monkeypatch):
        galaxy = MagicMock()
        galaxy.for_job.return_value = galaxy
        galaxy.source_job_id = AsyncMock(side_effect=lambda job_id: job_id)
        galaxy.ensure_kmindex_export = AsyncMock(
            side_effect=GalaxyJobNotFound("No Galaxy job job1")
        )
        client = self._client(tmp_path, monkeypatch, galaxy=galaxy)

        response = client.get("/galaxy/kmindex/jobs/job1/export")

        galaxy.ensure_kmindex_export.assert_awaited_once_with("job1", lane="native")
        assert response.status_code == 404
        assert "job1" in response.json()["detail"]

    def test_an_unset_export_directory_404s(self, tmp_path, monkeypatch):
        monkeypatch.delenv("KMINDEX_EXPORT_DIR", raising=False)
        client = self._client(None, monkeypatch)
        self._export(tmp_path)

        assert client.get("/galaxy/kmindex/jobs/job1/export").status_code == 404

    def test_an_export_written_before_the_score_correction_is_remerged(
        self, tmp_path, monkeypatch
    ):
        # Its scores are the raw kmindex ratios and it has no ani column, and
        # both formats take their header off the file -- so it would download
        # cleanly and disagree with every score on the results page. It counts
        # as missing, and a merge rewrites it.
        from app.services.sra_mirror import EXPORT_COLUMNS

        galaxy = MagicMock()
        galaxy.for_job.return_value = galaxy
        galaxy.source_job_id = AsyncMock(side_effect=lambda job_id: job_id)
        galaxy.ensure_kmindex_export = AsyncMock(
            side_effect=GalaxyJobAggregating("Results for job job1 are being merged")
        )
        client = self._client(tmp_path, monkeypatch, galaxy=galaxy)
        self._export(
            tmp_path,
            columns=[c for c in EXPORT_COLUMNS if c not in ("ani", "fp_correction")],
        )

        response = client.get("/galaxy/kmindex/jobs/job1/export")

        assert response.status_code == 202
        assert (
            client.get("/galaxy/kmindex/jobs/job1/export?format=tsv").status_code == 202
        )
        assert galaxy.ensure_kmindex_export.await_count == 2

    def test_a_copy_with_no_file_of_its_own_downloads_its_originals(
        self, tmp_path, monkeypatch
    ):
        client = self._client(tmp_path, monkeypatch, galaxy=self._copy_of("orig"))
        self._export(tmp_path, job_id="orig", accessions=("SRR1", "SRR2", "SRR3"))

        response = client.get("/galaxy/kmindex/jobs/copy1/export")

        assert response.status_code == 200
        assert response.content == (tmp_path / "orig.parquet").read_bytes()
        assert "copy1" in response.headers["content-disposition"]

    def test_a_copys_stale_file_gives_way_to_its_originals(self, tmp_path, monkeypatch):
        # Written under the copy's own id before copies shared their
        # original's, and before the score correction. Nothing rewrites it.
        from app.services.sra_mirror import EXPORT_COLUMNS

        client = self._client(tmp_path, monkeypatch, galaxy=self._copy_of("orig"))
        self._export(tmp_path, job_id="orig")
        self._export(
            tmp_path,
            job_id="copy1",
            columns=[c for c in EXPORT_COLUMNS if c not in ("ani", "fp_correction")],
        )

        response = client.get("/galaxy/kmindex/jobs/copy1/export")

        assert response.status_code == 200
        assert response.content == (tmp_path / "orig.parquet").read_bytes()

    def test_an_original_with_a_current_file_never_asks_galaxy(
        self, tmp_path, monkeypatch
    ):
        client = self._client(tmp_path, monkeypatch, galaxy=self._never_asked())
        self._export(tmp_path)

        assert client.get("/galaxy/kmindex/jobs/job1/export").status_code == 200

    def test_a_download_that_cannot_name_a_file_never_asks_galaxy(
        self, tmp_path, monkeypatch
    ):
        client = self._client(tmp_path, monkeypatch, galaxy=self._never_asked())
        assert client.get("/galaxy/kmindex/jobs/job.1/export").status_code == 404

        monkeypatch.delenv("KMINDEX_EXPORT_DIR", raising=False)
        client = self._client(None, monkeypatch, galaxy=self._never_asked())
        assert client.get("/galaxy/kmindex/jobs/job1/export").status_code == 404

    def test_a_job_id_that_is_not_an_identifier_404s(self, tmp_path, monkeypatch):
        # It is a filename here, so it never gets to be a path.
        client = self._client(tmp_path, monkeypatch)

        assert client.get("/galaxy/kmindex/jobs/..%2F..%2Fetc/export").status_code in (
            404,
            405,
        )
        assert client.get("/galaxy/kmindex/jobs/job.1/export").status_code == 404

    def test_parquet_is_served_as_is_and_named_for_the_job_and_row_count(
        self, tmp_path, monkeypatch
    ):
        client = self._client(tmp_path, monkeypatch)
        self._export(tmp_path, accessions=("SRR1", "SRR2", "SRR3"))

        response = client.get("/galaxy/kmindex/jobs/job1/export")

        assert response.status_code == 200
        assert response.content == (tmp_path / "job1.parquet").read_bytes()
        assert (
            response.headers["content-disposition"]
            == 'attachment; filename="logan-job1-3-runs.parquet"'
        )

    def test_tsv_is_converted_on_the_way_out(self, tmp_path, monkeypatch):
        from app.services.sra_mirror import EXPORT_COLUMNS

        client = self._client(tmp_path, monkeypatch)
        self._export(tmp_path)

        response = client.get("/galaxy/kmindex/jobs/job1/export?format=tsv")
        lines = response.text.splitlines()

        assert response.status_code == 200
        assert lines[0] == "\t".join(EXPORT_COLUMNS)
        assert [line.split("\t")[0] for line in lines[1:]] == ["SRR1", "SRR2"]
        assert (
            'filename="logan-job1-2-runs.tsv"'
            in (response.headers["content-disposition"])
        )

    def test_an_unknown_format_is_rejected(self, tmp_path, monkeypatch):
        client = self._client(tmp_path, monkeypatch)
        self._export(tmp_path)

        assert client.get(
            "/galaxy/kmindex/jobs/job1/export?format=xlsx"
        ).status_code == (422)


class TestCachedKmindexRead:
    """The assistant's read path: a Redis hit or None, never an aggregation."""

    @pytest.mark.asyncio
    async def test_miss_returns_none_without_aggregating(self, service):
        service.cache.get = AsyncMock(return_value=None)
        service._aggregate_shards = AsyncMock(side_effect=AssertionError("cold path"))

        assert await service.get_cached_kmindex_results("job1") is None
        service._aggregate_shards.assert_not_called()

    @pytest.mark.asyncio
    async def test_hit_pages_and_annotates(self, service):
        aggregate = {
            "hits": [
                {"accession": "ERR1", "score": 1.0, "shard": "s"},
                {"accession": "ERR2", "score": 0.9, "shard": "s"},
            ],
            "total_matches": 2,
            "per_index": [],
            "query_name": "q",
        }
        service.cache.get = AsyncMock(return_value=aggregate)
        service._aggregate_shards = AsyncMock(side_effect=AssertionError("cold path"))
        service._export_state = MagicMock(
            return_value={"bytes": None, "rows": None, "status": "unavailable"}
        )

        page = await service.get_cached_kmindex_results("job1", limit=1, offset=0)

        assert page is not None
        assert page.total_hits == 2
        assert [h.accession for h in page.hits] == ["ERR1"]
        service._aggregate_shards.assert_not_called()

    @pytest.mark.asyncio
    async def test_reads_even_when_galaxy_key_missing(self, service):
        # A cached aggregate needs no Galaxy connection to page.
        service._galaxy_available = False
        service.cache.get = AsyncMock(return_value=None)
        assert await service.get_cached_kmindex_results("job1") is None


class TestCachedKmindexExport:
    """The assistant's way onto the export: Redis and a stat, never a merge."""

    @staticmethod
    def _write_export(path, with_ani=True):
        import duckdb

        cols = "'SRR1' AS accession, 0.9 AS score" + (
            ", 0.95 AS ani" if with_ani else ""
        )
        con = duckdb.connect()
        con.execute(f"COPY (SELECT {cols}) TO '{path}' (FORMAT parquet)")
        con.close()

    class _NoGalaxy:
        """Any use of the Galaxy client at all fails the test."""

        def __getattr__(self, name):
            raise AssertionError(f"touched Galaxy: gi.{name}")

    @classmethod
    def _forbid_cold_path(cls, service):
        service._load_aggregate = AsyncMock(side_effect=AssertionError("cold path"))
        service._aggregate_shards = AsyncMock(side_effect=AssertionError("cold"))
        service._resolve_source = AsyncMock(side_effect=AssertionError("galaxy"))
        service.get_job_status = AsyncMock(side_effect=AssertionError("status"))
        service.gi = cls._NoGalaxy()

    @pytest.mark.asyncio
    async def test_a_copy_whose_original_is_not_cached_is_none(self, service):
        # The status cache names an original, but nothing is cached under it
        # either: still None, and still no Galaxy call to go and find out.
        service._agg_cache_key = lambda job_id: f"agg:{job_id}"

        async def get(key):
            if key == service.cache.make_key("galaxy:job_status", {"job_id": "copy1"}):
                return {"copied_from_job_id": "orig1"}
            return None

        service.cache.get = AsyncMock(side_effect=get)
        self._forbid_cold_path(service)

        assert await service.get_cached_kmindex_export("copy1") is None

    @pytest.mark.asyncio
    async def test_hit_returns_the_current_export(self, service, monkeypatch, tmp_path):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        self._write_export(tmp_path / "job1.parquet")
        service.cache.get = AsyncMock(
            return_value={"export": {"status": "available", "rows": 1}}
        )
        self._forbid_cold_path(service)

        assert await service.get_cached_kmindex_export("job1") == (
            tmp_path / "job1.parquet"
        )
        service._load_aggregate.assert_not_called()

    @pytest.mark.asyncio
    async def test_miss_is_none_without_aggregating(self, service):
        service.cache.get = AsyncMock(return_value=None)
        self._forbid_cold_path(service)

        assert await service.get_cached_kmindex_export("job1") is None
        service._load_aggregate.assert_not_called()
        service._aggregate_shards.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_copy_reads_its_originals_export(
        self, service, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        self._write_export(tmp_path / "orig1.parquet")
        aggregate = {"export": {"status": "available", "rows": 1}}
        # The fixture's cache is a mock whose make_key returns one shared
        # object, so give each job a key of its own.
        service._agg_cache_key = lambda job_id: f"agg:{job_id}"
        orig_key = "agg:orig1"

        status_key = service.cache.make_key("galaxy:job_status", {"job_id": "copy1"})

        async def get(key):
            if key == orig_key:
                return aggregate
            # The copy's cached status names its original, as Galaxy's job
            # cache records it.
            if key == status_key:
                return {"copied_from_job_id": "orig1"}
            return None

        service.cache.get = AsyncMock(side_effect=get)
        self._forbid_cold_path(service)

        assert await service.get_cached_kmindex_export("copy1") == (
            tmp_path / "orig1.parquet"
        )

    @pytest.mark.asyncio
    async def test_a_search_too_large_to_export_says_so(
        self, service, monkeypatch, tmp_path
    ):
        # Not None: None sends the user to the results page to rebuild the
        # export, and no visit ever produces one for this search.
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        service.cache.get = AsyncMock(return_value={"export": {"status": "too_large"}})
        self._forbid_cold_path(service)

        with pytest.raises(KmindexExportTooLarge, match="too many runs"):
            await service.get_cached_kmindex_export("job1")

    async def _assert_unavailable(self, service):
        """Cached, with no export behind it: the page can't rebuild that
        either, so it is the service's own reason rather than a miss -- and
        not the too-large one, which is permanent."""
        self._forbid_cold_path(service)
        with pytest.raises(KmindexFiltersUnavailable, match="right now") as exc:
            await service.get_cached_kmindex_export("job1")
        assert not isinstance(exc.value, KmindexExportTooLarge)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", ["unavailable", "bogus"])
    async def test_no_export_recorded_is_unavailable(
        self, service, monkeypatch, tmp_path, status
    ):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        self._write_export(tmp_path / "job1.parquet")
        service.cache.get = AsyncMock(return_value={"export": {"status": status}})

        await self._assert_unavailable(service)

    @pytest.mark.asyncio
    async def test_a_claimed_export_with_no_file_is_unavailable(
        self, service, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        service.cache.get = AsyncMock(return_value={"export": {"status": "available"}})

        await self._assert_unavailable(service)

    @pytest.mark.asyncio
    async def test_a_stale_export_is_unavailable(self, service, monkeypatch, tmp_path):
        # Written before the score correction: no `ani` column.
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        self._write_export(tmp_path / "job1.parquet", with_ani=False)
        service.cache.get = AsyncMock(return_value={"export": {"status": "available"}})

        await self._assert_unavailable(service)

    @pytest.mark.asyncio
    async def test_no_export_dir_is_unavailable(self, service, monkeypatch):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", "")
        service.cache.get = AsyncMock(return_value={"export": {"status": "available"}})

        await self._assert_unavailable(service)


class TestKmindexIndexList:
    """
    The index picker's options come off the pinned tool's form, the one Galaxy
    call every visitor's search page makes. Reading it per page view is what got
    us rate-limited, and waiting on it per request is what hung the page, so it
    is cached, refilled in the background when it lapses, and never waited on.
    """

    @pytest.fixture(autouse=True)
    def _fresh_refresh_slots(self, monkeypatch):
        monkeypatch.setattr(galaxy_service, "_INDEX_REFRESHES", {})

    @staticmethod
    async def _settle():
        """Let any background refresh run to the end."""
        while galaxy_service._INDEX_REFRESHES:
            await asyncio.gather(
                *galaxy_service._INDEX_REFRESHES.values(), return_exceptions=True
            )
            # The done callback that frees the slot runs on the next tick.
            await asyncio.sleep(0)

    @staticmethod
    def _store_backed(service, store=None):
        """Point a service's cache at a dict, standing in for Redis."""
        store = {} if store is None else store
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: json.dumps(
                [prefix, params], sort_keys=True
            )
        )
        service.cache.get = AsyncMock(side_effect=store.get)
        service.cache.set = AsyncMock(
            side_effect=lambda key, value, ttl: store.__setitem__(key, value)
        )
        return store

    @staticmethod
    def _tool_form(names):
        return {"inputs": [{"name": "kmindex", "options": [[n, n] for n in names]}]}

    @staticmethod
    def _cached_lists(service, store):
        """What is held as an answer, ignoring the short failure marker."""
        return [
            store[key]
            for prefix in (KMINDEX_INDEX_CACHE_PREFIX, KMINDEX_INDEX_LAST_GOOD_PREFIX)
            if (key := service._index_cache_key(prefix)) in store
        ]

    @pytest.mark.asyncio
    async def test_a_cached_list_asks_galaxy_nothing(self, service):
        # Including the history: a cache hit has to cost no Galaxy call at all,
        # or the fix leaves half the traffic in place.
        service.cache.get = AsyncMock(return_value=["A", "B"])
        service._get_or_create_shared_history = AsyncMock(
            side_effect=AssertionError("history")
        )
        service.gi.tools.build = MagicMock(side_effect=AssertionError("cold path"))

        assert await service.list_kmindex_indexes() == ["A", "B"]
        assert galaxy_service._INDEX_REFRESHES == {}

    @pytest.mark.asyncio
    async def test_a_miss_answers_from_the_last_good_list_without_waiting(
        self, service
    ):
        # The regression this guards: the request awaited Galaxy, and a slow or
        # 429ing Galaxy hung the search page for everyone queued behind it.
        store = self._store_backed(service)
        store[service._index_cache_key(KMINDEX_INDEX_LAST_GOOD_PREFIX)] = ["A", "B"]
        released = asyncio.Event()

        async def slow_galaxy():
            await released.wait()
            return ["A", "B", "C"]

        service._build_kmindex_index_list = AsyncMock(side_effect=slow_galaxy)

        indexes = await asyncio.wait_for(service.list_kmindex_indexes(), timeout=1)

        assert indexes == ["A", "B"]
        assert len(galaxy_service._INDEX_REFRESHES) == 1
        released.set()
        await self._settle()
        assert await service.list_kmindex_indexes() == ["A", "B", "C"]

    @pytest.mark.asyncio
    async def test_a_cold_cache_answers_with_the_shipped_names(self, service):
        self._store_backed(service)
        service._get_or_create_shared_history = AsyncMock(return_value="h1")
        service.gi.tools.build = MagicMock(return_value=self._tool_form(["A"]))

        assert await service.list_kmindex_indexes() == list(FALLBACK_INDEX_NAMES)
        await self._settle()
        assert await service.list_kmindex_indexes() == ["A"]

    @pytest.mark.asyncio
    async def test_a_refresh_is_cached_for_a_day_and_kept_far_longer(self, service):
        store = self._store_backed(service)
        service._get_or_create_shared_history = AsyncMock(return_value="h1")
        service.gi.tools.build = MagicMock(return_value=self._tool_form(["A", "B"]))

        await service.list_kmindex_indexes()
        await self._settle()

        assert service.gi.tools.build.call_count == 1
        assert [c.args[2] for c in service.cache.set.call_args_list] == [
            CacheTTL.ONE_DAY,
            CacheTTL.THIRTY_DAYS,
        ]
        assert self._cached_lists(service, store) == [["A", "B"], ["A", "B"]]

    @pytest.mark.asyncio
    async def test_concurrent_misses_start_one_refresh(self, service):
        # A TTL expiry or a deploy puts every open search page on the miss path
        # at once, and the router builds a service per request, so the slot has
        # to be process-wide -- a burst of reads is what Galaxy answers with 429.
        store = {}
        builds = []

        def build(**kwargs):
            builds.append(kwargs)
            # Keep the first refresh in flight while the others arrive.
            time.sleep(0.05)
            return self._tool_form(["A"])

        services = [service] + [GalaxyService(MagicMock()) for _ in range(4)]
        for svc in services:
            svc.gi = MagicMock()
            svc._galaxy_available = True
            svc.gi.tools.build = MagicMock(side_effect=build)
            svc._get_or_create_shared_history = AsyncMock(return_value="h1")
            self._store_backed(svc, store)

        lists = await asyncio.gather(*(s.list_kmindex_indexes() for s in services))
        await self._settle()

        assert lists == [list(FALLBACK_INDEX_NAMES)] * len(services)
        assert len(builds) == 1
        assert await service.list_kmindex_indexes() == ["A"]

    @pytest.mark.asyncio
    async def test_a_failed_refresh_cools_down_before_another_is_tried(self, service):
        # The burst that trips the rate limit arrives while it is tripped, so
        # the misses behind a failure must not each start a read -- on the
        # service account that also leaves a timestamped stray history behind
        # per attempt.
        store = self._store_backed(service)
        store[service._index_cache_key(KMINDEX_INDEX_LAST_GOOD_PREFIX)] = ["A", "B"]
        service._get_or_create_shared_history = AsyncMock(return_value="h1")
        service.gi.tools.build = MagicMock(
            side_effect=Exception("Unexpected HTTP status code: 429")
        )

        for _ in range(3):
            assert await service.list_kmindex_indexes() == ["A", "B"]
            await self._settle()

        assert service.gi.tools.build.call_count == 1
        assert service._get_or_create_shared_history.await_count == 1
        cooldown_key = service._index_cache_key(KMINDEX_INDEX_COOLDOWN_PREFIX)
        assert store[cooldown_key] is True
        assert service.cache.set.call_args_list[-1].args == (
            cooldown_key,
            True,
            KMINDEX_INDEX_COOLDOWN_SECONDS,
        )

        # Once the marker lapses, the next miss tries again.
        del store[cooldown_key]
        service.gi.tools.build = MagicMock(return_value=self._tool_form(["A", "B"]))
        await service.list_kmindex_indexes()
        await self._settle()
        assert service.gi.tools.build.call_count == 1
        assert await service.list_kmindex_indexes() == ["A", "B"]

    @pytest.mark.asyncio
    async def test_a_failed_refresh_caches_no_answer(self, service):
        store = self._store_backed(service)
        service._get_or_create_shared_history = AsyncMock(return_value="h1")
        service.gi.tools.build = MagicMock(
            side_effect=Exception("Unexpected HTTP status code: 429")
        )

        assert await service.list_kmindex_indexes() == list(FALLBACK_INDEX_NAMES)
        await self._settle()
        assert self._cached_lists(service, store) == []

    @pytest.mark.asyncio
    async def test_a_galaxy_that_never_answers_frees_the_slot(
        self, service, monkeypatch
    ):
        # bioblend sets no request timeout, and a refresh that never ends would
        # hold the single-flight slot for the life of the process.
        monkeypatch.setattr(galaxy_service, "KMINDEX_INDEX_READ_TIMEOUT", 0.05)
        self._store_backed(service)

        async def never_answers():
            await asyncio.sleep(30)

        service._build_kmindex_index_list = AsyncMock(side_effect=never_answers)

        await service.list_kmindex_indexes()
        await asyncio.wait_for(self._settle(), timeout=5)

        assert galaxy_service._INDEX_REFRESHES == {}

    @pytest.mark.asyncio
    async def test_an_unreadable_tool_form_is_never_cached_as_an_answer(self, service):
        # No options parsed is a failed read, not a search with nothing to
        # search -- caching it would hold the picker empty for a day.
        store = self._store_backed(service)
        service._get_or_create_shared_history = AsyncMock(return_value="h1")
        service.gi.tools.build = MagicMock(return_value={"inputs": []})

        assert await service.list_kmindex_indexes() == list(FALLBACK_INDEX_NAMES)
        await self._settle()
        assert self._cached_lists(service, store) == []
        assert service._index_cache_key(KMINDEX_INDEX_COOLDOWN_PREFIX) in store

    @pytest.mark.asyncio
    async def test_the_warm_refresh_waits_for_the_answer(self, service):
        # The boot-time warm is the one caller that should wait: it is what
        # keeps the long-lived copy current across restarts.
        store = self._store_backed(service)
        store[service._index_cache_key(KMINDEX_INDEX_COOLDOWN_PREFIX)] = True
        service._get_or_create_shared_history = AsyncMock(return_value="h1")
        service.gi.tools.build = MagicMock(return_value=self._tool_form(["A"]))

        assert await service.refresh_kmindex_indexes() == ["A"]
        assert self._cached_lists(service, store) == [["A"], ["A"]]

    @pytest.mark.asyncio
    async def test_the_warm_joins_a_refresh_already_in_flight(self, service):
        self._store_backed(service)
        released = asyncio.Event()

        async def slow_galaxy():
            await released.wait()
            return ["A"]

        service._build_kmindex_index_list = AsyncMock(side_effect=slow_galaxy)
        await service.list_kmindex_indexes()
        warm = asyncio.create_task(service.refresh_kmindex_indexes())
        await asyncio.sleep(0)
        released.set()

        assert await warm == ["A"]
        assert service._build_kmindex_index_list.await_count == 1

    @pytest.mark.asyncio
    async def test_shutdown_cancels_a_refresh_still_reading(self, service):
        self._store_backed(service)

        async def never_answers():
            await asyncio.sleep(30)

        service._build_kmindex_index_list = AsyncMock(side_effect=never_answers)
        await service.list_kmindex_indexes()
        (task,) = galaxy_service._INDEX_REFRESHES.values()

        await asyncio.wait_for(galaxy_service.cancel_kmindex_index_refreshes(), 1)

        assert task.cancelled()


class TestSubmittedThreshold:
    """The threshold comes back off the job the way the index list does."""

    def test_reads_a_json_encoded_float(self):
        assert _submitted_threshold({"threshold": "0.5"}) == 0.5

    def test_reads_a_bare_float(self):
        assert _submitted_threshold({"threshold": 0.25}) == 0.25

    def test_missing_or_garbage_is_none(self):
        assert _submitted_threshold(None) is None
        assert _submitted_threshold({}) is None
        assert _submitted_threshold({"threshold": "high"}) is None

    def test_out_of_range_is_none(self):
        # A threshold outside 0..1 is not one kmindex could have applied, so
        # it is treated as unreadable rather than trusted.
        assert _submitted_threshold({"threshold": "1.5"}) is None


class TestSubmittedZvalue:
    """The z-value comes back off the job the way the threshold does."""

    def test_reads_a_json_encoded_int(self):
        assert _submitted_zvalue({"zvalue": "5"}) == 5

    def test_reads_a_bare_int(self):
        assert _submitted_zvalue({"zvalue": 3}) == 3

    def test_missing_or_garbage_is_none(self):
        assert _submitted_zvalue(None) is None
        assert _submitted_zvalue({}) is None
        assert _submitted_zvalue({"zvalue": "high"}) is None

    def test_a_boolean_is_not_a_zvalue(self):
        # int(True) is 1, which would put a z-value in the footer the job
        # never ran at.
        assert _submitted_zvalue({"zvalue": "true"}) is None
        assert _submitted_zvalue({"zvalue": True}) is None


class TestFalsePositiveCorrection:
    """
    227 saturated samples match any query at an inflated ratio. Logan's site
    subtracts each one's baseline and re-applies the threshold to the result;
    without that the same 227 turn up in every search we run.
    """

    # In logan_fp.json with baseline 0.6910401647785788.
    SATURATED = "SRR10916223"

    @staticmethod
    def _status(shard_count, params):
        outputs = [MagicMock() for _ in range(shard_count)]
        for i, o in enumerate(outputs):
            o.dataset.id = f"ds{i}"
        return MagicMock(
            is_complete=True,
            is_successful=True,
            state="ok",
            outputs=outputs,
            job=None if params is None else {"params": params},
        )

    @pytest.mark.asyncio
    async def test_a_corrected_hit_under_the_threshold_is_dropped(self, service):
        service.get_job_status = AsyncMock(
            return_value=self._status(1, {"threshold": "0.5"})
        )
        service._download_shard = AsyncMock(
            return_value={"IDX_1": {"q": {self.SATURATED: 0.9, "SRR000001": 0.6}}}
        )

        aggregate = await service._aggregate_shards("job1")

        # 0.9 - 0.691 = 0.209, under the 0.5 the job was run at.
        assert [h["accession"] for h in aggregate["hits"]] == ["SRR000001"]
        assert aggregate["total_matches"] == 1

    @pytest.mark.asyncio
    async def test_a_corrected_hit_still_over_the_threshold_is_kept_and_marked(
        self, service
    ):
        service.get_job_status = AsyncMock(
            return_value=self._status(1, {"threshold": "0.25"})
        )
        service._download_shard = AsyncMock(
            return_value={"IDX_1": {"q": {self.SATURATED: 0.99, "SRR000001": 0.3}}}
        )

        aggregate = await service._aggregate_shards("job1")
        by_acc = {h["accession"]: h for h in aggregate["hits"]}

        assert by_acc[self.SATURATED]["score"] == pytest.approx(0.299)
        assert by_acc[self.SATURATED]["fp_correction"] == pytest.approx(
            0.6910401647785788
        )
        # Uncorrected hits carry no marker at all rather than a null one, so
        # the aggregate does not grow a key on 50,000 rows to say "nothing".
        assert "fp_correction" not in by_acc["SRR000001"]

    @pytest.mark.asyncio
    async def test_ranking_is_by_the_corrected_score(self, service):
        service.get_job_status = AsyncMock(
            return_value=self._status(1, {"threshold": "0.25"})
        )
        service._download_shard = AsyncMock(
            return_value={"IDX_1": {"q": {self.SATURATED: 0.99, "SRR000001": 0.5}}}
        )

        aggregate = await service._aggregate_shards("job1")

        # Raw 0.99 would rank first; corrected 0.299 ranks last.
        assert [h["accession"] for h in aggregate["hits"]] == [
            "SRR000001",
            self.SATURATED,
        ]

    @pytest.mark.asyncio
    async def test_unreadable_threshold_keeps_the_hit_corrected_and_marked(
        self, service
    ):
        # Without the job's threshold there is nothing to re-apply, so the hit
        # stays -- corrected and marked -- rather than being guessed at.
        service.get_job_status = AsyncMock(return_value=self._status(1, None))
        service.gi.jobs.show_job = MagicMock(side_effect=Exception("Galaxy is down"))
        service._download_shard = AsyncMock(
            return_value={"IDX_1": {"q": {self.SATURATED: 0.9}}}
        )

        aggregate = await service._aggregate_shards("job1")

        assert len(aggregate["hits"]) == 1
        assert aggregate["hits"][0]["score"] == pytest.approx(0.209)
        assert aggregate["hits"][0]["fp_correction"] is not None

    @pytest.mark.asyncio
    async def test_threshold_is_fetched_when_the_cached_status_lacks_params(
        self, service
    ):
        # The status cache drops params, and the results page always reads
        # status to completion before asking for results -- so this is the
        # path every real aggregation takes.
        service.get_job_status = AsyncMock(return_value=self._status(1, None))
        service.gi.jobs.show_job = MagicMock(
            return_value={"params": {"threshold": "0.5", "db_opts|kmindex": ["IDX_1"]}}
        )
        service._download_shard = AsyncMock(
            return_value={"IDX_1": {"q": {self.SATURATED: 0.9, "SRR000001": 0.6}}}
        )

        aggregate = await service._aggregate_shards("job1")

        assert [h["accession"] for h in aggregate["hits"]] == ["SRR000001"]
        service.gi.jobs.show_job.assert_called_once_with("job1")

    @pytest.mark.asyncio
    async def test_params_are_fetched_once_for_indexes_and_threshold(self, service):
        service.get_job_status = AsyncMock(return_value=self._status(1, None))
        service.gi.jobs.show_job = MagicMock(
            return_value={"params": {"threshold": "0.5", "db_opts|kmindex": ["IDX_1"]}}
        )
        service._download_shard = AsyncMock(
            return_value={"IDX_1": {"q": {"SRR000001": 0.6}}}
        )

        aggregate = await service._aggregate_shards("job1")

        assert service.gi.jobs.show_job.call_count == 1
        assert [s["index"] for s in aggregate["per_index"]] == ["IDX_1"]

    @pytest.mark.asyncio
    async def test_a_shard_whose_only_hits_were_dropped_does_not_count(self, service):
        service.get_job_status = AsyncMock(
            return_value=self._status(2, {"threshold": "0.5"})
        )
        service._download_shard = AsyncMock(
            side_effect=[
                {"IDX_1": {"q": {self.SATURATED: 0.9}}},
                {"IDX_2": {"q": {"SRR000001": 0.6}}},
            ]
        )

        aggregate = await service._aggregate_shards("job1")

        assert aggregate["shards_with_hits"] == 1
        assert aggregate["shards_searched"] == 2

    def test_the_hit_model_reports_ani_and_carries_the_correction(self):
        hit = KmindexHit(
            accession="SRR000001", score=0.5, shard="IDX_1", fp_correction=None
        )
        dumped = hit.model_dump()
        assert dumped["ani"] == 0.9779
        assert dumped["fp_correction"] is None

        corrected = KmindexHit(
            accession=self.SATURATED, score=0.299, shard="IDX_1", fp_correction=0.691
        )
        assert corrected.model_dump()["ani"] == round(0.299 ** (1 / 31), 4)

    def test_the_aggregate_cache_prefix_moved_on(self):
        # Every cached aggregate carries uncorrected scores; a version bump is
        # what makes them all miss rather than serve stale rankings for a day.
        assert KMINDEX_AGG_CACHE_PREFIX == "galaxy:kmindex_agg:v4"


def _listing(n):
    """A cached aggregate holding n hits in score order, no cohort."""
    return {
        "hits": [
            {"accession": f"SRR{i:06d}", "score": 1.0 - i / 1000, "shard": "IDX_1"}
            for i in range(n)
        ],
        "per_index": [],
        "query_name": "q",
        "shards_failed": 0,
        "shards_searched": 1,
        "shards_with_hits": 1,
        "total_matches": n,
        "truncated": False,
    }


class TestDefaultOrder:
    def test_score_descends_and_everything_else_ascends(self):
        assert _default_order("score") == "desc"
        for column in ("accession", "organism", "platform", "country", "release_date"):
            assert _default_order(column) == "asc"


class TestHitOrdering:
    """
    Sorting is over the listing -- the top 50,000 by score -- not the whole
    match set, and the response says which sort was actually applied so a
    fallback is visible rather than silent.
    """

    @pytest.mark.asyncio
    async def test_score_desc_is_the_stored_order(self, service):
        ordering, sort, order = await service._ordering_for(
            _listing(5), "job1", "score", "desc"
        )
        assert ordering is None and (sort, order) == ("score", "desc")

    @pytest.mark.asyncio
    async def test_score_asc_reverses_it(self, service):
        ordering, _, _ = await service._ordering_for(
            _listing(5), "job1", "score", "asc"
        )
        assert ordering == [4, 3, 2, 1, 0]

    @pytest.mark.asyncio
    async def test_accession_sorts_in_python_without_the_mirror(self, service):
        aggregate = _listing(3)
        aggregate["hits"][0]["accession"] = "SRR9"
        aggregate["hits"][1]["accession"] = "ERR1"
        aggregate["hits"][2]["accession"] = "DRR5"
        service.sra_mirror = None

        ordering, _, _ = await service._ordering_for(
            aggregate, "job1", "accession", "asc"
        )
        assert ordering == [2, 1, 0]
        ordering, _, _ = await service._ordering_for(
            aggregate, "job1", "accession", "desc"
        )
        assert ordering == [0, 1, 2]

    @pytest.mark.asyncio
    async def test_metadata_sort_asks_the_mirror_once_and_caches(self, service):
        service.sra_mirror = MagicMock()
        service.sra_mirror.is_available.return_value = True
        service.sra_mirror.has_capability.return_value = True
        service.sra_mirror.capability_fingerprint.return_value = "fp"
        service.sra_mirror.order_hits.return_value = [2, 0, 1]
        service.cache.make_key = MagicMock(return_value="order-key")

        ordering, sort, order = await service._ordering_for(
            _listing(3), "job1", "organism", "asc"
        )

        assert ordering == [2, 0, 1] and (sort, order) == ("organism", "asc")
        service.sra_mirror.order_hits.assert_called_once()
        args = service.sra_mirror.order_hits.call_args.args
        assert args[1:] == ("organism", False)
        service.cache.set.assert_awaited_once_with(
            "order-key", [2, 0, 1], galaxy_service.KMINDEX_AGG_TTL
        )
        # The key is scoped to the job, the listing, the mirror and the sort, so
        # a re-aggregated listing, a rebuilt mirror or another column cannot
        # serve this permutation.
        key_args = service.cache.make_key.call_args.args
        assert key_args[0] == KMINDEX_ORDER_CACHE_PREFIX
        assert set(key_args[1]) == {"job_id", "listing", "mirror", "order", "sort"}
        assert {k: v for k, v in key_args[1].items() if k != "listing"} == {
            "job_id": "job1",
            "mirror": "fp",
            "order": "asc",
            "sort": "organism",
        }

    @pytest.mark.asyncio
    async def test_a_cached_ordering_skips_the_mirror(self, service):
        service.sra_mirror = MagicMock()
        service.sra_mirror.is_available.return_value = True
        service.sra_mirror.has_capability.return_value = True
        service.sra_mirror.capability_fingerprint.return_value = "fp"
        service.cache.get = AsyncMock(return_value=[1, 0])

        ordering, _, _ = await service._ordering_for(
            _listing(2), "job1", "country", "desc"
        )

        assert ordering == [1, 0]
        service.sra_mirror.order_hits.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_ordering_is_never_read_back_against_another_listing(
        self, service
    ):
        # A partial aggregate is cached for an hour, and the one that replaces
        # it can hold different accessions at the same length -- both capped at
        # 50,000, say. A permutation from the first would silently misorder
        # the second, so the second has to miss and be ordered afresh.
        store = {}
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: json.dumps(
                [prefix, params], sort_keys=True
            )
        )
        service.cache.get = AsyncMock(side_effect=store.get)
        service.cache.set = AsyncMock(
            side_effect=lambda key, value, ttl: store.__setitem__(key, value)
        )
        service.sra_mirror = MagicMock()
        service.sra_mirror.is_available.return_value = True
        service.sra_mirror.has_capability.return_value = True
        service.sra_mirror.capability_fingerprint.return_value = "fp"
        service.sra_mirror.order_hits.side_effect = [[2, 0, 1], [1, 2, 0]]
        first = _listing(3)
        second = _listing(3)
        second["hits"][0]["accession"] = "ERR999999"

        await service._ordering_for(first, "job1", "organism", "asc")
        ordering, _, _ = await service._ordering_for(second, "job1", "organism", "asc")
        again, _, _ = await service._ordering_for(first, "job1", "organism", "asc")

        assert ordering == [1, 2, 0]
        assert again == [2, 0, 1]
        assert service.sra_mirror.order_hits.call_count == 2

    @pytest.mark.asyncio
    async def test_no_mirror_falls_back_to_score_and_says_so(self, service):
        service.sra_mirror = None

        ordering, sort, order = await service._ordering_for(
            _listing(2), "job1", "organism", "asc"
        )

        assert ordering is None and (sort, order) == ("score", "desc")

    @pytest.mark.asyncio
    async def test_a_mirror_error_falls_back_rather_than_failing_the_page(
        self, service
    ):
        service.sra_mirror = MagicMock()
        service.sra_mirror.is_available.return_value = True
        service.sra_mirror.has_capability.return_value = True
        service.sra_mirror.capability_fingerprint.return_value = "fp"
        service.sra_mirror.order_hits.side_effect = RuntimeError("duckdb went away")

        ordering, sort, order = await service._ordering_for(
            _listing(2), "job1", "organism", "asc"
        )

        assert ordering is None and (sort, order) == ("score", "desc")
        service.cache.set.assert_not_awaited()

    def test_page_follows_the_ordering_and_echoes_the_sort(self, service):
        aggregate = _listing(5)

        page = service._page_kmindex(
            aggregate,
            "job1",
            2,
            1,
            ordering=[4, 2, 0, 1, 3],
            sort="organism",
            order="asc",
        )

        assert [h.accession for h in page.hits] == ["SRR000002", "SRR000000"]
        assert (page.sort, page.order) == ("organism", "asc")
        assert page.total_hits == 5

    def test_page_without_an_ordering_is_the_stored_order(self, service):
        page = service._page_kmindex(_listing(5), "job1", 2, 0)
        assert [h.accession for h in page.hits] == ["SRR000000", "SRR000001"]
        assert (page.sort, page.order) == ("score", "desc")

    @pytest.mark.asyncio
    async def test_results_request_threads_sort_through(self, service):
        aggregate = _listing(3)
        service.cache.get = AsyncMock(return_value=aggregate)
        service.sra_mirror = None

        results = await service.get_kmindex_results(
            "job1", 10, 0, sort="score", order="asc"
        )

        assert [h.accession for h in results.hits] == [
            "SRR000002",
            "SRR000001",
            "SRR000000",
        ]
        assert (results.sort, results.order) == ("score", "asc")

    @pytest.mark.asyncio
    async def test_results_request_defaults_the_order_per_column(self, service):
        aggregate = _listing(2)
        service.cache.get = AsyncMock(return_value=aggregate)
        service.sra_mirror = None

        results = await service.get_kmindex_results("job1", 10, 0, sort="accession")

        assert results.order == "asc"

    @pytest.mark.asyncio
    async def test_a_metadata_sort_reorders_the_page_and_says_so(self, service):
        # The positive side of the fallback tests above: when the mirror does
        # answer, the page is walked in the permutation it returned rather than
        # in score rank. The two cache reads are the aggregate and then the
        # ordering, which misses.
        service.cache.get = AsyncMock(side_effect=[_listing(3), None])
        service.sra_mirror = MagicMock()
        service.sra_mirror.is_available.return_value = True
        service.sra_mirror.has_capability.return_value = True
        service.sra_mirror.capability_fingerprint.return_value = "fp"
        service.sra_mirror.order_hits.return_value = [2, 0, 1]
        service.sra_mirror.runs_by_accession.return_value = {}

        results = await service.get_kmindex_results("job1", 10, 0, sort="organism")

        assert [h.accession for h in results.hits] == [
            "SRR000002",
            "SRR000000",
            "SRR000001",
        ]
        assert (results.sort, results.order) == ("organism", "asc")

    @pytest.mark.asyncio
    async def test_an_unsortable_column_is_logged_as_a_bug_not_a_bad_day(
        self, service, caplog
    ):
        # order_hits raises ValueError for a column it has no expression for,
        # which means the API literal and _SORTABLE_COLUMNS have drifted -- a
        # bug in this repo rather than a mirror having a bad day, so it is
        # logged at error level and names the column.
        service.sra_mirror = MagicMock()
        service.sra_mirror.is_available.return_value = True
        service.sra_mirror.has_capability.return_value = True
        service.sra_mirror.capability_fingerprint.return_value = "fp"
        service.sra_mirror.order_hits.side_effect = ValueError(
            "not a sortable column: 'organism'"
        )

        with caplog.at_level(logging.WARNING):
            ordering, sort, order = await service._ordering_for(
                _listing(2), "job1", "organism", "asc"
            )

        assert ordering is None and (sort, order) == ("score", "desc")
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(errors) == 1
        assert "organism" in errors[0].getMessage()


class TestSortColumnsAgree:
    """
    The column list the API accepts and the one the mirror can sort by are two
    hand-kept lists of the same set.

    Adding a column to the literal and forgetting the dict is silent in
    production: order_hits raises, _ordering_for falls back to score order, and
    the header can be clicked forever without ever lighting up.
    """

    def test_every_metadata_column_the_api_accepts_is_sortable(self):
        # score and accession are ordered in the service, without the mirror.
        assert set(get_args(KmindexSort)) - {"score", "accession"} == set(
            _SORTABLE_COLUMNS
        )


class TestAggregatingMarker:
    """
    A reader who arrives mid-merge is told to come back, not put in the queue.

    Merging a search that fanned out over every index runs longer than the
    proxy in front of us will wait. A second request queued on the
    process-wide lock holds its connection open for the whole merge and then
    loses it anyway, having told the reader nothing; the marker lets the
    endpoint say what is happening instead.
    """

    @staticmethod
    def _keyed(service):
        """Key the cache by prefix and job, so the marker is its own entry.

        @param service: the service whose cache to stub.
        @returns: the key the aggregating marker lands on.
        """
        service.sra_mirror = None
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        return f"{KMINDEX_AGGREGATING_PREFIX}:job1"

    @pytest.mark.asyncio
    async def test_the_marker_stands_for_the_length_of_the_aggregation(self, service):
        marker_key = self._keyed(service)
        during = {}

        async def _aggregate(_job_id, *_, **__):
            during["claimed"] = list(service.cache.claim.call_args_list)
            during["deleted"] = list(service.cache.delete.call_args_list)
            return _listing(3)

        service._aggregate_shards = AsyncMock(side_effect=_aggregate)

        await service.get_kmindex_results("job1")

        assert during["claimed"] == [call(marker_key, CacheTTL.ONE_HOUR)]
        assert during["deleted"] == []
        service.cache.delete.assert_awaited_once_with(marker_key)

    @pytest.mark.asyncio
    async def test_a_lost_claim_is_told_to_come_back_not_merged_again(self, service):
        # The marker check before the lane lock races, and the two lanes don't
        # share a lock, so the claim is what stops one job merging twice.
        marker_key = self._keyed(service)
        service.cache.claim = AsyncMock(return_value=False)
        service._aggregate_shards = AsyncMock()

        with pytest.raises(GalaxyJobAggregating, match="still being merged"):
            await service.get_kmindex_results("job1", lane="partner")

        service._aggregate_shards.assert_not_awaited()
        # Not ours to clear: the winner is still merging under it.
        assert call(marker_key) not in service.cache.delete.call_args_list

    @pytest.mark.asyncio
    async def test_a_failed_aggregation_still_clears_the_marker(self, service):
        # The TTL is the backstop for a process that dies mid-merge; anything
        # that merely raises has to clear it on the way out, or the next hour
        # of requests is told to come back for a merge nobody is running.
        marker_key = self._keyed(service)
        service._aggregate_shards = AsyncMock(
            side_effect=GalaxyJobFailed("Job job1 failed with state: error")
        )

        with pytest.raises(GalaxyJobFailed):
            await service.get_kmindex_results("job1")

        service.cache.delete.assert_awaited_once_with(marker_key)

    @pytest.mark.asyncio
    async def test_a_cold_read_against_a_running_merge_is_refused(self, service):
        marker_key = self._keyed(service)
        # Cold aggregate, marker standing: someone else is already on it.
        service.cache.get = AsyncMock(
            side_effect=lambda key: "1" if key == marker_key else None
        )
        service._aggregate_shards = AsyncMock()

        with pytest.raises(GalaxyJobAggregating, match="still being merged"):
            await service.get_kmindex_results("job1")

        service._aggregate_shards.assert_not_awaited()


class TestAggregationLanes:
    """
    Partner merges and BRC merges take slots in separate lanes.

    A partner search covers every index, so its cold merge can run for
    minutes; with one process-wide lock, every BRC user's cold read would sit
    behind it. Partner merges overlap up to KMINDEX_PARTNER_MERGES, and a
    partner caller polls, so when every slot is taken it is told to come back
    rather than parked.
    """

    @pytest.fixture(autouse=True)
    def _fresh_locks(self, monkeypatch):
        monkeypatch.setattr(
            galaxy_service,
            "_AGGREGATION_LANES",
            {
                "native": asyncio.Semaphore(1),
                "partner": asyncio.Semaphore(galaxy_service.KMINDEX_PARTNER_MERGES),
            },
        )

    @pytest.mark.asyncio
    async def test_a_partner_merge_does_not_hold_up_a_native_read(self, service):
        service.sra_mirror = None
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        release = asyncio.Event()
        partner_merging = asyncio.Event()

        async def _aggregate(job_id, *_, **__):
            if job_id == "partner_job":
                partner_merging.set()
                await release.wait()
            return _listing(1)

        service._aggregate_shards = AsyncMock(side_effect=_aggregate)

        partner = asyncio.create_task(
            service.get_kmindex_results("partner_job", lane="partner")
        )
        # Looking up whether the job is a job-cache copy comes first, so the
        # merge starts a few turns of the loop later, not on the first.
        await asyncio.wait_for(partner_merging.wait(), timeout=1)

        native = await asyncio.wait_for(
            service.get_kmindex_results("native_job"), timeout=1
        )

        assert native.total_hits == 1
        release.set()
        await partner

    @pytest.mark.asyncio
    async def test_a_result_cached_before_the_claim_is_not_merged_again(self, service):
        # The other lane finished, cached and released the marker between this
        # request's miss and its claim; the claim succeeds, but merging again
        # would repeat every download.
        service.sra_mirror = None
        landed = _listing(1)
        reads = iter([None, None, None, landed])
        service.cache.get = AsyncMock(side_effect=lambda _key: next(reads, None))
        # Not a job-cache copy; keeps that lookup out of the counted reads.
        service._resolve_source = AsyncMock(return_value=("job1", None))
        service._aggregate_shards = AsyncMock()

        results = await service.get_kmindex_results("job1", lane="partner")

        service._aggregate_shards.assert_not_awaited()
        assert results.total_hits == 1

    @pytest.mark.asyncio
    async def test_one_job_is_merged_once_across_both_lanes(self, service):
        # A native reader and a partner reader both miss the aggregate and the
        # marker, then take their own lane locks. Only one may merge.
        service.sra_mirror = None
        claimed: set = set()

        async def _claim(key, _ttl):
            if key in claimed:
                return False
            claimed.add(key)
            return True

        service.cache.claim = AsyncMock(side_effect=_claim)
        release = asyncio.Event()

        async def _aggregate(_job_id, *_, **__):
            await release.wait()
            return _listing(1)

        service._aggregate_shards = AsyncMock(side_effect=_aggregate)

        native = asyncio.create_task(service.get_kmindex_results("job1"))
        await asyncio.sleep(0)
        with pytest.raises(GalaxyJobAggregating):
            await service.get_kmindex_results("job1", lane="partner")
        release.set()
        await native

        service._aggregate_shards.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_full_partner_lane_answers_come_back_later(self, service):
        service.sra_mirror = None
        service._aggregate_shards = AsyncMock()
        slots = galaxy_service._AGGREGATION_LANES["partner"]

        for _ in range(galaxy_service.KMINDEX_PARTNER_MERGES):
            await slots.acquire()
        try:
            with pytest.raises(GalaxyJobAggregating, match="queued"):
                await service.get_kmindex_results("job2", lane="partner")
        finally:
            for _ in range(galaxy_service.KMINDEX_PARTNER_MERGES):
                slots.release()

        service._aggregate_shards.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_partner_merges_of_different_jobs_overlap(self, service):
        # A classroom's distinct queries finish together; they should merge
        # side by side up to the cap, and only the one past it is turned away.
        service.sra_mirror = None
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        service._resolve_source = AsyncMock(side_effect=lambda job_id: (job_id, None))
        cap = galaxy_service.KMINDEX_PARTNER_MERGES
        started = 0
        release = asyncio.Event()

        async def _aggregate(*_, **__):
            nonlocal started
            started += 1
            await release.wait()
            return _listing(1)

        service._aggregate_shards = AsyncMock(side_effect=_aggregate)

        merges = [
            asyncio.create_task(service.get_kmindex_results(f"job{i}", lane="partner"))
            for i in range(cap)
        ]
        for _ in range(100):
            if started == cap:
                break
            await asyncio.sleep(0.01)
        assert started == cap

        with pytest.raises(GalaxyJobAggregating, match="queued"):
            await service.get_kmindex_results("one_too_many", lane="partner")

        release.set()
        for merge in merges:
            assert (await merge).total_hits == 1

    @pytest.mark.asyncio
    async def test_a_busy_native_lane_still_waits_its_turn(self, service):
        service.sra_mirror = None
        service._aggregate_shards = AsyncMock(return_value=_listing(1))
        slots = galaxy_service._AGGREGATION_LANES["native"]

        await slots.acquire()
        reader = asyncio.create_task(service.get_kmindex_results("job3"))
        await asyncio.sleep(0.01)
        assert not reader.done()
        slots.release()

        assert (await reader).total_hits == 1

    @pytest.mark.asyncio
    async def test_a_busy_native_lane_turns_away_a_caller_that_wont_wait(self, service):
        service.sra_mirror = None
        service._aggregate_shards = AsyncMock(return_value=_listing(1))
        slots = galaxy_service._AGGREGATION_LANES["native"]

        await slots.acquire()
        try:
            with pytest.raises(GalaxyJobAggregating, match="queued"):
                # If wait is ignored this blocks on the held slot; fail fast.
                await asyncio.wait_for(
                    service.get_kmindex_results("job4", wait=False), timeout=5
                )
        finally:
            slots.release()

        service._aggregate_shards.assert_not_awaited()


class TestAggregateTTL:
    """
    Every job's aggregate is cached for the same two hours, whichever lane merged it.

    A day of all-index aggregates at the partner submit budget would be ~2 GB of
    Redis; past the TTL a read just re-merges from the job's outputs.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("lane", ["native", "partner"])
    async def test_both_lanes_cache_for_the_same_ttl(self, service, lane):
        service.sra_mirror = None
        TestCohortOverTheFullHitSet._wire(TestCohortOverTheFullHitSet(), service)

        await service.get_kmindex_results("job1", lane=lane)

        ttls = {c.args[2] for c in service.cache.set.call_args_list if c.args[0] == "k"}
        assert ttls == {galaxy_service.KMINDEX_AGG_TTL}
        assert galaxy_service.KMINDEX_AGG_TTL == 2 * CacheTTL.ONE_HOUR


class TestResultsEndpoint:
    """
    The results endpoint over HTTP.

    The sort arguments are typed at the edge, so a value the service has no
    branch for is a 422 from FastAPI rather than something that reaches
    _ordering_for and quietly becomes score order.
    """

    @staticmethod
    def _client(service):
        """A test client over the galaxy router alone, backed by `service`.

        @param service: the GalaxyService the endpoint should be handed.
        @returns: a TestClient.
        """
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.api.v1 import galaxy as galaxy_api
        from app.core.dependencies import check_rate_limit

        app = FastAPI()
        app.include_router(galaxy_api.router, prefix="/galaxy")
        app.dependency_overrides[check_rate_limit] = lambda: None
        app.dependency_overrides[galaxy_api.get_galaxy_service] = lambda: service
        return TestClient(app)

    def test_a_column_that_is_not_sortable_is_rejected(self, service):
        client = self._client(service)

        response = client.get(
            "/galaxy/kmindex/jobs/0123456789abcdef/results?sort=bogus"
        )

        assert response.status_code == 422
        # The location as well as the code: this endpoint also answers 422 for
        # a job that failed, so only "query"/"sort" proves the value was turned
        # away at the edge rather than after the service tried to serve it.
        assert [error["loc"] for error in response.json()["detail"]] == [
            ["query", "sort"]
        ]

    def test_a_job_id_that_is_not_a_galaxy_id_is_rejected(self, service):
        client = self._client(service)

        response = client.get("/galaxy/kmindex/jobs/job1;rm%20-rf/results")

        assert response.status_code == 422
        assert [error["loc"] for error in response.json()["detail"]] == [
            ["path", "job_id"]
        ]

    def test_a_direction_that_is_not_asc_or_desc_is_rejected(self, service):
        client = self._client(service)

        response = client.get(
            "/galaxy/kmindex/jobs/0123456789abcdef/results?order=sideways"
        )

        assert response.status_code == 422
        assert [error["loc"] for error in response.json()["detail"]] == [
            ["query", "order"]
        ]

    def test_a_good_request_echoes_the_sort_it_applied(self, service):
        service.cache.get = AsyncMock(return_value=_listing(3))
        service.sra_mirror = None
        client = self._client(service)

        response = client.get(
            "/galaxy/kmindex/jobs/0123456789abcdef/results?sort=accession&order=desc"
        )
        body = response.json()

        assert response.status_code == 200
        assert (body["sort"], body["order"]) == ("accession", "desc")
        assert [hit["accession"] for hit in body["hits"]] == [
            "SRR000002",
            "SRR000001",
            "SRR000000",
        ]

    def test_a_failed_job_is_unprocessable(self, service):
        service.get_kmindex_results = AsyncMock(
            side_effect=GalaxyJobFailed("Job job1 failed with state: error")
        )
        client = self._client(service)

        response = client.get("/galaxy/kmindex/jobs/0123456789abcdef/results")

        assert response.status_code == 422
        assert response.json()["detail"] == "Job job1 failed with state: error"

    def test_a_job_still_running_is_accepted(self, service):
        service.get_kmindex_results = AsyncMock(
            side_effect=GalaxyJobNotComplete(
                "Job job1 is not yet complete (state: running)"
            )
        )
        client = self._client(service)

        response = client.get("/galaxy/kmindex/jobs/0123456789abcdef/results")

        assert response.status_code == 202
        assert (
            response.json()["detail"] == "Job job1 is not yet complete (state: running)"
        )

    def test_a_job_still_merging_is_accepted(self, service):
        # The job itself is done, but another request is still merging its
        # shards. Same answer as a job that has not finished, for the same
        # reason: there is nothing to serve yet, so ask again.
        service.get_kmindex_results = AsyncMock(
            side_effect=GalaxyJobAggregating(
                "Results for job job1 are still being merged"
            )
        )
        client = self._client(service)

        response = client.get("/galaxy/kmindex/jobs/0123456789abcdef/results")

        assert response.status_code == 202
        assert (
            response.json()["detail"] == "Results for job job1 are still being merged"
        )

    def test_a_galaxy_side_failure_is_not_reported_as_a_failed_job(self, service):
        # Every BioBlend wrapper in the service starts its message with
        # "Failed to ...", so a 429 from Galaxy's nginx used to match the
        # substring the failed-job branch keyed on and reach the browser as a
        # 422. A client cannot tell "your job died" from "try again" out of
        # that.
        service.get_kmindex_results = AsyncMock(
            side_effect=Exception(
                "Failed to get job status using BioBLEND: "
                "GET: error 429: Too Many Requests"
            )
        )
        client = self._client(service)

        response = client.get("/galaxy/kmindex/jobs/0123456789abcdef/results")

        assert response.status_code == 500


class TestGalaxyServiceTimeouts:
    """Tests that bioblend socket timeouts work and are retried properly."""

    @pytest.mark.asyncio
    async def test_silent_galaxy_times_out(self, monkeypatch):
        import socket
        import threading

        from app.core.config import get_settings

        # Bind a silent socket to accept a connection and drop it
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]

        # Accept one connection in a thread to complete the handshake but send nothing
        def accept_and_hold():
            try:
                conn, _ = sock.accept()
                time.sleep(1.0)
                conn.close()
            except Exception:
                pass

        t = threading.Thread(target=accept_and_hold)
        t.daemon = True
        t.start()

        try:
            monkeypatch.setattr(galaxy_service, "GALAXY_REQUEST_TIMEOUT", 0.1)
            # GALAXY_BASE_URL is derived from GALAXY_API_URL, so this is the knob.
            monkeypatch.setenv("GALAXY_API_URL", f"http://127.0.0.1:{port}/api")
            monkeypatch.setenv("GALAXY_API_KEY", "test-key")
            get_settings.cache_clear()

            cache = MagicMock()
            svc = GalaxyService(cache)

            start = time.monotonic()
            with pytest.raises(Exception) as exc:
                await asyncio.to_thread(svc._fetch_shard, "fake_ds")
            duration = time.monotonic() - start

            # Should fail well before the thread's 1.0s sleep
            assert duration < 0.5
            err_str = str(exc.value).lower()
            assert "timeout" in err_str or "timed out" in err_str
        finally:
            sock.close()
            get_settings.cache_clear()

    @pytest.mark.asyncio
    async def test_download_shard_retries_on_timeout(self, service, monkeypatch):
        monkeypatch.setattr(galaxy_service, "KMINDEX_DOWNLOAD_ATTEMPTS", 2)
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)

        # Make the first call fail with a timeout, and the second succeed
        service.gi.make_get_request = MagicMock(
            side_effect=[
                requests.exceptions.ReadTimeout("Read timed out"),
                MagicMock(status_code=200, content=b'{"IDX_1": {"q": {"SRR1": 1.0}}}'),
            ]
        )

        sem = asyncio.Semaphore(1)
        result = await service._download_shard("ds1", sem)

        assert service.gi.make_get_request.call_count == 2
        assert result == {"IDX_1": {"q": {"SRR1": 1.0}}}

    @pytest.mark.asyncio
    async def test_a_shard_is_one_get_and_a_429_is_retried(self, service, monkeypatch):
        # bioblend's download_dataset asks show_dataset for the state first,
        # doubling the requests a rate-limited Galaxy sees for every shard.
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        service.gi.url = "https://galaxy.example/api"
        service.gi.make_get_request = MagicMock(
            side_effect=[
                MagicMock(status_code=429, text="Too Many Requests"),
                MagicMock(status_code=200, content=b'{"IDX_1": {"q": {"SRR1": 1.0}}}'),
            ]
        )
        service.gi.datasets.show_dataset = MagicMock()

        result = await service._download_shard("ds1", asyncio.Semaphore(1))

        assert result == {"IDX_1": {"q": {"SRR1": 1.0}}}
        assert service.gi.make_get_request.call_count == 2
        assert service.gi.make_get_request.call_args.args == (
            "https://galaxy.example/api/datasets/ds1/display",
        )
        service.gi.datasets.show_dataset.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [502, 503, 504])
    async def test_a_gateway_error_is_retried_like_a_rate_limit(
        self, service, monkeypatch, status
    ):
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        service.gi.url = "https://galaxy.example/api"
        service.gi.make_get_request = MagicMock(
            side_effect=[
                MagicMock(status_code=status, text="Bad Gateway"),
                MagicMock(status_code=200, content=b'{"IDX_1": {"q": {"SRR1": 1.0}}}'),
            ]
        )

        result = await service._download_shard("ds1", asyncio.Semaphore(1))

        assert result == {"IDX_1": {"q": {"SRR1": 1.0}}}

    @pytest.mark.asyncio
    async def test_a_non_retryable_shard_error_gives_up(self, service):
        service.gi.url = "https://galaxy.example/api"
        service.gi.make_get_request = MagicMock(
            return_value=MagicMock(status_code=403, text="Forbidden")
        )

        assert await service._download_shard("ds1", asyncio.Semaphore(1)) is None
        assert service.gi.make_get_request.call_count == 1


def _zip_of(shards: dict) -> bytes:
    """A collection archive as Galaxy serves it: one JSON file per shard."""
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("kmindex query results (json)/", "")
        for name, body in shards.items():
            z.writestr(f"kmindex query results (json)/{name}.json", body)
    return buffer.getvalue()


def _archive_response(payload: bytes, status_code: int = 200, headers=None):
    response = MagicMock(status_code=status_code, text="")
    response.iter_content = MagicMock(return_value=iter([payload]))
    response.headers = requests.structures.CaseInsensitiveDict(
        {"Content-Length": str(len(payload))} if headers is None else headers
    )
    return response


class TestCollectionDownload:
    """
    A kmindex job's shards come down as one collection archive.

    One GET per shard is thousands of requests for an all-index search, which
    Galaxy rate-limits long before the merge finishes. The per-shard path is
    kept as the fallback for when the archive can't be had or can't be trusted.
    """

    @staticmethod
    def _status(shard_count, collection_id="hdca1"):
        outputs = [
            MagicMock(name=f"out{i}", dataset=MagicMock(id=f"ds{i}"))
            for i in range(shard_count)
        ]
        return MagicMock(outputs=outputs, output_collection_id=collection_id)

    @staticmethod
    def _shards(n):
        return {
            f"IDX_{i}": json.dumps({f"IDX_{i}": {"q": {f"SRR{i}": 0.9}}})
            for i in range(n)
        }

    def test_the_collection_id_comes_off_the_job(self):
        job = {"output_collections": {"output": {"src": "hdca", "id": "c1"}}}

        assert galaxy_service._output_collection_id(job) == "c1"
        assert galaxy_service._output_collection_id({}) is None
        # Two collections leave it ambiguous which holds the shards.
        job["output_collections"]["other"] = {"src": "hdca", "id": "c2"}
        assert galaxy_service._output_collection_id(job) is None

    @pytest.mark.asyncio
    async def test_every_shard_comes_from_one_request(self, service):
        service.gi.url = "https://galaxy.example/api"
        service.gi.make_get_request = MagicMock(
            return_value=_archive_response(_zip_of(self._shards(3)))
        )
        service._download_shard = AsyncMock()

        shards = await service._download_collection("job1", self._status(3))

        assert sorted(next(iter(s)) for s in shards) == ["IDX_0", "IDX_1", "IDX_2"]
        assert service.gi.make_get_request.call_count == 1
        assert service.gi.make_get_request.call_args.args == (
            "https://galaxy.example/api/dataset_collections/hdca1/download",
        )
        service._download_shard.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_rate_limited_archive_is_retried(self, service, monkeypatch):
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        service.gi.url = "https://galaxy.example/api"
        service.gi.make_get_request = MagicMock(
            side_effect=[
                _archive_response(b"", status_code=429),
                _archive_response(_zip_of(self._shards(2))),
            ]
        )

        shards = await service._download_collection("job1", self._status(2))

        assert len(shards) == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "drop",
        [
            requests.exceptions.ConnectionError("Connection reset by peer"),
            requests.exceptions.ChunkedEncodingError("Connection broken"),
        ],
    )
    async def test_a_stream_dropped_midway_is_retried_not_abandoned(
        self, service, monkeypatch, drop
    ):
        # Falling back here would be the per-shard flood the archive avoids.
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        service.gi.url = "https://galaxy.example/api"
        dropped = _archive_response(b"")
        dropped.iter_content = MagicMock(side_effect=drop)
        service.gi.make_get_request = MagicMock(
            side_effect=[dropped, _archive_response(_zip_of(self._shards(2)))]
        )
        service._download_shard = AsyncMock()

        shards = await service._download_collection("job1", self._status(2))

        assert len(shards) == 2
        service._download_shard.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_truncated_archive_is_retried(self, service, monkeypatch):
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        service.gi.url = "https://galaxy.example/api"
        whole = _zip_of(self._shards(2))
        service.gi.make_get_request = MagicMock(
            side_effect=[
                _archive_response(whole[: len(whole) // 2]),
                _archive_response(whole),
            ]
        )

        assert len(await service._download_collection("job1", self._status(2))) == 2

    @pytest.mark.asyncio
    async def test_a_short_archive_falls_back_rather_than_reading_as_no_hits(
        self, service
    ):
        service.gi.url = "https://galaxy.example/api"
        service.gi.make_get_request = MagicMock(
            return_value=_archive_response(_zip_of(self._shards(2)))
        )

        assert await service._download_collection("job1", self._status(3)) is None

    @pytest.mark.asyncio
    async def test_non_json_members_are_not_counted_as_shards(self, service):
        import io
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as z:
            for name, body in self._shards(2).items():
                z.writestr(f"results/{name}.json", body)
            z.writestr("results/manifest.txt", "two shards")
        service.gi.url = "https://galaxy.example/api"
        service.gi.make_get_request = MagicMock(
            return_value=_archive_response(buffer.getvalue())
        )

        shards = await service._download_collection("job1", self._status(2))

        assert len(shards) == 2

    @pytest.mark.asyncio
    async def test_a_bad_member_counts_as_a_failed_shard(self, service):
        shards = self._shards(2)
        shards["IDX_1"] = "{not json"
        service.gi.url = "https://galaxy.example/api"
        service.gi.make_get_request = MagicMock(
            return_value=_archive_response(_zip_of(shards))
        )

        result = await service._download_collection("job1", self._status(2))

        assert result.count(None) == 1

    @pytest.mark.asyncio
    async def test_no_collection_means_per_shard_downloads(self, service):
        service.gi.make_get_request = MagicMock()

        assert await service._download_collection("job1", self._status(2, None)) is None
        service.gi.make_get_request.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_merge_falls_back_when_the_archive_fails(self, service):
        service.sra_mirror = None
        service.get_job_status = AsyncMock(return_value=self._status(2))
        service._job_dict = AsyncMock(return_value=None)
        service._download_collection = AsyncMock(return_value=None)
        service._download_shard = AsyncMock(
            side_effect=lambda ds_id, sem: {
                f"IDX_{ds_id[2:]}": {"q": {f"SRR{ds_id[2:]}": 0.9}}
            }
        )
        service.get_job_status.return_value.is_complete = True
        service.get_job_status.return_value.is_successful = True
        service.get_job_status.return_value.job = None

        aggregate = await service._aggregate_shards("job1")

        assert aggregate["shards_searched"] == 2
        assert aggregate["shards_failed"] == 0
        assert service._download_shard.await_count == 2


def _merged_status(dataset_id="merged1"):
    """A finished 0.7.1 job: one merged results dataset and no collection."""
    from app.models.galaxy import GalaxyDataset, GalaxyJobOutput

    status = _status_of("job1")
    status.outputs = [
        GalaxyJobOutput(
            id=dataset_id,
            name="output_merged_json",
            dataset=GalaxyDataset(id=dataset_id, name="output_merged_json"),
        )
    ]
    return status


class TestMergedOutput:
    """
    kmindex_query 0.7.1 writes one merged results file in place of the
    collection. Its top-level keys are the shards the collection used to hold,
    so it has to aggregate exactly as those shards did -- and a job from 0.7.0
    still has to come down through its collection.
    """

    # kmindex's own layout: a key for every shard searched, an empty object
    # for a shard with no hits, and {query: {}} for one whose hits were all
    # under the threshold.
    MERGED = {
        "GENOMIC_BCT_0": {"q1": {"SRR1": 0.9, "SRR2": 0.6}},
        "GENOMIC_BCT_1": {},
        "GENOMIC_PHG_0_null": {"q1": {"SRR3": 0.7}},
        "GENOMIC_PHG_1": {"q1": {}},
    }

    @pytest.fixture()
    def merged(self, service):
        service.sra_mirror = None
        service.gi.url = "https://galaxy.example/api"
        service.get_job_status = AsyncMock(return_value=_merged_status())
        service._job_dict = AsyncMock(
            return_value={
                "params": {
                    "db_opts": json.dumps(
                        {
                            "db_opts_selector": "db",
                            "kmindex": ["GENOMIC_BCT", "GENOMIC_PHG"],
                        }
                    ),
                    "threshold": '"0.5"',
                }
            }
        )
        # None, so a dispatch slip falls through to the per-shard path and
        # trips assert_not_awaited instead of merging a MagicMock.
        service._download_collection = AsyncMock(return_value=None)
        service._download_shard = AsyncMock()
        service.gi.make_get_request = MagicMock(
            return_value=_archive_response(json.dumps(self.MERGED).encode())
        )
        return service

    @pytest.mark.asyncio
    async def test_a_merged_job_is_read_in_one_download(self, merged):
        aggregate = await merged._aggregate_shards("job1")

        assert merged.gi.make_get_request.call_count == 1
        assert merged.gi.make_get_request.call_args.args == (
            "https://galaxy.example/api/datasets/merged1/display",
        )
        merged._download_collection.assert_not_awaited()
        merged._download_shard.assert_not_awaited()
        assert [h["accession"] for h in aggregate["hits"]] == ["SRR1", "SRR3", "SRR2"]
        assert aggregate["query_name"] == "q1"

    @pytest.mark.asyncio
    async def test_shard_accounting_counts_the_shards_inside_the_file(self, merged):
        # One file, but four shards searched -- the results page reports
        # coverage in shards, and "1 of 1" would say nothing.
        aggregate = await merged._aggregate_shards("job1")

        assert aggregate["shards_searched"] == 4
        assert aggregate["shards_with_hits"] == 2
        assert aggregate["shards_failed"] == 0

    @pytest.mark.asyncio
    async def test_hits_are_still_attributed_to_their_index(self, merged):
        aggregate = await merged._aggregate_shards("job1")

        assert {h["shard"] for h in aggregate["hits"]} == {
            "GENOMIC_BCT_0",
            "GENOMIC_PHG_0_null",
        }
        assert aggregate["per_index"] == [
            {"hits_after_cap": 2, "hits_before_cap": 2, "index": "GENOMIC_BCT"},
            {"hits_after_cap": 1, "hits_before_cap": 1, "index": "GENOMIC_PHG"},
        ]

    @pytest.mark.asyncio
    async def test_a_rate_limited_download_is_retried(self, merged, monkeypatch):
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        merged.gi.make_get_request = MagicMock(
            side_effect=[
                _archive_response(b"", status_code=429),
                _archive_response(json.dumps(self.MERGED).encode()),
            ]
        )

        aggregate = await merged._aggregate_shards("job1")

        assert aggregate["total_matches"] == 3
        assert merged.gi.make_get_request.call_count == 2

    @pytest.mark.asyncio
    async def test_a_truncated_download_is_retried(self, merged, monkeypatch):
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        whole = json.dumps(self.MERGED).encode()
        merged.gi.make_get_request = MagicMock(
            side_effect=[
                _archive_response(whole[: len(whole) // 2]),
                _archive_response(whole),
            ]
        )

        assert (await merged._aggregate_shards("job1"))["total_matches"] == 3
        assert merged.gi.make_get_request.call_count == 2

    @pytest.mark.asyncio
    async def test_a_download_cut_inside_a_character_is_retried(
        self, merged, monkeypatch
    ):
        # Cut mid-way through a multi-byte character, the bytes fail to decode
        # before they ever fail to parse.
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        whole = json.dumps(
            {"GENOMIC_BCT_0": {"r\u00e9sum\u00e9": {"SRR1": 0.9}}}, ensure_ascii=False
        ).encode()
        cut = whole.index("\u00e9".encode()) + 1
        merged.gi.make_get_request = MagicMock(
            side_effect=[
                _archive_response(whole[:cut]),
                _archive_response(whole),
            ]
        )

        assert (await merged._aggregate_shards("job1"))["total_matches"] == 1
        assert merged.gi.make_get_request.call_count == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "response, requests",
        [
            # Worth waiting out: the whole budget, then fail.
            (
                lambda: _archive_response(b"", status_code=503),
                galaxy_service.KMINDEX_MERGED_ATTEMPTS,
            ),
            # Gone or refused, or read fine and wrong: asking again won't help.
            (lambda: _archive_response(b"", status_code=404), 1),
            (lambda: _archive_response(b"{}"), 1),
            (lambda: _archive_response(b"[]"), 1),
            (
                lambda: _archive_response(
                    b'{"IDX_0": {"q": {"SRR1": 0.9}}, "IDX_1": [1]}'
                ),
                1,
            ),
            # kmindex writes {} for a shard with no hits, never null, so a null
            # can't be read as one searched clean.
            (
                lambda: _archive_response(
                    b'{"IDX_0": {"q": {"SRR1": 0.9}}, "IDX_1": null}'
                ),
                1,
            ),
        ],
        ids=[
            "unavailable",
            "gone",
            "no-shards",
            "not-a-dict",
            "shard-not-a-dict",
            "shard-null",
        ],
    )
    async def test_an_unreadable_file_fails_uncached(
        self, merged, monkeypatch, response, requests
    ):
        # The file is the whole result. Read as zero hits, it would be cached
        # as a complete answer to a query that matched things.
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        sent = []

        def answer(*a, **k):
            sent.append(response())
            return sent[-1]

        merged.gi.make_get_request = MagicMock(side_effect=answer)

        # Named, so the log line says which job's results to go and look at.
        with pytest.raises(Exception, match="kmindex job job1: .*merged results"):
            await merged._aggregate_shards("job1")

        assert len(sent) == requests
        for r in sent:
            r.close.assert_called_once()
        merged.cache.set.assert_not_called()
        merged._download_shard.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_empty_file_fails_the_job(self, merged, monkeypatch, caplog):
        # Galaxy Test has finished kmindex jobs "ok" with a 0-byte merged file.
        # Nothing will ever fill it, so it is the job that failed: asking again
        # only repeats the error on every read, and a partner should be told
        # to resubmit rather than handed a 502.
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        sent = []

        def answer(*a, **k):
            sent.append(_archive_response(b""))
            return sent[-1]

        merged.gi.make_get_request = MagicMock(side_effect=answer)
        merged.gi.make_delete_request = MagicMock(
            return_value=MagicMock(
                status_code=200, json=lambda: {"success_count": 1, "errors": []}
            )
        )

        with caplog.at_level("WARNING", logger=galaxy_service.logger.name):
            with pytest.raises(GalaxyJobFailed, match="job1.*empty") as failed:
                await merged._aggregate_shards("job1")

        # The endpoints answer a failed job without logging, and this is
        # Galaxy misbehaving rather than the caller, so it leaves a trace here.
        assert [r.levelname for r in caplog.records] == ["WARNING"]
        assert "job1" in caplog.text and "merged1" in caplog.text
        # Which dataset is for the log; the message goes out to callers.
        assert "merged1" not in str(failed.value)
        assert len(sent) == 1
        sent[0].close.assert_called_once()
        merged.cache.set.assert_not_called()
        # Deleted, not purged: Galaxy's job cache skips a job with a deleted
        # output, so the same search sent again runs instead of coming back
        # as a copy of this one.
        merged.gi.make_delete_request.assert_called_once_with(
            "https://galaxy.example/api/datasets",
            payload={"datasets": [{"id": "merged1", "src": "hda"}]},
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "response",
        [
            MagicMock(status_code=403, text="no"),
            MagicMock(
                status_code=200,
                json=lambda: {"success_count": 0, "errors": [{"dataset": "x"}]},
            ),
        ],
        ids=["http-error", "refused-in-body"],
    )
    async def test_an_empty_file_it_cant_delete_still_fails_the_job(
        self, merged, caplog, response
    ):
        merged.gi.make_get_request = MagicMock(return_value=_archive_response(b""))
        merged.gi.make_delete_request = MagicMock(return_value=response)

        with caplog.at_level("WARNING", logger=galaxy_service.logger.name):
            with pytest.raises(GalaxyJobFailed, match="empty"):
                await merged._aggregate_shards("job1")

        assert "could not delete" in caplog.text
        assert all(r.levelname == "WARNING" for r in caplog.records)

    @pytest.mark.asyncio
    async def test_an_empty_file_on_the_legacy_galaxy_is_left_alone(self, merged):
        # The legacy Galaxy is read-only, and a resubmit goes to the primary,
        # whose job cache is its own, so there's nothing to clear.
        merged.target = dataclasses.replace(merged.target, legacy=True)
        merged.gi.make_get_request = MagicMock(return_value=_archive_response(b""))

        with pytest.raises(GalaxyJobFailed, match="empty"):
            await merged._aggregate_shards("job1")

        merged.gi.make_delete_request.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_empty_file_reaches_a_results_read_as_a_failed_job(self, merged):
        # The endpoints turn GalaxyJobFailed into a 422 only if the read lets
        # it out as itself, and the merge claim has to come off for the next
        # read to find the same answer rather than "still being merged".
        merged.gi.make_get_request = MagicMock(return_value=_archive_response(b""))

        with pytest.raises(GalaxyJobFailed, match="empty"):
            await merged.get_kmindex_results("job1", lane="partner")

        assert merged.gi.make_get_request.call_count == 1
        merged.cache.set.assert_not_called()
        merged.cache.delete.assert_awaited_once_with(merged._aggregating_key("job1"))

    @pytest.mark.asyncio
    async def test_an_empty_chunked_body_is_the_file(self, merged):
        # Chunked encoding ends with an explicit last chunk, so a cut-off
        # stream raises; an empty one that ends cleanly is the file.
        merged.gi.make_get_request = MagicMock(
            return_value=_archive_response(
                b"", headers={"Transfer-Encoding": "chunked"}
            )
        )

        with pytest.raises(GalaxyJobFailed, match="empty"):
            await merged._aggregate_shards("job1")

        assert merged.gi.make_get_request.call_count == 1

    @pytest.mark.asyncio
    async def test_a_file_where_no_shard_matched_is_zero_hits_not_a_failure(
        self, merged
    ):
        # The line between "matched nothing" and "empty file": kmindex keys
        # every shard it searched, so a search with no hits is still a file.
        nothing = {
            "GENOMIC_BCT_0": {},
            "GENOMIC_BCT_1": {"q1": {}},
            "GENOMIC_PHG_0": {},
        }
        merged.gi.make_get_request = MagicMock(
            return_value=_archive_response(json.dumps(nothing).encode())
        )

        aggregate = await merged._aggregate_shards("job1")

        assert aggregate["total_matches"] == 0
        assert aggregate["hits"] == []
        assert aggregate["shards_searched"] == 3
        assert aggregate["shards_with_hits"] == 0
        assert aggregate["shards_failed"] == 0
        merged.gi.make_delete_request.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unframed_empty_body_is_retried_not_a_failed_job(
        self, merged, monkeypatch
    ):
        # With neither Content-Length nor chunking, the body ends wherever the
        # connection does, so a drop before the first byte reads as a clean,
        # empty 200. That says nothing about the file, so it mustn't fail the
        # job and send the caller off to resubmit.
        monkeypatch.setattr(galaxy_service, "KMINDEX_BACKOFF_SECONDS", 0.01)
        sent = []

        def answer(*a, **k):
            sent.append(_archive_response(b"", headers={"Connection": "close"}))
            return sent[-1]

        merged.gi.make_get_request = MagicMock(side_effect=answer)

        with pytest.raises(Exception, match="could not read merged results") as e:
            await merged._aggregate_shards("job1")

        assert not isinstance(e.value, GalaxyJobFailed)
        assert len(sent) == galaxy_service.KMINDEX_MERGED_ATTEMPTS
        merged.cache.set.assert_not_called()
        merged.gi.make_delete_request.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_older_job_still_reads_its_collection(self, merged):
        # Results links for jobs run before 0.7.1 have to keep loading.
        from app.models.galaxy import GalaxyDataset, GalaxyJobOutput

        old = _status_of("job1")
        old.outputs = [
            GalaxyJobOutput(
                id=f"ds{i}",
                name=f"__new_primary_file_output_json|IDX_{i}__",
                dataset=GalaxyDataset(id=f"ds{i}", name="x"),
            )
            for i in range(2)
        ]
        old.output_collection_id = "hdca1"
        merged.get_job_status = AsyncMock(return_value=old)
        merged._download_collection = AsyncMock(
            return_value=[{"IDX_0": {"q": {"SRR1": 0.9}}}, {"IDX_1": {}}]
        )

        aggregate = await merged._aggregate_shards("job1")

        merged._download_collection.assert_awaited_once()
        merged.gi.make_get_request.assert_not_called()
        assert aggregate["shards_searched"] == 2


def _status_of(job_id, copied_from=None):
    """A finished job's status, as get_job_status would build it."""
    return GalaxyJobStatus(
        copied_from_job_id=copied_from,
        created_time="t0",
        is_complete=True,
        is_successful=True,
        job_id=job_id,
        state="ok",
        updated_time="t1",
    )


class TestJobCacheCopies:
    """
    Galaxy answers a repeated query with a copy of the finished job, under a
    new id. A classroom of copies has to read one aggregate, built once under
    the original, rather than each re-merging thousands of shards from Galaxy.
    """

    @pytest.fixture()
    def wired(self, service):
        store = {}
        service.sra_mirror = None
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))

        async def _set(key, value, ttl=None):
            store[key] = value
            return True

        service.cache.set = AsyncMock(side_effect=_set)
        statuses = {
            "orig": _status_of("orig"),
            "copy1": _status_of("copy1", copied_from="orig"),
            "copy2": _status_of("copy2", copied_from="orig"),
        }
        service.get_job_status = AsyncMock(side_effect=lambda job_id: statuses[job_id])
        merged = []

        async def _aggregate(job_id, status=None):
            merged.append(job_id)
            store[f"{KMINDEX_AGG_CACHE_PREFIX}:{job_id}"] = _listing(2)
            return _listing(2)

        service._aggregate_shards = AsyncMock(side_effect=_aggregate)
        service._export_state = MagicMock(
            return_value={"bytes": None, "rows": None, "status": "unavailable"}
        )
        return service, store, merged

    @pytest.mark.asyncio
    async def test_copies_share_one_merge_under_the_original(self, wired):
        service, _, merged = wired

        first = await service.get_kmindex_results("copy1")
        second = await service.get_kmindex_results("copy2")

        assert merged == ["orig"]
        # Each caller's page still names the job they asked for.
        assert (first.job_id, second.job_id) == ("copy1", "copy2")
        assert first.total_hits == second.total_hits == 2
        # The export file was written under the original, so that's where its
        # state is read from.
        assert service._export_state.call_args.args[1] == "orig"

    @pytest.mark.asyncio
    async def test_a_copys_merge_is_claimed_under_the_original(self, wired):
        service, _, _ = wired

        await service.get_kmindex_results("copy1")

        claimed = service.cache.claim.call_args.args[0]
        assert claimed == service._aggregating_key("orig")

    @pytest.mark.asyncio
    async def test_a_copy_waiting_on_a_merge_hears_its_own_id(self, wired):
        # The partner API hands this message back as the 202 detail, and the
        # original's id belongs to whoever ran it first.
        service, store, _ = wired
        store[service._aggregating_key("orig")] = True

        with pytest.raises(GalaxyJobAggregating) as raised:
            await service.get_kmindex_results("copy1")

        assert "copy1" in str(raised.value)
        assert "orig" not in str(raised.value)

    @pytest.mark.asyncio
    async def test_a_job_that_isnt_a_copy_is_its_own_source(self, wired):
        service, _, merged = wired

        assert await service.source_job_id("orig") == "orig"
        await service.get_kmindex_results("orig")
        assert merged == ["orig"]

    @pytest.mark.asyncio
    async def test_an_unreadable_original_stops_at_the_copy(self, service):
        # The copy's outputs are still the original's datasets, so merging the
        # copy itself is the right fallback when the link can't be followed.
        async def _status(job_id):
            if job_id == "orig":
                raise GalaxyJobNotFound("purged")
            return _status_of(job_id, copied_from="orig")

        service.get_job_status = AsyncMock(side_effect=_status)
        assert await service.source_job_id("copy1") == "copy1"

    @pytest.mark.asyncio
    async def test_a_copy_cycle_does_not_spin(self, service):
        statuses = {
            "a": _status_of("a", copied_from="b"),
            "b": _status_of("b", copied_from="a"),
        }
        service.get_job_status = AsyncMock(side_effect=lambda job_id: statuses[job_id])
        assert await service.source_job_id("a") == "b"
        assert service.get_job_status.await_count == 2

    @pytest.mark.asyncio
    async def test_the_assistant_read_follows_a_cached_copy_link(self, wired):
        service, store, _ = wired
        await service.get_kmindex_results("orig")
        store["galaxy:job_status:copy1"] = _status_of(
            "copy1", copied_from="orig"
        ).model_dump()
        service.get_job_status = AsyncMock(side_effect=AssertionError("Galaxy"))

        page = await service.get_cached_kmindex_results("copy1")

        assert page is not None
        assert page.job_id == "copy1"
        assert page.total_hits == 2

    @pytest.mark.asyncio
    async def test_a_filtered_page_of_a_copy_reads_the_originals_export(
        self, wired, monkeypatch, tmp_path
    ):
        service, _, merged = wired
        service._filterable_export = AsyncMock(return_value=tmp_path / "x.parquet")
        service._fill_biosample = AsyncMock()
        monkeypatch.setattr(
            galaxy_service.kmindex_filters,
            "subset_page",
            lambda *args: {"hits": [], "matched": 0},
        )

        page = await service.get_filtered_kmindex_results(
            "copy1", KmindexFilters(platform=["ILLUMINA"])
        )

        assert merged == ["orig"]
        assert service._filterable_export.call_args.args[1] == "orig"
        assert service._export_state.call_args.args[1] == "orig"
        assert page.job_id == "copy1"
        assert page.filtered

    @pytest.mark.asyncio
    async def test_a_filtered_summary_of_a_copy_reads_the_originals_export(self, wired):
        service, _, _ = wired
        service._filterable_export = AsyncMock(
            side_effect=KmindexFiltersUnavailable("none")
        )

        with pytest.raises(KmindexFiltersUnavailable):
            await service.get_filtered_kmindex_summary(
                "copy1", KmindexFilters(platform=["ILLUMINA"])
            )

        assert service._filterable_export.call_args.args[1] == "orig"


class TestExportOfACopy:
    """A job-cache copy's export is the file its original wrote."""

    @pytest.mark.asyncio
    async def test_the_file_is_found_under_the_original_and_named_for_the_copy(
        self, tmp_path, monkeypatch
    ):
        import duckdb

        from app.api.v1 import galaxy as galaxy_module

        path = tmp_path / "export.parquet"
        duckdb.sql(
            "COPY (SELECT * FROM (VALUES ('SRR1', 0.9)) t(accession, score)) "
            f"TO '{path}' (FORMAT parquet)"
        )
        looked_up = []
        monkeypatch.setattr(
            galaxy_module,
            "export_file_path",
            lambda _d, job_id: (
                looked_up.append(job_id)
                or (path if job_id == "orig" else tmp_path / "none.parquet")
            ),
        )
        monkeypatch.setattr(galaxy_service, "export_is_current", lambda _p: True)
        galaxy = MagicMock()
        galaxy.is_available.return_value = True
        galaxy.source_job_id = AsyncMock(return_value="orig")

        response = await galaxy_module.serve_kmindex_export("copy1", "parquet", galaxy)

        assert looked_up == ["copy1", "orig"]
        assert "copy1" in response.headers["content-disposition"]

    @pytest.mark.asyncio
    async def test_an_original_with_its_own_file_never_asks_galaxy(
        self, tmp_path, monkeypatch
    ):
        import duckdb

        from app.api.v1 import galaxy as galaxy_module

        path = tmp_path / "export.parquet"
        duckdb.sql(
            "COPY (SELECT * FROM (VALUES ('SRR1', 0.9)) t(accession, score)) "
            f"TO '{path}' (FORMAT parquet)"
        )
        monkeypatch.setattr(galaxy_module, "export_file_path", lambda _d, _j: path)
        monkeypatch.setattr(galaxy_service, "export_is_current", lambda _p: True)
        galaxy = MagicMock()
        galaxy.is_available.return_value = True
        galaxy.source_job_id = AsyncMock(side_effect=AssertionError("Galaxy"))

        response = await galaxy_module.serve_kmindex_export("orig", "parquet", galaxy)

        assert "orig" in response.headers["content-disposition"]
        galaxy.source_job_id.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_filtered_download_of_a_copy_is_cut_from_the_originals_file(
        self, tmp_path, monkeypatch
    ):
        from app.api.v1 import galaxy as galaxy_module

        path = tmp_path / "export.parquet"
        path.write_bytes(b"")
        looked_up = []
        monkeypatch.setattr(
            galaxy_module,
            "export_file_path",
            lambda _d, job_id: (
                looked_up.append(job_id)
                or (path if job_id == "orig" else tmp_path / "none.parquet")
            ),
        )
        monkeypatch.setattr(galaxy_service, "export_is_current", lambda _p: True)
        monkeypatch.setattr(galaxy_module, "subset_row_count", lambda _p, _f: 1)
        monkeypatch.setattr(
            galaxy_module, "iter_subset_tsv", lambda _p, _f: iter([b"SRR1\t0.9\n"])
        )
        galaxy = MagicMock()
        galaxy.is_available.return_value = True
        galaxy.source_job_id = AsyncMock(return_value="orig")

        # Through the endpoint, so the filtered branch is held to passing the
        # service along too.
        response = await galaxy_module.export_kmindex_results(
            "copy1",
            format="tsv",
            filters=KmindexFilters(platform=["ILLUMINA"]),
            galaxy_service=galaxy,
            _rate_limit=None,
        )

        assert looked_up == ["copy1", "orig"]
        disposition = response.headers["content-disposition"]
        assert "copy1" in disposition and "filtered" in disposition


class TestCopyLinkIsRemembered:
    @pytest.mark.asyncio
    async def test_a_resolved_copy_needs_no_galaxy_afterwards(self, service):
        store = {}
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))

        async def _set(key, value, ttl=None):
            store[key] = value
            return True

        service.cache.set = AsyncMock(side_effect=_set)
        statuses = {
            "orig": _status_of("orig"),
            "copy1": _status_of("copy1", copied_from="orig"),
        }
        service.get_job_status = AsyncMock(side_effect=lambda job_id: statuses[job_id])
        assert await service.source_job_id("copy1") == "orig"

        # Galaxy goes away: the export link the results page offered still
        # finds its file under the original.
        service.get_job_status = AsyncMock(side_effect=RuntimeError("down"))
        assert await service.source_job_id("copy1") == "orig"
        service.get_job_status.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_remembered_link_resolves_with_galaxy_off(self, service):
        store = {}
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))
        store[service._copy_of_key("copy1")] = "orig"
        service.gi = None

        assert not service.is_available()
        assert await service.source_job_id("copy1") == "orig"
        assert await service.source_job_id("orig") == "orig"

    @pytest.mark.asyncio
    async def test_a_chain_cut_short_by_a_failed_read_is_not_remembered(self, service):
        store = {}
        service.cache.make_key = MagicMock(
            side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
        )
        service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))

        async def _set(key, value, ttl=None):
            store[key] = value
            return True

        service.cache.set = AsyncMock(side_effect=_set)
        statuses = {
            "orig": _status_of("orig"),
            "c1": _status_of("c1", copied_from="orig"),
            "c2": _status_of("c2", copied_from="c1"),
        }
        orig_down = True

        async def _status(job_id):
            if job_id == "orig" and orig_down:
                raise RuntimeError("transient")
            return statuses[job_id]

        service.get_job_status = AsyncMock(side_effect=_status)

        # It stops at the last job that answered, as before, but says nothing
        # of it for the next read.
        assert await service.source_job_id("c2") == "c1"
        assert store == {}

        orig_down = False
        assert await service.source_job_id("c2") == "orig"
        assert list(store.values()) == ["orig"]


KMINDEX_TOOL = "toolshed.g2.bx.psu.edu/repos/iuc/kmindex/kmindex_query/0.7.1+galaxy0"


def _kmindex_job(fasta_id="query1", copied_from=None, **overrides):
    """A kmindex job dict as a plain show_job returns it."""
    job = {
        "copied_from_job_id": copied_from,
        "create_time": "2026-11-01T12:34:56.789012",
        "id": "job1",
        "inputs": {"fastx": {"id": fasta_id, "src": "hda", "uuid": "u"}},
        "outputs": {"output_merged_json": {"id": "merged1", "src": "hda"}},
        "params": {
            "db_opts": json.dumps(
                {
                    "__current_case__": 0,
                    "db_opts_selector": "db",
                    "kmindex": ["GENOMIC_BCT", "METAGENOMIC_ENV"],
                }
            ),
            "format": '"json"',
            "threshold": "0.7",
            "zvalue": "5",
        },
        "state": "ok",
        "tool_id": KMINDEX_TOOL,
        "tool_version": "0.7.1+galaxy0",
        "update_time": "2026-11-01T12:40:00",
    }
    job.update(overrides)
    return job


class _Displayed:
    """A dataset display response, read whole or streamed in chunks."""

    def __init__(self, status_code, body, chunk=1024):
        self.status_code = status_code
        self.content = body
        self.text = body.decode("utf-8", "replace")
        self.chunks_read = 0
        self._chunk = chunk

    def iter_content(self, chunk_size=1):
        for start in range(0, len(self.content), self._chunk):
            self.chunks_read += 1
            yield self.content[start : start + self._chunk]

    def close(self):
        pass


def _display(contents):
    """make_get_request, answering a dataset display from `contents` by id."""

    def _get(url, params=None, **kwargs):
        dataset_id = url.rsplit("/", 2)[-2]
        if dataset_id not in contents:
            return _Displayed(404, b"No such dataset")
        body = contents[dataset_id]
        return _Displayed(200, body if isinstance(body, bytes) else body.encode())

    return MagicMock(side_effect=_get)


def _store_cache(service):
    """Give the service a dict-backed cache, and return the dict."""
    store = {}
    service.cache.make_key = MagicMock(
        side_effect=lambda prefix, params: f"{prefix}:{params['job_id']}"
    )
    service.cache.get = AsyncMock(side_effect=lambda key: store.get(key))

    async def _set(key, value, ttl=None):
        store[key] = value
        return True

    service.cache.set = AsyncMock(side_effect=_set)
    return store


class TestKmindexQuery:
    """
    The query a search ran, and the parameters it ran at, read back off Galaxy.

    We keep no query sequences ourselves, so the job's own input dataset is
    the record of what was searched -- the same bytes kmindex saw.
    """

    FASTA = ">16S fragment\nACGTACGTACGTACGTACGTACGTACGTACGTACGT\n"

    @pytest.fixture()
    def wired(self, service):
        jobs = {"job1": _kmindex_job()}
        service.gi.url = "https://galaxy.example/api"
        service.gi.jobs.show_job = MagicMock(side_effect=lambda job_id: jobs[job_id])
        service.gi.make_get_request = _display({"query1": self.FASTA})
        service.get_job_status = AsyncMock(
            side_effect=lambda job_id: _status_of(
                job_id, copied_from=jobs[job_id].get("copied_from_job_id")
            )
        )
        _store_cache(service)
        return service, jobs

    @pytest.mark.asyncio
    async def test_the_query_and_every_parameter_come_off_the_job(self, wired):
        service, _ = wired

        query = await service.get_kmindex_query("job1")

        assert query == {
            "galaxy_url": service.target.base_url,
            "indexes": ["GENOMIC_BCT", "METAGENOMIC_ENV"],
            "kmer_size": 31,
            "query_fasta": self.FASTA,
            "search_date": "2026-11-01T12:34:56.789012+00:00",
            "threshold": 0.7,
            "tool_id": KMINDEX_TOOL,
            "tool_version": "0.7.1+galaxy0",
            "zvalue": 5,
        }
        # The input dataset, displayed raw rather than as a preview.
        url = service.gi.make_get_request.call_args.args[0]
        assert url == "https://galaxy.example/api/datasets/query1/display"
        assert service.gi.make_get_request.call_args.kwargs["params"] == {
            "preview": "false"
        }

    @pytest.mark.asyncio
    async def test_an_unnamed_query_comes_back_under_the_header_it_was_given(
        self, wired
    ):
        service, _ = wired
        sent = galaxy_service._normalized_fasta(
            KmindexQuerySubmission(
                indexes=["GENOMIC_BCT"], sequence="ACGTACGTAC\nGTACGT"
            ).sequence
        )
        service.gi.make_get_request = _display({"query1": sent})

        query = await service.get_kmindex_query("job1")

        assert query["query_fasta"] == f">{UNNAMED_QUERY}\nACGTACGTAC\nGTACGT\n"

    @pytest.mark.asyncio
    async def test_it_is_read_from_galaxy_once(self, wired):
        service, _ = wired

        first = await service.get_kmindex_query("job1")
        second = await service.get_kmindex_query("job1")

        assert first == second
        assert service.gi.make_get_request.call_count == 1
        # The repeat answers from Redis without even a status read.
        assert service.get_job_status.await_count == 1

    @pytest.mark.asyncio
    async def test_a_copy_answers_with_its_originals_query(self, wired):
        service, jobs = wired
        jobs["orig"] = _kmindex_job(
            fasta_id="orig_query", create_time="2026-10-01T09:00:00"
        )
        jobs["copy1"] = _kmindex_job(
            fasta_id="copy_query",
            copied_from="orig",
            create_time="2026-11-02T09:00:00",
        )
        service.gi.make_get_request = _display({"orig_query": self.FASTA})

        query = await service.get_kmindex_query("copy1")

        assert query["query_fasta"] == self.FASTA
        # When the search ran is when the original did: its results are the
        # ones the copy serves.
        assert query["search_date"] == "2026-10-01T09:00:00+00:00"

    @pytest.mark.asyncio
    async def test_a_copy_asked_after_its_original_reads_galaxy_once(self, wired):
        service, jobs = wired
        store = _store_cache(service)
        jobs["orig"] = _kmindex_job(fasta_id="orig_query")
        jobs["copy1"] = _kmindex_job(fasta_id="copy_query", copied_from="orig")
        service.gi.make_get_request = _display({"orig_query": self.FASTA})

        original = await service.get_kmindex_query("orig")
        copy = await service.get_kmindex_query("copy1")
        again = await service.get_kmindex_query("copy1")

        assert copy == again == original
        assert service.gi.jobs.show_job.call_count == 1
        assert service.gi.make_get_request.call_count == 1
        # One record, under the original; the copy only keeps its link to it.
        assert [
            k for k in store if k.startswith(galaxy_service.KMINDEX_QUERY_PREFIX)
        ] == [f"{galaxy_service.KMINDEX_QUERY_PREFIX}:orig"]
        # The second ask of the copy resolved from Redis alone.
        assert service.get_job_status.await_count == 3

    @pytest.mark.asyncio
    async def test_an_unknown_job_is_not_found(self, service):
        from bioblend import ConnectionError as BioblendConnectionError

        _store_cache(service)
        service.gi.jobs.show_job = MagicMock(
            side_effect=BioblendConnectionError("gone", status_code=404, body="")
        )

        with pytest.raises(GalaxyJobNotFound):
            await service.get_kmindex_query("0123456789abcdef")

    @pytest.mark.asyncio
    async def test_a_job_that_is_not_a_search_has_no_query(self, wired):
        service, jobs = wired
        jobs["job1"] = _kmindex_job(tool_id="random_lines1")

        with pytest.raises(galaxy_service.KmindexQueryUnavailable):
            await service.get_kmindex_query("job1")

    @pytest.mark.asyncio
    async def test_a_purged_query_dataset_is_unavailable(self, wired):
        service, _ = wired
        service.gi.make_get_request = _display({})

        with pytest.raises(galaxy_service.KmindexQueryUnavailable):
            await service.get_kmindex_query("job1")

    @pytest.mark.asyncio
    async def test_an_oversized_query_is_unavailable_without_reading_it_all(
        self, wired
    ):
        # Any kmindex job the credential can read is served, not only ones
        # submitted through our 5,000-base form, so the read has to be bounded.
        service, _ = wired
        responses = []
        display = _display({"query1": b">big\n" + b"A" * (1 << 20)})

        def _get(*args, **kwargs):
            responses.append(display(*args, **kwargs))
            return responses[-1]

        service.gi.make_get_request = MagicMock(side_effect=_get)

        with pytest.raises(galaxy_service.KmindexQueryUnavailable):
            await service.get_kmindex_query("job1")

        assert service.gi.make_get_request.call_args.kwargs["stream"] is True
        limit = galaxy_service.KMINDEX_QUERY_MAX_BYTES
        assert responses[0].chunks_read <= limit // 1024 + 1
        # Nothing worth a month in Redis came of it.
        assert not service.cache.set.await_count

    @pytest.mark.asyncio
    async def test_a_query_at_the_cap_is_served(self, wired):
        service, _ = wired
        body = ">q\n" + "A" * (galaxy_service.KMINDEX_QUERY_MAX_BYTES - 4) + "\n"
        service.gi.make_get_request = _display({"query1": body})

        query = await service.get_kmindex_query("job1")

        assert query["query_fasta"] == body

    @pytest.mark.asyncio
    async def test_a_query_that_is_not_text_is_unavailable(self, wired):
        # kmindex_query accepts gzip'd FASTA, which isn't a query we can hand
        # back as text; that is "no query to download", not Galaxy failing.
        service, _ = wired
        service.gi.make_get_request = _display({"query1": b"\x1f\x8b\x08\xff"})

        with pytest.raises(galaxy_service.KmindexQueryUnavailable):
            await service.get_kmindex_query("job1")

    @pytest.mark.asyncio
    async def test_asking_never_merges(self, wired):
        service, _ = wired
        service._aggregate_shards = AsyncMock(side_effect=AssertionError("merged"))

        await service.get_kmindex_query("job1")

        service._aggregate_shards.assert_not_awaited()


class TestExportFooter:
    """The export is written with its search's query and parameters."""

    FASTA = ">16S fragment\nACGTACGTAC\n"

    @pytest.mark.asyncio
    async def test_the_footer_carries_the_query_and_parameters_but_no_job_id(
        self, service, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        _store_cache(service)
        service.gi.url = "https://galaxy.example/api"
        service.gi.jobs.show_job = MagicMock(return_value=_kmindex_job())
        service.gi.make_get_request = _display({"query1": self.FASTA})
        service.get_job_status = AsyncMock(
            return_value=TestExportOfTheFullMatchSet._status(1)
        )
        service._download_shard = AsyncMock(
            return_value={"GENOMIC_BCT_10_null": {"q": {"SRR000001": 1.0}}}
        )
        mirror = TestExportOfTheFullMatchSet()._mirror(
            service, {"rows": 1, "status": "available"}
        )

        await service._aggregate_shards("2f780abfeae3f54e")

        footer = mirror.export_hits.call_args.kwargs["metadata"]
        assert footer == {
            "logan.galaxy_url": service.target.base_url,
            "logan.indexes": '["GENOMIC_BCT", "METAGENOMIC_ENV"]',
            "logan.kmer_size": "31",
            "logan.metadata_version": "1",
            "logan.query_fasta": self.FASTA,
            "logan.search_date": "2026-11-01T12:34:56.789012+00:00",
            "logan.threshold": "0.7",
            "logan.tool_id": KMINDEX_TOOL,
            "logan.tool_version": "0.7.1+galaxy0",
            "logan.zvalue": "5",
        }
        assert not any("2f780abfeae3f54e" in value for value in footer.values())
        assert not any("job" in key for key in footer)

    @pytest.mark.asyncio
    async def test_a_query_galaxy_wont_return_costs_the_footer_not_the_file(
        self, service, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        _store_cache(service)
        service.gi.jobs.show_job = MagicMock(return_value=_kmindex_job())
        service.gi.make_get_request = _display({})
        service.get_job_status = AsyncMock(
            return_value=TestExportOfTheFullMatchSet._status(1)
        )
        service._download_shard = AsyncMock(
            return_value={"GENOMIC_BCT_10_null": {"q": {"SRR000001": 1.0}}}
        )
        mirror = TestExportOfTheFullMatchSet()._mirror(
            service, {"rows": 1, "status": "available"}
        )

        await service._aggregate_shards("job1")

        mirror.export_hits.assert_called_once()
        assert mirror.export_hits.call_args.kwargs["metadata"] is None

    def _cold(self, service, monkeypatch, tmp_path):
        """A finished search whose show_job answers status, outputs and query."""
        monkeypatch.setattr(service.settings, "KMINDEX_EXPORT_DIR", str(tmp_path))
        _store_cache(service)
        service.gi.url = "https://galaxy.example/api"
        service.gi.jobs.show_job = MagicMock(
            return_value=_kmindex_job(outputs={"out0": {"id": "ds0", "src": "hda"}})
        )
        service.gi.datasets.show_dataset = MagicMock(
            side_effect=lambda ds_id: {
                "id": ds_id,
                "name": ds_id,
                "state": "ok",
                "file_ext": "json",
            }
        )
        service.gi.make_get_request = _display({"query1": self.FASTA})
        service._download_shard = AsyncMock(
            return_value={"GENOMIC_BCT_10_null": {"q": {"SRR000001": 1.0}}}
        )
        return TestExportOfTheFullMatchSet()._mirror(
            service, {"rows": 1, "status": "available"}
        )

    @pytest.mark.asyncio
    async def test_a_cold_merge_reads_the_job_once(
        self, service, monkeypatch, tmp_path
    ):
        # The status read already holds the job dict the footer is built from;
        # the merge's parameters and the footer's come off that one copy.
        mirror = self._cold(service, monkeypatch, tmp_path)

        aggregate = await service._aggregate_shards("job1")

        assert service.gi.jobs.show_job.call_count == 1
        footer = mirror.export_hits.call_args.kwargs["metadata"]
        assert footer["logan.query_fasta"] == self.FASTA
        assert footer["logan.indexes"] == '["GENOMIC_BCT", "METAGENOMIC_ENV"]'
        assert {s["index"] for s in aggregate["per_index"]} == {
            "GENOMIC_BCT",
            "METAGENOMIC_ENV",
        }

    @pytest.mark.asyncio
    async def test_a_cached_status_still_reads_the_job_once(
        self, service, monkeypatch, tmp_path
    ):
        # The results page polls status to completion first, so the merge
        # usually starts from the status cache, which carries no job dict.
        mirror = self._cold(service, monkeypatch, tmp_path)
        await service.get_job_status("job1")
        service.gi.jobs.show_job.reset_mock()

        await service._aggregate_shards("job1")

        assert service.gi.jobs.show_job.call_count == 1
        assert mirror.export_hits.call_args.kwargs["metadata"]["logan.zvalue"] == "5"

    @pytest.mark.asyncio
    async def test_no_export_asks_galaxy_for_no_query(self, service):
        # Exports off is the default deployment; it shouldn't pay a show_job
        # and a download per aggregation for a footer nothing writes.
        service.sra_mirror = None
        service._kmindex_query_record = AsyncMock(side_effect=AssertionError("asked"))
        TestExportOfTheFullMatchSet()._wire(service, hits=2)

        await service._aggregate_shards("job1")

        service._kmindex_query_record.assert_not_awaited()

    def test_values_galaxy_did_not_give_are_left_out(self):
        footer = galaxy_service.export_metadata(
            {
                "indexes": None,
                "kmer_size": 31,
                "query_fasta": ">q\nACGT\n",
                "threshold": None,
                "zvalue": None,
            }
        )

        assert footer == {
            "logan.kmer_size": "31",
            "logan.metadata_version": "1",
            "logan.query_fasta": ">q\nACGT\n",
        }


class TestQueryEndpoint:
    """GET /kmindex/jobs/{job_id}/query.fasta."""

    JOB = "2f780abfeae3f54e"

    @staticmethod
    def _client(galaxy):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.api.v1 import galaxy as galaxy_api
        from app.core.dependencies import check_rate_limit

        app = FastAPI()
        app.include_router(galaxy_api.router, prefix="/galaxy")
        app.dependency_overrides[check_rate_limit] = lambda: None
        app.dependency_overrides[galaxy_api.get_galaxy_service] = lambda: galaxy
        return TestClient(app)

    @staticmethod
    def _galaxy(**kwargs):
        galaxy = MagicMock()
        galaxy.for_job.return_value = galaxy
        galaxy.is_available.return_value = True
        galaxy.get_kmindex_query = AsyncMock(**kwargs)
        return galaxy

    def test_the_query_is_read_from_the_galaxy_that_holds_the_job(self):
        # A 16-character id is a Galaxy Test job; asking the primary Galaxy for
        # it would 404 a query that exists.
        primary = self._galaxy(side_effect=AssertionError("asked the primary"))
        legacy = self._galaxy(return_value={"query_fasta": ">q\nACGT\n"})
        primary.for_job.return_value = legacy

        response = self._client(primary).get(
            f"/galaxy/kmindex/jobs/{self.JOB}/query.fasta"
        )

        assert response.status_code == 200
        primary.for_job.assert_called_once_with(self.JOB)
        legacy.get_kmindex_query.assert_awaited_once_with(self.JOB)
        primary.get_kmindex_query.assert_not_awaited()

    def test_the_query_downloads_as_a_named_fasta(self):
        fasta = f">{UNNAMED_QUERY}\nACGTACGTAC\n"
        galaxy = self._galaxy(return_value={"query_fasta": fasta})

        response = self._client(galaxy).get(
            f"/galaxy/kmindex/jobs/{self.JOB}/query.fasta"
        )

        assert response.status_code == 200
        assert response.content == fasta.encode()
        assert response.headers["content-type"].startswith("text/x-fasta")
        assert response.headers["content-disposition"] == (
            f'attachment; filename="logan-{self.JOB}-query.fasta"'
        )
        galaxy.get_kmindex_query.assert_awaited_once_with(self.JOB)

    @pytest.mark.parametrize(
        "error",
        [
            GalaxyJobNotFound("No Galaxy job"),
            galaxy_service.KmindexQueryUnavailable("gone"),
        ],
    )
    def test_no_job_or_no_query_is_a_404(self, error):
        galaxy = self._galaxy(side_effect=error)

        response = self._client(galaxy).get(
            f"/galaxy/kmindex/jobs/{self.JOB}/query.fasta"
        )

        assert response.status_code == 404
        assert self.JOB in response.json()["detail"]

    def test_galaxy_failing_is_a_502(self):
        galaxy = self._galaxy(side_effect=RuntimeError("timed out"))

        response = self._client(galaxy).get(
            f"/galaxy/kmindex/jobs/{self.JOB}/query.fasta"
        )

        assert response.status_code == 502

    def test_an_id_that_is_not_a_galaxy_id_is_refused(self):
        galaxy = self._galaxy(side_effect=AssertionError("asked Galaxy"))

        response = self._client(galaxy).get('/galaxy/kmindex/jobs/x"y/query.fasta')

        assert response.status_code == 422
