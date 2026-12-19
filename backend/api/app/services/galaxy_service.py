"""Galaxy API integration service using BioBLEND."""

import asyncio
import base64
import hashlib
import json
import logging
import random
import re
import tempfile
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple

import duckdb
import requests
import urllib3
from bioblend import ConnectionError as BioblendConnectionError
from bioblend.galaxy import GalaxyInstance

from app.core.cache import CacheService, CacheTTL
from app.core.config import get_settings
from app.core.galaxy_credential import GalaxyCredential
from app.core.galaxy_target import (
    GalaxyTarget,
    galaxy_target_for_job,
    primary_galaxy_target,
)
from app.models.galaxy import (
    SETTLED_JOB_STATES,
    TERMINAL_JOB_STATES,
    UNNAMED_QUERY,
    GalaxyDataset,
    GalaxyJobOutput,
    GalaxyJobResponse,
    GalaxyJobResult,
    GalaxyJobState,
    GalaxyJobStatus,
    GalaxyJobSubmission,
    KmindexHit,
    KmindexOrder,
    KmindexQueueHistory,
    KmindexQueueHistoryRow,
    KmindexQueueStatus,
    KmindexResults,
    KmindexSearch,
    KmindexSort,
    KmindexSummary,
    SraRunMetadata,
)
from app.services import kmindex_filters, kmindex_submissions
from app.services.kmindex_filters import KmindexFilters
from app.services.kmindex_indexes import FALLBACK_INDEX_NAMES
from app.services.logan_stats import KMER_SIZE, correct_score
from app.services.sra_mirror import (
    CAPABILITY_ANNOTATION,
    CAPABILITY_BIOSAMPLE,
    CAPABILITY_COHORT,
    CAPABILITY_EXPORT,
    CAPABILITY_GEOGRAPHY,
    EXPORT_AVAILABLE,
    EXPORT_TOO_LARGE,
    EXPORT_UNAVAILABLE,
    SRAMirrorService,
    export_file_path,
    export_is_current,
)

logger = logging.getLogger(__name__)


class GalaxyAccountNotLinkedError(Exception):
    """The bearer token verified, but Galaxy has no account linked to it yet.

    Galaxy only maps sub -> user after one browser OIDC login (creates the
    UserAuthnzToken row). str(self) is the URL that completes the link.
    """


class GalaxyJobNotComplete(Exception):
    """The job exists but has not reached a terminal state yet."""


class GalaxyJobFailed(Exception):
    """The job reached a terminal state other than success."""


class GalaxyJobAggregating(Exception):
    """The job finished, and its shards are being merged by another request."""


class GalaxyJobNotFound(Exception):
    """
    Galaxy has no job under this id (or could not decode it as one).

    confirmed says whether Galaxy itself said so. A 404 from a proxy or a
    maintenance page raises this too, which is right for a route answering
    one caller and wrong for anything that acts on the job being gone.
    """

    def __init__(self, message: str, *, confirmed: bool = False):
        super().__init__(message)
        self.confirmed = confirmed


class KmindexQueryUnavailable(Exception):
    """The job exists, but it isn't a kmindex search or its query is gone."""


class KmindexFiltersUnavailable(Exception):
    """The job has no current export, so there is nothing to filter over.

    Never answered by filtering the capped listing instead: that is the
    wrong-answer trap the whole-match-set cohort exists to avoid.
    """


class KmindexExportTooLarge(KmindexFiltersUnavailable):
    """The search matched too many runs for an export to be prepared.

    Kept apart from the rest because it is the permanent one: re-aggregating
    writes no export for this search either.
    """


class KmindexExportEmpty(KmindexFiltersUnavailable):
    """The search finished and matched nothing, so there is no file to serve.

    A normal outcome, not a fault, and as permanent as too-large: a download
    should say so rather than read like a missing job.
    """


class GalaxyNotAnswering(Exception):
    """A read failed because Galaxy wasn't there to answer: down, unreachable or
    too slow, rather than answering with an error."""


class GalaxyReadOnlyError(Exception):
    """A write was asked of the legacy Galaxy, which only serves old reads."""


class GalaxySubmitNotStarted(Exception):
    """A submission failed before Galaxy queued anything.

    So no job can exist for it, and the caller is free to try again: Galaxy
    refused the tool request outright, or failed it before creating a job.
    Anything after a request Galaxy may have accepted is ambiguous -- it may
    have queued the job and lost the reply -- and is raised as a plain
    Exception instead.
    """


class ToolRequestUnconfirmed(Exception):
    """A tool request went out and its answer never came back."""


class ToolRequestPending(Exception):
    """Galaxy accepted a tool request but made no job for it in time.

    Ambiguous, like any failure after the request went out: the request is
    still queued and may become a job hours later. The id is the only way back
    to it, so it rides along rather than being folded into a message.
    """

    def __init__(self, tool_request_id: str, waited: float):
        super().__init__(
            f"Galaxy accepted tool request {tool_request_id} but created no job "
            f"within {waited:.0f}s"
        )
        self.tool_request_id = tool_request_id


class ToolRequestNotFound(Exception):
    """Galaxy has no such tool request.

    Galaxy's own 404, or the 400 it gives an id it cannot decode.
    """


def _normalized_fasta(sequence: str) -> str:
    """The query as Galaxy should see it: one line ending, no trailing blanks.

    The job cache matches on the input's hash, so a paste that differs only in
    CRLFs or a trailing newline would otherwise run the whole search again.
    """
    lines = sequence.replace("\r\n", "\n").replace("\r", "\n").strip().split("\n")
    return "\n".join(line.rstrip() for line in lines) + "\n"


def _is_missing_history_error(e: BaseException) -> bool:
    """Whether Galaxy refused a call because the history it named is gone.

    A cached history id can outlive its history (deleted or purged by hand, or a
    re-pointed account), and Galaxy says so with a 400/403/404 that names the
    history. Our own wrappers re-raise with the bioblend error as the cause, so
    the whole chain is checked.
    """
    seen = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, BioblendConnectionError) and getattr(
            e, "status_code", None
        ) in (400, 403, 404):
            detail = f"{getattr(e, 'body', '') or ''} {e}".lower()
            if "history" in detail:
                return True
        e = e.__cause__ or e.__context__
    return False


class KmindexUnknownIndex(GalaxySubmitNotStarted):
    """The submission names an index the pinned tool doesn't offer.

    Caught before anything is sent: Galaxy would only reject it once the tool
    request was queued, after the query had already landed in the history.
    """


# Galaxy answers 404 for an id that decodes to nothing, and 400 with its
# MalformedId error (err_code 400009) for one it cannot decode. Both mean the
# caller has the wrong id. Any other 400 is Galaxy refusing something else, and
# must not read as "no such job".
MALFORMED_ID_MARKERS = ("400009", "malformed id", "invalid id")


def _names_missing_job(status: Optional[int], body: object) -> bool:
    if status == 404:
        return True
    if status != 400:
        return False
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    lowered = str(body or "").lower()
    return any(marker in lowered for marker in MALFORMED_ID_MARKERS)


def galaxy_says_missing(status: Optional[int], body: object) -> bool:
    """
    Whether Galaxy itself says the id names nothing. A 404 without Galaxy's JSON
    err_code came from a proxy or a maintenance page, which is what an outage
    looks like, and says nothing about the id.
    """
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    body = str(body or "")
    return _names_missing_job(status, body) and (status != 404 or "err_code" in body)


def _outage_answer(e: BioblendConnectionError) -> bool:
    status = getattr(e, "status_code", None)
    if status is None or status >= 500:
        return True
    if status == 429:
        return False
    body = getattr(e, "body", None)
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    # A 4xx without Galaxy's JSON came from a proxy, a WAF or a holding page.
    return "err_code" not in str(body or "")


def is_galaxy_outage(e: BaseException) -> bool:
    """
    Whether a failure means Galaxy isn't there to answer, rather than Galaxy
    answering no: nothing connected, a timeout, a 5xx, or a page Galaxy didn't
    write. Galaxy's own JSON errors and 429 are answers, as is a request Galaxy
    failed itself. Follows the cause chain, since the submit path wraps.
    """
    seen = set()
    current: Optional[BaseException] = e
    unconfirmed = False
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        # InvalidJSONError: a 200 that isn't JSON, a maintenance page say.
        if isinstance(
            current,
            (
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
                requests.exceptions.InvalidJSONError,
            ),
        ):
            return True
        if isinstance(current, BioblendConnectionError):
            return _outage_answer(current)
        unconfirmed = unconfirmed or isinstance(current, ToolRequestUnconfirmed)
        current = current.__cause__ or current.__context__
    return unconfirmed


def outage_cause(e: BaseException) -> str:
    """A one-line name for an outage, for its warning."""
    # Not str(e): a proxy's maintenance page comes through as the error's
    # body, and an outage logs a warning per poll.
    cause = e
    seen = {id(e)}
    # The innermost cause is what failed; the wrappers only restate it.
    while cause.__cause__ is not None and id(cause.__cause__) not in seen:
        cause = cause.__cause__
        seen.add(id(cause))
    status = getattr(cause, "status_code", None)
    name = type(cause).__name__
    return f"{name} (HTTP {status})" if status else name


def _read_not_answered(e: BaseException) -> bool:
    # Unlike a submit, where a timeout may still have landed a job, a read that
    # times out has simply gone unanswered.
    return isinstance(e, asyncio.TimeoutError) or is_galaxy_outage(e)


def _never_connected(e: BaseException) -> bool:
    if isinstance(e, requests.exceptions.ConnectTimeout):
        return True
    # Refused and unresolvable come as a ConnectionError over urllib3's
    # NewConnectionError, which is a ConnectTimeoutError; a connection dropped
    # mid-request is a ConnectionError over something else.
    if isinstance(e, requests.exceptions.ConnectionError) and e.args:
        reason = getattr(e.args[0], "reason", None)
        return isinstance(reason, urllib3.exceptions.ConnectTimeoutError)
    return False


def galaxy_never_got_it(e: BaseException) -> bool:
    """
    Whether a failed submit certainly left nothing queued in Galaxy: it failed
    before the tool request went out, or that request never connected. Anything
    else -- a read timeout, a dropped connection, a 5xx -- may have landed.
    """
    seen = set()
    current: Optional[BaseException] = e
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, GalaxySubmitNotStarted) or _never_connected(current):
            return True
        current = current.__cause__ or current.__context__
    return False


def is_missing_job_error(e: BioblendConnectionError) -> bool:
    """Whether Galaxy is saying this job id names no job."""
    return _names_missing_job(getattr(e, "status_code", None), getattr(e, "body", None))


def job_not_found(job_id: str, e: BioblendConnectionError) -> GalaxyJobNotFound:
    """The GalaxyJobNotFound for a show_job that is_missing_job_error accepted."""
    return GalaxyJobNotFound(
        f"No Galaxy job {job_id}",
        confirmed=galaxy_says_missing(
            getattr(e, "status_code", None), getattr(e, "body", None)
        ),
    )


# bioblend logs a GET's final failure at ERROR before raising it, and Sentry
# turns that record into an issue whatever the caller does with the exception.
# The record carries only the formatted message, so the status is read back
# out of it -- see GalaxyClient._get.
BIOBLEND_GET_ERROR = re.compile(r"^GET: error (\d{3}): (.*), \d+ attempts left$", re.S)


class BioblendWrongIdFilter(logging.Filter):
    """Demote bioblend's log of a GET Galaxy refused for a wrong id to WARNING.

    The ConnectionError still reaches the caller, which decides what it means
    (the job routes answer 404) and logs it at ERROR if it is one. Any other
    failure, an outage included, keeps bioblend's ERROR.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.ERROR:
            match = BIOBLEND_GET_ERROR.match(record.getMessage())
            # A 404 without Galaxy's JSON error body came from a proxy or a
            # wrong GALAXY_URL. The route still answers it as a missing job,
            # so this record is the only place it shows up.
            if (
                match
                and _names_missing_job(int(match[1]), match[2])
                and (match[1] != "404" or "err_code" in match[2])
            ):
                record.levelno = logging.WARNING
                record.levelname = logging.getLevelName(logging.WARNING)
        return True


_bioblend_logger = logging.getLogger("bioblend")
if not any(isinstance(f, BioblendWrongIdFilter) for f in _bioblend_logger.filters):
    _bioblend_logger.addFilter(BioblendWrongIdFilter())


# A running job's status is cached only this long. Every open search polls, and
# Galaxy already 429s us, but a completion should still show up promptly.
LIVE_JOB_STATUS_TTL = 10


# Galaxy answers 401 for two very different things: a token it decoded but
# has no linked account for ("Cannot locate user by access token. The user
# should log into Galaxy at least once with this OIDC provider.") and a token
# it rejected outright ("Invalid access token."), which means a bad audience,
# scope, or signature. Only the first is something the user can fix by
# connecting their account -- see galaxy/lib/galaxy/authnz/managers.py.
# How much of a failed job's stderr any reader gets. The status routes are
# unauthenticated, and tool output can name server paths and hosts; the end of
# stderr is the part that says why the job failed.
STDERR_TAIL = 2000

UNLINKED_ACCOUNT_MARKERS = ("locate user", "log into galaxy")


def is_unlinked_account_error(e: BioblendConnectionError) -> bool:
    """Whether this 401 is Galaxy saying the account is merely unlinked."""
    if getattr(e, "status_code", None) != 401:
        return False
    body = getattr(e, "body", None) or ""
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    lowered = str(body).lower()
    return any(marker in lowered for marker in UNLINKED_ACCOUNT_MARKERS)


# kmindex splits an index into shards and emits one JSON dataset per shard, so a
# single query fans out into dozens of dataset downloads. Galaxy answers 429 if
# those go out unthrottled.
# Tuned against GENOMIC_BCT (55 shards), which blew through a 4-way/5-attempt
# budget and lost 12 shards to nginx 429s. The limiter is per-IP rate rather
# than per-connection, so fewer workers backing off longer beats more workers
# retrying sooner.
KMINDEX_MAX_CONCURRENT_DOWNLOADS = 2
KMINDEX_DOWNLOAD_ATTEMPTS = 7
KMINDEX_BACKOFF_SECONDS = 3.0
# Without jitter the workers fall into lockstep -- they get limited together,
# sleep the same doubling schedule, and hit the limit again in unison.
KMINDEX_BACKOFF_JITTER = 0.5
# Cooldown before the straggler sweep, to let the limiter's window roll over.
KMINDEX_RETRY_SWEEP_DELAY = 20.0

# Ceiling on the merged hit list. A permissive threshold against a large index
# can return far more than anyone will page through, and the whole list is
# cached as one Redis value.
KMINDEX_MAX_HITS = 50000

# A collection archive is a single request covering all the shards, so it gets
# fewer, longer tries than one shard does before falling back to per-shard
# downloads.
KMINDEX_COLLECTION_ATTEMPTS = 3

# kmindex_query 0.7.1 with merge on writes every shard into this one dataset
# instead of a collection: {shard_name: {query_name: {accession: score}}}, the
# same documents the collection held, keyed side by side. Jobs run by 0.7.0
# still have collections, and their results links still have to load, so the
# collection path stays until those jobs no longer matter.
KMINDEX_MERGED_OUTPUT = "output_merged_json"
# Versions submit has moved off. Their jobs still wait on Vista or sit in the
# last day's history after a bump, and Galaxy matches tool_id exactly, so the
# queue and history listings name them next to the pinned id.
KMINDEX_EARLIER_TOOL_IDS = (
    "toolshed.g2.bx.psu.edu/repos/iuc/kmindex/kmindex_query/0.7.0+galaxy0",
)
# The merged file is the whole result, so there is nothing to fall back to:
# the same budget as an archive, then the read fails uncached.
KMINDEX_MERGED_ATTEMPTS = 3

# Statuses worth backing off and asking again for, rather than dropping the shard.
RETRYABLE_SHARD_STATUSES = frozenset({429, 502, 503, 504})


class ShardFetchError(Exception):
    """A shard GET that came back with something other than 200."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"error {status}: {detail}")
        self.status = status


class EmptyMergedResults(Exception):
    """A merged results dataset that Galaxy served whole, at zero bytes."""


# Bucket for hits whose shard key matches no known index name. Guessing an
# attribution would corrupt the very number the caller is trusting to tell them
# how much the cap dropped, so name the uncertainty instead.
KMINDEX_UNATTRIBUTED = "(unattributed)"

# Version the aggregate cache key. Entries written before the truncation
# breakdown existed carry `truncated` but no pre-cap count, so reading one back
# would render "50,000 accessions matched, 0 of them missing" -- a contradiction
# asserted more confidently than the bare count it replaced. They live a day and
# clear_caches() does not reach this namespace (CACHE_KEY_PATTERNS in
# app/core/cache.py), so the key itself is what has to change.
#
# v3 adds geography. A v2 entry has no `geography` key, and .get() on it would
# read as "this cohort has no recorded geography" rather than as "this entry
# predates the map" -- an empty world map asserting something about the data
# instead of about the cache. Every existing job pays one re-aggregation the
# first time it is viewed after this deploys, and the assistant's cache-only
# reads miss until that lands; that is a known one-time cliff, not a surprise.
#
# v4 subtracts the false-positive baseline from the 227 saturated samples. A v3
# entry ranks on the raw ratio and carries hits that no longer clear the job's
# threshold once corrected, so serving one back would put the same 227 samples
# near the top of a result set the correction exists to demote.
#
# The version is only half the key. The mirror's capability fingerprint is the
# other half -- see _agg_cache_key, which is what every read and write of this
# namespace goes through.
KMINDEX_AGG_CACHE_PREFIX = "galaxy:kmindex_agg:v4"

# Marker set for the duration of one aggregation, so a second request for the
# same job can answer "still merging" instead of queueing on the lock until the
# proxy gives up on it. A search over every index fans out to thousands of
# shards and takes longer to merge than anything in front of us will wait, and
# a request blocked on the lock holds a connection open the whole time while
# telling the reader nothing. Keyed on the job alone -- it is about the
# aggregation run, not about which mirror will serve the result -- and
# TTL-bounded, so a crashed aggregation cannot park the marker forever. A
# restart shortens that hour to nothing, since clear_caches() sweeps this
# namespace: a process that has just started is not merging anything.
KMINDEX_AGGREGATING_PREFIX = "galaxy:kmindex_aggregating:v1"

# A metadata sort is one DuckDB join over up to 50,000 accessions -- about a
# second -- and every page of a sorted listing needs the same permutation, so
# it is cached beside the aggregate. Keyed on the mirror fingerprint for the
# same reason the aggregate is: a rebuilt mirror can reorder a column.
KMINDEX_ORDER_CACHE_PREFIX = "galaxy:kmindex_order:v1"

# The index list is read off the pinned tool's form, which changes only when a
# new index is published -- rare enough that a day-old answer is right, and
# reading it per page view is what gets us rate-limited: tools.build renders the
# whole form, including the 109-option select, and every visitor's search page
# asks for it. The second entry is the same list kept far longer, as something
# to serve while the first one is being refilled or when Galaxy will not answer
# at all; it is never read while the first one is live, so a stale copy cannot
# mask a fresh answer.
#
# No request ever waits on Galaxy for this. It is the one call the search page
# makes on arrival and the form shows a spinner until it lands, so a request
# that waited out a slow or 429ing Galaxy -- with everyone else queued behind it
# -- was a search page that hung for half a minute. A miss is answered from the
# long-lived copy, or the names shipped with the build, and the refill happens
# behind it in a background task. The list almost never changes, so the copy is
# nearly always exactly right.
#
# Deliberately outside CACHE_KEY_PATTERNS: a restart is exactly when having
# yesterday's answer is worth most, and the boot-time warm refreshes it anyway.
KMINDEX_INDEX_CACHE_PREFIX = "galaxy:kmindex_indexes:v1"
KMINDEX_INDEX_LAST_GOOD_PREFIX = "galaxy:kmindex_indexes_last_good:v1"

# A read that just failed is a read that is about to fail again: the burst which
# trips the rate limit arrives while it is tripped. So a failure is remembered
# briefly, and the misses behind it are answered without starting another
# refresh.
KMINDEX_INDEX_COOLDOWN_PREFIX = "galaxy:kmindex_indexes_cooldown:v1"
KMINDEX_INDEX_COOLDOWN_SECONDS = 60

# bioblend sets no request timeout, and a refresh that never ends is one that
# holds the single-flight slot forever, so no later miss could start another.
# The list is small and the form is rendered server-side in about half a
# second, so half a minute is already far past "slow".
KMINDEX_INDEX_READ_TIMEOUT = 30.0

# The queue snapshot. One Galaxy job listing plus a metrics read per newly
# finished job, shared by every caller for a minute: logan-search.org and the
# results page both ask while a job waits, and the answer moves on the scale of
# Vista's queue, not seconds.
KMINDEX_QUEUE_PREFIX = "galaxy:kmindex_queue:v1"
KMINDEX_QUEUE_TTL = 60
# A finished job's wait and run time never change, so they're read from
# Galaxy once.
KMINDEX_QUEUE_TIMING_PREFIX = "galaxy:kmindex_timing:v1"
KMINDEX_QUEUE_METRIC_CONCURRENCY = 4
KMINDEX_QUEUE_WINDOW_MINUTES = 120
KMINDEX_QUEUE_LISTING_LIMIT = 500
# Bounds the metrics reads one rebuild can make; anything past it is left for
# the next rebuild rather than holding this one up.
KMINDEX_QUEUE_METRIC_READS = 40
KMINDEX_QUEUE_READ_TIMEOUT = 30.0
# When Galaxy doesn't answer: hold off re-reading for a bit, and serve the last
# snapshot that worked for up to an hour, its as_of showing its age.
KMINDEX_QUEUE_COOLDOWN_PREFIX = "galaxy:kmindex_queue_cooldown:v1"
KMINDEX_QUEUE_COOLDOWN_SECONDS = 30

# The service account's own Galaxy user id, by Galaxy URL. Galaxy narrows a job
# listing to the caller's own jobs only for a non-admin; an admin key would list
# every user's kmindex jobs, so the queue readers name the account explicitly.
# A key can't change under a running process, so one read each is enough.
_SERVICE_USER_IDS: Dict[str, str] = {}

KMINDEX_QUEUE_LAST_GOOD_PREFIX = "galaxy:kmindex_queue_last_good:v1"
KMINDEX_QUEUE_LAST_GOOD_TTL = CacheTTL.ONE_HOUR
# The 24-hour view behind the unlisted stats page. Its first build reads every
# finished job's metrics, so it gets a bigger budget and a longer timeout, and
# its answer is kept for a few minutes -- it's for looking back, not polling.
KMINDEX_HISTORY_PREFIX = "galaxy:kmindex_queue_history:v1"
KMINDEX_HISTORY_TTL = 5 * 60
KMINDEX_HISTORY_MAX_HOURS = 72
# The listing is read a page at a time. The ceiling (PAGE_SIZE x MAX_PAGES
# searches) only stops a listing that never ends from holding the read until it
# times out.
KMINDEX_HISTORY_PAGE_SIZE = 1000
KMINDEX_HISTORY_MAX_PAGES = 10
KMINDEX_HISTORY_METRIC_READS = 400
KMINDEX_HISTORY_READ_TIMEOUT = 90.0
_KMINDEX_WAITING_STATES = frozenset({"new", "queued", "waiting", "resubmitted"})
_KMINDEX_FINISHED_STATES = frozenset({"ok", "error"})
# A search waiting longer than this is stuck, not queued behind others: one
# such job would otherwise set the "oldest waiting" age the busy note shows.
# It still counts as waiting; only its age is left out.
KMINDEX_STUCK_AFTER = timedelta(hours=24)

# bioblend sets no socket timeout by default. We set a global request timeout
# here because requests' timeout is connect + inter-byte read, not total transfer
# time. This means a download that is actually progressing will never trip it,
# only a silent socket will. Therefore, a single timeout value is safe for every
# call site, both short RPCs and long dataset downloads. Connecting gets its own
# shorter limit: a Galaxy whose VM is off never answers the SYN, and every call
# would otherwise wait the full read timeout to find that out.
GALAXY_CONNECT_TIMEOUT = 5.0
GALAXY_REQUEST_TIMEOUT = (GALAXY_CONNECT_TIMEOUT, 30.0)

# /api/jobs queues a tool request and creates the job in a background task, so a
# submit polls for the job id. It showed up in about 2 s on
# test.galaxyproject.org, but a class submitting at once backs up the Celery
# queue that creates it. Two minutes stays well inside the proxy's 300 s, and
# past it the request may still turn into a job, so giving up is ambiguous.
KMINDEX_TOOL_REQUEST_TIMEOUT = 120.0
KMINDEX_TOOL_REQUEST_POLL = 1.0

# A job-cache copy can itself be copied; following a few links is plenty, and
# the cap keeps a cycle from spinning.
KMINDEX_COPY_HOPS = 5
# Copy -> original. Immutable once known, so it's kept long, and every results
# page and export for a copy reads it instead of two job statuses -- which
# also keeps a copy's export findable while Galaxy is down. v2 because v1 could
# hold a link that stopped short at another copy when a read failed mid-walk.
KMINDEX_COPY_OF_PREFIX = "galaxy:kmindex_copy_of:v2"

# Galaxy's job cache also requires the input datasets' names to match, so every
# query goes in under this one rather than whatever filename the caller sent.
KMINDEX_QUERY_DATASET_NAME = "query.fasta"
# The kmindex_query input the FASTA goes in as.
KMINDEX_QUERY_INPUT = "fastx"

# What a search asked: its FASTA as Galaxy holds it and the parameters it ran
# at. We don't keep query sequences ourselves, so this is read back from the
# job, and a job's inputs and parameters never change once it exists -- a
# month is only there so Redis eventually lets go.
KMINDEX_QUERY_PREFIX = "galaxy:kmindex_query:v1"
# The most of a query dataset we read back. Our form caps a pasted query at
# 5,000 bases, and the longest gene so far is 34,386, but any kmindex job the
# caller's credential can read is served, and the record is cached for a month
# and written into the export's footer.
KMINDEX_QUERY_MAX_BYTES = 64 * 1024

# The footer keys a search's provenance is written under in its export parquet.
# Namespaced so they can't collide with whatever a reader's own tools add, and
# versioned so a reader can tell a later layout from this one.
EXPORT_METADATA_VERSION = "1"
EXPORT_METADATA_PREFIX = "logan."

# Cold merges are capped per lane. There are two lanes so that partner traffic,
# which searches every index and so merges thousands of shards a job, never parks
# a BRC user's results behind it. The partner lane used to be one at a time too,
# back when Galaxy rate-limited our downloads; from TACC it no longer does, and
# an all-index merge is mostly waiting on its one collection download (11-16 s
# on brc-dev, with the backend's memory flat), so a classroom's distinct queries
# can overlap. Each running merge still holds its whole hit list -- ~500 MB at
# peak for a million-hit conserved query -- and the host has ~3 GB to spare, so
# two partner merges plus a native one is as far as this goes.
AggregationLane = Literal["native", "partner"]
KMINDEX_PARTNER_MERGES = 2
_AGGREGATION_LANES: dict[str, asyncio.Semaphore] = {
    "native": asyncio.Semaphore(1),
    "partner": asyncio.Semaphore(KMINDEX_PARTNER_MERGES),
}

# How long a merged aggregate and its sort orders sit in Redis, for every job.
# An all-index aggregate is several MB, and a day of them at the partner submit
# budget alone would be ~2 GB, well past what the VM can give Redis. Two hours
# covers someone paging through a result; after that the next read re-merges
# from the job's outputs, which Galaxy keeps, in one download.
KMINDEX_AGG_TTL = 2 * CacheTTL.ONE_HOUR

# Finding or creating the history jobs land in is a read-then-write against
# Galaxy, and the id cache below is empty until the first one finishes, so
# without it two first submissions could each find nothing and each create
# one. The lock is per Galaxy account -- the user's sub, or None for the service
# account -- because that's the scope of the race, and bioblend sets no request
# timeout, so one shared lock would let a single hung get_histories hold up every
# account's submissions.
_HISTORY_LOCKS = defaultdict(asyncio.Lock)

# The resolved history id, so a submit doesn't ask Galaxy for it at all. Every
# kmindex submit needs one and the router builds a service per request, so a
# per-instance memo never hit: each submit listed every history on the service
# account, a list that only grows, and on 2026-10-08 that read timed out while
# Galaxy was slow and took submits down with it. Process-wide first, Redis
# behind it so a restart or another worker doesn't go back to Galaxy either.
# Keyed by Galaxy URL, account and history name (see _history_cache_key).
_HISTORY_IDS: Dict[str, str] = {}
HISTORY_ID_CACHE_PREFIX = "galaxy:history_id:v1"

# A user's history is one long-lived history in their own account; a gone one
# is caught on use (_is_missing_history_error), so the TTL only bounds staleness.
HISTORY_ID_TTL = CacheTTL.THIRTY_DAYS
# A service history is only written to on its own UTC day, so a day's grace past
# that is plenty.
SERVICE_HISTORY_ID_TTL = 2 * CacheTTL.ONE_DAY


# The service account's history changes name every UTC day, and each name gets
# its own lock and id-cache entry above. This records the day of each one --
# keyed by its lock account or its id-cache key -- so a passed day's entries can
# be dropped instead of accumulating for as long as the process runs. A user's
# entries are one per user and stay.
_SERVICE_HISTORY_DAYS: Dict[object, str] = {}


def usable_export_file(path: Path) -> bool:
    """Whether path is an export file written by the current scorer.

    A file that can't be read as parquet counts as no file: the caller merges
    again, which rewrites it.
    """
    try:
        return path.is_file() and export_is_current(path)
    except (duckdb.Error, OSError):
        return False


def _today() -> str:
    """Today's UTC date, which names the day's service history."""
    return datetime.now(timezone.utc).date().isoformat()


def _forget_past_service_histories(today: str) -> None:
    """Drop past days' service-history locks and cached ids from this process.

    Redis keeps its own copies under a TTL, so this only stops the in-process
    maps growing. A held lock is kept and tried again on a later call. That is
    not a promise nobody is waiting on it: locked() reads False between a
    release and the woken waiter running, so a lock can go with a waiter still
    queued on it. That waiter re-reads the id, which Redis still has, so the
    cost is a repeated lookup rather than a second history.

    @param today: the UTC date whose entries are still in use.
    """
    for entry, day in list(_SERVICE_HISTORY_DAYS.items()):
        if day == today:
            continue
        if isinstance(entry, tuple):
            lock = _HISTORY_LOCKS.get(entry)
            if lock is not None and lock.locked():
                continue
            _HISTORY_LOCKS.pop(entry, None)
        else:
            _HISTORY_IDS.pop(entry, None)
        del _SERVICE_HISTORY_DAYS[entry]


# One Galaxy read per cold cache, process-wide, rather than one per miss. The
# router builds a service per request, so the in-flight refresh has to live out
# here, and a deploy or a TTL expiry lands every open search page on the miss
# path at once -- a burst of reads is exactly what Galaxy answers with 429.
# Keyed by cache key, so two Galaxy instances (tests, a re-pointed dev) do not
# share a slot. Holding the task here is also what keeps it from being garbage
# collected mid-read, since the request that started it does not wait for it.
_INDEX_REFRESHES: Dict[str, asyncio.Task] = {}


# Concurrent misses wait for one rebuild rather than each listing Galaxy's jobs.
_QUEUE_READ_LOCK = asyncio.Lock()
_HISTORY_READ_LOCK = asyncio.Lock()


def _galaxy_time(value: str) -> datetime:
    """Galaxy's timestamps are naive UTC."""
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def _percentile(values: List[float], fraction: float) -> float:
    """Nearest-rank percentile of a non-empty list."""
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * fraction // 1))
    return ordered[int(rank) - 1]


def _forget_index_refresh(key: str, task: asyncio.Task) -> None:
    """Free the slot once a refresh ends, and surface anything it did not log."""
    if _INDEX_REFRESHES.get(key) is task:
        del _INDEX_REFRESHES[key]
    if not task.cancelled() and task.exception() is not None:
        logger.error("kmindex index refresh failed: %s", task.exception())


async def cancel_kmindex_index_refreshes() -> None:
    """Stop any refresh still reading, before the cache it writes to closes."""
    tasks = list(_INDEX_REFRESHES.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


# Transport failures worth another try. A dropped connection is the likeliest
# way a long archive stream dies -- partway through iter_content it surfaces as
# ChunkedEncodingError, and an archive cut short without one fails to open as a
# zip -- and giving up on it falls back to the per-shard flood the archive is
# there to avoid.
_RETRYABLE_TRANSPORT_ERRORS = (
    requests.exceptions.Timeout,
    requests.exceptions.ConnectionError,
    requests.exceptions.ChunkedEncodingError,
    zipfile.BadZipFile,
)


def _is_retryable_fetch_error(e: Exception) -> bool:
    """A transport failure or status worth backing off for, on either path."""
    return isinstance(e, _RETRYABLE_TRANSPORT_ERRORS) or (
        isinstance(e, ShardFetchError) and e.status in RETRYABLE_SHARD_STATUSES
    )


def _output_collection_id(job_data: dict) -> Optional[str]:
    """The job's one output collection, or None if it has none or several."""
    collections = [
        c.get("id")
        for c in (job_data.get("output_collections") or {}).values()
        if isinstance(c, dict) and c.get("src") == "hdca"
    ]
    return collections[0] if len(collections) == 1 else None


def _merged_output_id(outputs: List[GalaxyJobOutput]) -> Optional[str]:
    """The merged results dataset, for a job run with kmindex's merge on."""
    for output in outputs:
        if output.name == KMINDEX_MERGED_OUTPUT:
            return output.dataset.id
    return None


def _kmindex_takes_merge(tool_id: str) -> bool:
    """
    Whether this kmindex_query version declares the merge input (0.7.1 on).

    Galaxy's tool request API rejects an input the tool doesn't declare, so
    sending merge to 0.7.0 would fail every submit. An id with no version
    to read is assumed current.
    """
    version = tool_id.rsplit("/", 1)[-1].split("+", 1)[0]
    try:
        parts = tuple(int(p) for p in version.split("."))
    except ValueError:
        return True
    return parts >= (0, 7, 1)


def _split_merged(document: object) -> List[Optional[dict]]:
    """
    One single-shard document per top-level key of a merged results file.

    Splitting it back into what the collection would have held lets the merge
    and its shard accounting run unchanged: kmindex writes a key for every shard
    it searched, hits or not, so shards_searched still means what it did.
    """
    if not isinstance(document, dict):
        raise ValueError(f"merged results are a {type(document).__name__}, not a dict")
    for name, queries in document.items():
        # Checked here, where the message can say what was wrong, rather than
        # left to fail as an AttributeError deep in the merge.
        if not isinstance(queries, dict):
            raise ValueError(
                f"merged results for {name} are a {type(queries).__name__}, not a dict"
            )
    return [{name: queries} for name, queries in document.items()]


def _tie_break(accession: str) -> str:
    """
    Stable, archive-neutral ordering key for equal-scoring hits.

    Deterministic across processes and runs, which is what lets the merged list
    be paged coherently and re-aggregated to the same answer.
    """
    return hashlib.md5(accession.encode()).hexdigest()


def _find_kmindex_options(inputs: List[dict]) -> List[str]:
    """Pull the index names out of kmindex_query's nested conditional inputs."""
    for param in inputs:
        if param.get("name") == "kmindex" and param.get("options"):
            return [option[1] for option in param["options"]]
        for case in param.get("cases") or []:
            found = _find_kmindex_options(case.get("inputs", []))
            if found:
                return found
    return []


def _decode_tool_param(value: object) -> object:
    """Decode a parameter Galaxy echoed as JSON, leaving plain text alone."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _merge_shard_hits(
    shards: List[Optional[dict]], threshold: Optional[float]
) -> Tuple[List[dict], Optional[str], int, int, int]:
    """
    Flatten downloaded shards into one ranked hit list.

    Pure CPU -- a conserved query is over a million hits -- so the caller
    runs it off the event loop, where it would otherwise stall every status
    poll for as long as it takes.

    @param shards: one parsed shard per output, None where it failed.
    @param threshold: the job's threshold, re-applied to corrected scores.
    @returns: hits, query name, shards with hits, shards failed, and how
        many hits the false-positive correction dropped.
    """
    hits: List[dict] = []
    query_name = None
    shards_with_hits = 0
    shards_failed = 0
    corrected_out = 0
    for shard in shards:
        if not shard:
            shards_failed += 1
            continue
        # Shape is {shard_name: {query_name: {accession: score}}}.
        shard_had_hits = False
        for shard_name, queries in shard.items():
            for name, accessions in (queries or {}).items():
                if name != UNNAMED_QUERY:
                    query_name = query_name or name
                for accession, raw_score in (accessions or {}).items():
                    # Logan's own site subtracts a false-positive baseline
                    # for 227 saturated samples and re-applies the
                    # threshold to what is left. kmindex applied it to the
                    # raw ratio, so a hit that only cleared it because its
                    # Bloom filter matches everything is dropped here.
                    score, baseline = correct_score(accession, raw_score)
                    hit = {
                        "accession": accession,
                        "score": score,
                        "shard": shard_name,
                    }
                    if baseline is not None:
                        if threshold is not None and score < threshold:
                            corrected_out += 1
                            continue
                        hit["fp_correction"] = baseline
                    # Count the shard, not the (shard, query) pair -- the
                    # latter can exceed shards_searched. Counted on the
                    # kept hit, so a shard whose only matches were dropped
                    # saturated samples reports no hits rather than one.
                    shard_had_hits = True
                    hits.append(hit)
        if shard_had_hits:
            shards_with_hits += 1

    # Sort on more than score: ties are common, and shards land in completion
    # order, so score alone leaves equal-scoring hits free to reshuffle
    # between aggregations and make paged offsets incoherent.
    #
    # The second key has to be a hash rather than the accession itself. Ties
    # are not a rare edge here -- a conserved query returns them by the
    # hundred thousand (a 16S fragment at threshold 0.5 gave 305,061 hits
    # scoring exactly 1.0 against a 50,000 cap), so the cap boundary sits
    # inside one tie band and the tie-break alone decides the whole result
    # set. Accession order is archive-prefix order, and the prefix predicts
    # the submitting country: DRR is DDBJ, ERR is ENA, SRR is NCBI. Sorting
    # by accession returned zero SRR rows out of a true 65.1%, so the
    # country column reported a distribution manufactured by the sort.
    # md5 reproduces the real composition to within 0.2 points.
    hits.sort(key=lambda h: (-h["score"], _tie_break(h["accession"])))
    return hits, query_name, shards_with_hits, shards_failed, corrected_out


def _default_order(sort: str) -> str:
    """Score reads best high to low; text and dates read best A to Z, old to new."""
    return "desc" if sort == "score" else "asc"


def _submitted_index_names(job_params: Optional[dict]) -> Optional[List[str]]:
    """
    The kmindex indexes a job was submitted against, read from its parameters.

    This is the authoritative per-job list -- the tool's current option set says
    what the instance offers today, not what this job searched. Galaxy is loose
    about the shape it echoes back, so accept every form it takes.

    Returns None when the parameters carry no readable selection, and a list --
    possibly empty -- when one was actually parsed. The two must not collapse:
    every hit whose shard matches no name is bucketed as "(unattributed)", so a
    silent [] turns a perfectly good hit list into a 100%-unattributed
    breakdown that the caller would then cache for a day. This is reachable,
    not theoretical -- the tool's db_opts conditional has a second case, and a
    job submitted with db_opts_selector "histdb" (a user-supplied index file)
    carries no kmindex key at all.
    """
    if not isinstance(job_params, dict):
        return None

    # The job is submitted with the flat "db_opts|kmindex" key, but kmindex_query
    # nests that select inside a conditional and Galaxy echoes the conditional
    # back as one JSON-encoded "db_opts" object -- which is what both real probe
    # jobs returned. Try the flat key first, then the nest.
    raw = job_params.get("db_opts|kmindex")
    if raw is None:
        section = _decode_tool_param(job_params.get("db_opts"))
        raw = section.get("kmindex") if isinstance(section, dict) else None
    if raw is None:
        return None

    # A multiple="true" select echoes a list, but one that took a single value
    # can come back as a bare name.
    selection = _decode_tool_param(raw)
    if isinstance(selection, str):
        selection = [selection]
    if not isinstance(selection, list):
        return None
    return [str(name).strip() for name in selection if str(name).strip()]


def _submitted_threshold(job_params: Optional[dict]) -> Optional[float]:
    """
    The threshold a job was run at, read from its echoed parameters.

    kmindex applied it to the raw ratio; Logan's spec applies it to the
    corrected one, so the aggregation re-applies it after subtracting the
    false-positive baseline. Read off the job for the same reason the index
    list is: it answers for this job, not for whatever the form defaults to
    today. None when unreadable or outside 0..1, and the caller keeps the hit
    rather than guess.
    """
    if not isinstance(job_params, dict):
        return None
    raw = _decode_tool_param(job_params.get("threshold"))
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return value if 0.0 <= value <= 1.0 else None


def _submitted_zvalue(job_params: Optional[dict]) -> Optional[int]:
    """The z-value a job was run at, or None when its parameters don't say."""
    if not isinstance(job_params, dict):
        return None
    raw = _decode_tool_param(job_params.get("zvalue"))
    if isinstance(raw, bool):
        return None
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _search_date(create_time: object) -> Optional[str]:
    """When Galaxy created the job, as ISO 8601 UTC; None if it didn't say."""
    if not isinstance(create_time, str) or not create_time:
        return None
    try:
        return _galaxy_time(create_time).isoformat()
    except ValueError:
        return None


def export_metadata(query: dict) -> Dict[str, str]:
    """
    A search's provenance as parquet footer key-values.

    Everything needed to run the search again, and nothing that names this
    particular run: the job id is already in the download's filename, means
    nothing off the Galaxy that ran it, and opens the search's results page
    and assistant -- not something a file that gets passed around should carry.

    @param query: a record from GalaxyService.get_kmindex_query.
    @returns: logan.* keys to string values; a value Galaxy didn't give us is
        left out rather than written as "None".
    """
    indexes = query.get("indexes")
    values = {
        "galaxy_url": query.get("galaxy_url"),
        "indexes": json.dumps(indexes) if indexes is not None else None,
        "kmer_size": query.get("kmer_size"),
        "metadata_version": EXPORT_METADATA_VERSION,
        "query_fasta": query.get("query_fasta"),
        "search_date": query.get("search_date"),
        "threshold": query.get("threshold"),
        "tool_id": query.get("tool_id"),
        "tool_version": query.get("tool_version"),
        "zvalue": query.get("zvalue"),
    }
    return {
        f"{EXPORT_METADATA_PREFIX}{key}": str(value)
        for key, value in values.items()
        if value is not None
    }


def _index_for_shard(shard_name: str, index_names: List[str]) -> Optional[str]:
    """
    Recover which index a shard key belongs to, longest known name wins.

    kmindex appends a shard number and sometimes a further partition id, and
    not always consistently -- "GENOMIC_BCT_2", "GENOMIC_BCT_10_null" and
    "GENOMIC_BCT_21_0" all came out of one job. Index names contain underscores
    themselves, so splitting on "_" cannot recover the name; only matching
    against the known list can. Longest match wins so a name that prefixes
    another index's name can't claim its shards.
    """
    best: Optional[str] = None
    for name in index_names:
        if shard_name == name or shard_name.startswith(f"{name}_"):
            if best is None or len(name) > len(best):
                best = name
    return best


def _summarize_indexes(
    before: List[dict], after: List[dict], index_names: List[str]
) -> List[dict]:
    """
    Break the hit counts down by index, either side of the cap.

    The cap is one global score sort over the merged list, so an index's share
    of what survives is not its share of what matched, and the shortfall is not
    a simple function of size either. In a real eight-index job the 39 hits from
    METAGENOMIC_UNKNOWN were cut to none at all, while the 1,100,404-hit
    GENOMIC_BCT beside it kept 2.9%. Every submitted index gets a row even when
    it matched nothing, because "the index I added found nothing" and "the index
    I added is missing from the report" read identically otherwise.
    """
    # Resolve per distinct shard, not per hit: a large index is tens of shards
    # but over a million hits.
    attribution = {
        shard: _index_for_shard(shard, index_names) or KMINDEX_UNATTRIBUTED
        for shard in {hit["shard"] for hit in before}
    }
    before_counts = Counter(attribution[hit["shard"]] for hit in before)
    after_counts = Counter(attribution[hit["shard"]] for hit in after)

    totals = {name: 0 for name in index_names}
    totals.update(before_counts)

    return [
        {
            "hits_after_cap": after_counts.get(index, 0),
            "hits_before_cap": count,
            "index": index,
        }
        for index, count in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


class GalaxyService:
    """Service for interacting with Galaxy API using BioBLEND."""

    def __init__(
        self,
        cache: CacheService,
        sra_mirror: Optional[SRAMirrorService] = None,
        credential: Optional[GalaxyCredential] = None,
        history_name: Optional[str] = None,
        target: Optional[GalaxyTarget] = None,
    ):
        """
        @param history_name: where service-account jobs land, in place of the
            shared "BRC ANALYTICS JOBS"; either way the UTC date is appended.
            Ignored for a user credential, whose jobs always go to their own
            account's history.
        @param target: the Galaxy to talk to, the primary one by default. Every
            URL this instance uses or keys a cache entry on comes from here.
        """
        self.cache = cache
        self.history_name = history_name
        self.sra_mirror = sra_mirror
        self.settings = get_settings()
        self.target = target or primary_galaxy_target()

        if self.target.legacy:
            # A signed-in user's bearer is only valid on the primary Galaxy.
            credential = (
                GalaxyCredential(kind="service", secret=self.target.api_key)
                if self.target.api_key
                else None
            )
        elif credential is None and self.target.api_key:
            # Back-compat construction path (tests, scripts): same behavior as
            # before credentials existed -- the service key from settings.
            credential = GalaxyCredential(kind="service", secret=self.target.api_key)
        self.credential = credential

        if credential is None:
            logger.warning(
                "No Galaxy credential resolved - Galaxy features will be disabled"
            )
            self._galaxy_available = False
            self.gi = None
        else:
            self._galaxy_available = True
            base_url = self.target.base_url
            if credential.kind == "user":
                # bioblend sends token as "Authorization: Bearer <token>"
                self.gi = GalaxyInstance(url=base_url, token=credential.secret)
            else:
                self.gi = GalaxyInstance(url=base_url, key=credential.secret)
            self.gi.timeout = GALAXY_REQUEST_TIMEOUT
            # Debug, not info: the router builds one of these per request,
            # status polls included.
            logger.debug(
                "Galaxy service initialized (%s) for URL: %s",
                credential.kind,
                self.target.api_url,
            )

        # The cache key the last resolved history id lives under, so a submit
        # that finds the history gone can drop exactly that entry.
        self._history_key: Optional[str] = None

    def is_available(self) -> bool:
        """Check if Galaxy service is available."""
        return self._galaxy_available and self.gi is not None

    async def is_reachable(self) -> bool:
        """Whether Galaxy answers at all: one cheap read.

        Only a transport failure or a page that isn't Galaxy's JSON means no;
        anything else is a bug and raises, rather than looking like an outage.
        """
        if not self.is_available():
            return False
        try:
            response = await asyncio.to_thread(
                self.gi.make_get_request, f"{self.gi.url}/version"
            )
            # A maintenance page can answer 200; only Galaxy's own JSON counts.
            version = response.json()
        except (requests.exceptions.RequestException, ValueError):
            return False
        return isinstance(version, dict) and "version_major" in version

    def galaxy_login_url(self) -> str:
        """The Galaxy OIDC login URL that links the user's account (302 flow)."""
        base = self.target.base_url
        return f"{base}/authnz/{self.settings.GALAXY_OIDC_PROVIDER}/login?redirect=true"

    def for_job(self, job_id: str) -> "GalaxyService":
        """The service to read an existing job with: this one, or a legacy sibling.

        The one place that decides which Galaxy holds a job. A sibling shares
        the cache and mirror, so only the Galaxy it talks to differs. It has
        no history name, since it never submits. It is built per call, which
        is cheap: bioblend opens no connection until a request is made.

        @param job_id: the job about to be read.
        @returns: this service unless the job lives on the legacy Galaxy.
        """
        target = galaxy_target_for_job(job_id)
        if not target.legacy or self.target.legacy:
            return self
        # No credential: a legacy service only ever uses its own service key.
        return GalaxyService(
            self.cache,
            sra_mirror=self.sra_mirror,
            target=target,
        )

    def _require_writable(self) -> None:
        """Refuse a write aimed at the legacy Galaxy, which is read-only."""
        if self.target.legacy:
            raise GalaxyReadOnlyError(
                "The legacy Galaxy is read-only: jobs are submitted to the primary"
            )

    async def submit_job(self, submission: GalaxyJobSubmission) -> GalaxyJobResponse:
        """
        Submit a complete job: upload data and run the random lines tool.

        Returns job ID for tracking the random lines tool execution.
        """
        self._require_writable()
        if not self.is_available():
            raise Exception(
                "Galaxy service not available - check API key configuration"
            )

        logger.info(
            f"Submitting Galaxy job with {len(submission.tabular_data)} chars of data"
        )

        try:
            # Step 0: Get or create the shared BRC Analytics history
            history_id = await self._get_or_create_shared_history()

            # Step 1: Upload the tabular data
            upload_dataset_id = await self._upload_tabular_data(
                submission.tabular_data, submission.filename, history_id
            )

            # Step 2: Run the random lines tool on the uploaded data
            job_id = await self._run_random_lines_tool(
                upload_dataset_id, submission.num_random_lines, history_id
            )

            return GalaxyJobResponse(
                job_id=job_id,
                upload_dataset_id=upload_dataset_id,
                status="submitted",
                message=f"Job {job_id} submitted successfully",
            )

        except Exception as e:
            logger.error(f"Failed to submit Galaxy job: {str(e)}")
            raise Exception(f"Galaxy job submission failed: {str(e)}") from e

    def _index_cache_key(self, prefix: str) -> str:
        """Key the index list on what decides it, not on who is asking.

        The options belong to the tool, so one entry serves every caller, signed
        in or not -- and a re-pointed Galaxy or a bumped tool version gets its
        own entry rather than inheriting the old one's answer.
        """
        return self.cache.make_key(
            prefix,
            {
                "url": self.target.api_url,
                "tool": self.settings.GALAXY_KMINDEX_TOOL_ID,
            },
        )

    async def list_kmindex_indexes(self) -> List[str]:
        """List the Logan/kmindex indexes registered on the Galaxy instance.

        Never waits on Galaxy: a miss is answered from the last good list (or
        the shipped names) while a background refresh refills the cache.
        """
        if not self.is_available():
            raise Exception("Galaxy service not available")

        key = self._index_cache_key(KMINDEX_INDEX_CACHE_PREFIX)
        cached = await self.cache.get(key)
        if cached:
            return cached

        if key not in _INDEX_REFRESHES:
            cooldown_key = self._index_cache_key(KMINDEX_INDEX_COOLDOWN_PREFIX)
            if not await self.cache.get(cooldown_key):
                self._start_index_refresh(key)
        return await self._last_known_indexes()

    async def refresh_kmindex_indexes(self) -> List[str]:
        """Read the list from Galaxy now and cache it; [] if Galaxy would not.

        For the boot-time warm, which can afford to wait. Joins a refresh that
        is already running rather than starting a second one, and ignores the
        cooldown: a boot is not part of a burst.
        """
        if not self.is_available():
            raise Exception("Galaxy service not available")
        key = self._index_cache_key(KMINDEX_INDEX_CACHE_PREFIX)
        # Shielded so a cancelled caller does not cancel a refresh other misses
        # are counting on; shutdown cancels it through
        # cancel_kmindex_index_refreshes instead.
        return await asyncio.shield(self._start_index_refresh(key))

    def _start_index_refresh(self, key: str) -> asyncio.Task:
        """The in-flight refresh for this key, started if there is none.

        No await between the check and the insert, so concurrent misses cannot
        both start one. The task keeps this service alive past the request that
        made it, which is safe: it holds the process-wide cache and a bioblend
        client, and nothing closes either when the request ends.
        """
        task = _INDEX_REFRESHES.get(key)
        if task is None or task.done():
            task = asyncio.create_task(self._refresh_index_list(key))
            _INDEX_REFRESHES[key] = task
            task.add_done_callback(lambda t: _forget_index_refresh(key, t))
        return task

    async def _refresh_index_list(self, key: str) -> List[str]:
        """Read the index list from Galaxy and write both cache entries."""
        try:
            indexes = await asyncio.wait_for(
                self._build_kmindex_index_list(), KMINDEX_INDEX_READ_TIMEOUT
            )
        except Exception as e:
            logger.error(f"Failed to list kmindex indexes: {e}")
            indexes = []

        if not indexes:
            # An empty list reads as a search with nothing to search, so it is
            # treated as a failed read rather than cached as an answer.
            await self.cache.set(
                self._index_cache_key(KMINDEX_INDEX_COOLDOWN_PREFIX),
                True,
                KMINDEX_INDEX_COOLDOWN_SECONDS,
            )
            return []

        await self.cache.set(key, indexes, CacheTTL.ONE_DAY)
        await self.cache.set(
            self._index_cache_key(KMINDEX_INDEX_LAST_GOOD_PREFIX),
            indexes,
            CacheTTL.THIRTY_DAYS,
        )
        logger.info("Refreshed the kmindex index list: %d indexes", len(indexes))
        return indexes

    async def _build_kmindex_index_list(self) -> List[str]:
        """Read the index names off the pinned tool's form, uncached."""
        history_id = await self._get_or_create_shared_history()
        tool = await asyncio.to_thread(
            self.gi.tools.build,
            tool_id=self.settings.GALAXY_KMINDEX_TOOL_ID,
            history_id=history_id,
        )
        return _find_kmindex_options(tool.get("inputs", []))

    async def _last_known_indexes(self) -> List[str]:
        """The most recent good answer, or the names shipped with the build."""
        cached = await self.cache.get(
            self._index_cache_key(KMINDEX_INDEX_LAST_GOOD_PREFIX)
        )
        if cached:
            logger.info(
                "No fresh kmindex index list; serving %d from the last good answer",
                len(cached),
            )
            return cached
        logger.warning(
            "No kmindex index list cached at all; serving the %d shipped with "
            "this build",
            len(FALLBACK_INDEX_NAMES),
        )
        return list(FALLBACK_INDEX_NAMES)

    async def submit_kmindex_query(
        self,
        submission: KmindexSearch,
        wait: Optional[float] = None,
    ) -> GalaxyJobResponse:
        """
        Run kmindex against Logan indexes for a FASTA query.

        @param submission: the search.
        @param wait: seconds to wait for Galaxy to make the job once it has
            accepted the request; KMINDEX_TOOL_REQUEST_TIMEOUT if None.
        @raises ToolRequestPending: no job within `wait`; the request is still
            queued in Galaxy.
        """
        self._require_writable()
        if not self.is_available():
            raise Exception(
                "Galaxy service not available - check API key configuration"
            )

        # The list read never waits on Galaxy, so this costs nothing on the
        # happy path and keeps a typo from leaving an upload behind.
        known = set(await self.list_kmindex_indexes())
        unknown = [name for name in submission.indexes if name not in known]
        if unknown:
            shown = ", ".join(unknown[:5]) + (" ..." if len(unknown) > 5 else "")
            raise KmindexUnknownIndex(f"Unknown index name(s): {shown}")

        # The count, not the names: a search over every index would put ~1.9 KB
        # of index list in the log on every submission.
        logger.info(
            f"Submitting kmindex query against {len(submission.indexes)} "
            f"index(es) ({len(submission.sequence)} chars)"
        )

        tool_requested = False
        try:
            history_id = await self._get_or_create_shared_history()
            try:
                tool_request_id = await self._request_kmindex_job(
                    submission, history_id
                )
            except Exception as e:
                if not _is_missing_history_error(e):
                    raise
                # Galaxy refused it over the history, so nothing was queued and
                # one more go against a freshly resolved history is safe.
                logger.warning(
                    "Cached history %s is gone; resolving it again", history_id
                )
                await self._forget_shared_history()
                history_id = await self._get_or_create_shared_history()
                tool_request_id = await self._request_kmindex_job(
                    submission, history_id
                )
            tool_requested = True
            job_id = await self._job_for_tool_request(tool_request_id, timeout=wait)

            return GalaxyJobResponse(
                job_id=job_id,
                status="submitted",
                identity=self.credential.kind if self.credential else None,
                message=(
                    f"kmindex job {job_id} submitted against "
                    f"{len(submission.indexes)} index(es)"
                ),
            )

        except ToolRequestPending as e:
            # Not a failure yet; the caller decides whether it becomes one.
            logger.warning(f"kmindex query still queued: {e}")
            raise
        except Exception as e:
            if (
                isinstance(e, BioblendConnectionError)
                and getattr(e, "status_code", None) == 401
                and self.credential is not None
                and self.credential.kind == "user"
            ):
                # The body distinguishes "connect your account" from "this
                # token is wrong"; it never contains the token itself.
                logger.warning(
                    "Galaxy returned 401 for the user's bearer token: %s",
                    getattr(e, "body", ""),
                )
                if is_unlinked_account_error(e):
                    raise GalaxyAccountNotLinkedError(self.galaxy_login_url()) from e
            # Galaxy not answering is expected; the callers decide what to
            # tell the user, and an error here is a Sentry event per attempt.
            if is_galaxy_outage(e):
                logger.warning(f"Failed to submit kmindex query: {outage_cause(e)}")
            else:
                logger.error(f"Failed to submit kmindex query: {str(e)}")
            if isinstance(e, GalaxySubmitNotStarted):
                raise
            # A request Galaxy answered with an error queued nothing; one whose
            # answer never arrived may have.
            if not tool_requested and not isinstance(e, ToolRequestUnconfirmed):
                raise GalaxySubmitNotStarted(
                    f"kmindex query submission failed: {str(e)}"
                ) from e
            raise Exception(f"kmindex query submission failed: {str(e)}") from e

    async def _request_kmindex_job(
        self, submission: KmindexSearch, history_id: str
    ) -> str:
        """
        Ask Galaxy to run kmindex_query, returning the tool request's id.

        The query goes in as a base64:// URL carrying its SHA-256 rather than as
        a pasted upload. Galaxy materializes it before creating the job and
        reuses an existing dataset with the same source and hash, so a repeat of
        a query arrives as the same input, and use_cached_jobs can hand back the
        finished job as a copy instead of queueing another whole Vista node. A
        pasted upload is a new dataset every time and never matches. Probed on
        test.galaxyproject.org on 2026-10-14: a hit within a history and across
        histories of the same account. A repeat sent while the first job is
        still running isn't matched; only finished jobs are.

        @param submission: the validated query.
        @param history_id: where the job should land.
        @returns: the tool request id, to poll for the job.
        @raises ToolRequestUnconfirmed: the request went out and no answer came
            back, so Galaxy may or may not have queued it.
        """
        content = _normalized_fasta(submission.sequence).encode("utf-8")
        payload = {
            "history_id": history_id,
            # Nested state: the tool request API validates against the tool's
            # parameter model, so the legacy flat "cond|param" keys don't apply.
            "inputs": {
                "db_opts": {
                    "db_opts_selector": "db",
                    # Sorted so the order a caller lists indexes in can't make
                    # an otherwise identical search miss the cache.
                    "kmindex": sorted(submission.indexes),
                },
                "fastx": {
                    "ext": "fasta",
                    "hashes": [
                        {
                            "hash_function": "SHA-256",
                            "hash_value": hashlib.sha256(content).hexdigest(),
                        }
                    ],
                    "name": KMINDEX_QUERY_DATASET_NAME,
                    "src": "url",
                    "url": "base64://" + base64.b64encode(content).decode("ascii"),
                },
                "format": "json",
                "threshold": submission.threshold,
                "zvalue": submission.zvalue,
            },
            "tool_id": self.settings.GALAXY_KMINDEX_TOOL_ID,
            "use_cached_jobs": self.settings.KMINDEX_USE_CACHED_JOBS,
        }
        if _kmindex_takes_merge(self.settings.GALAXY_KMINDEX_TOOL_ID):
            # Explicit though it is the default: the read path depends on the
            # one merged dataset, and a changed default would quietly turn
            # every new job back into a collection. Left out for an older pin,
            # so rolling the env var back to 0.7.0 still submits.
            payload["inputs"]["merge"] = True
        try:
            response = await asyncio.to_thread(
                self.gi.make_post_request, f"{self.gi.url}/jobs", payload=payload
            )
        except BioblendConnectionError as e:
            # Only a 4xx is Galaxy refusing the request. A 5xx can come from a
            # proxy after Galaxy queued it, and bioblend also raises on a 200
            # whose body won't decode.
            status = getattr(e, "status_code", None)
            if status is None or not 400 <= status < 500:
                raise ToolRequestUnconfirmed(str(e)) from e
            raise
        except Exception as e:
            raise ToolRequestUnconfirmed(str(e)) from e
        tool_request_id = (
            response.get("tool_request_id") if isinstance(response, dict) else None
        )
        if not tool_request_id:
            raise ToolRequestUnconfirmed(f"No tool request id in {response!r:.200}")
        return tool_request_id

    async def check_tool_request(self, tool_request_id: str) -> Optional[str]:
        """
        Look once at a tool request for the job Galaxy made from it.

        Always on this service's Galaxy: tool request ids are short like a
        legacy job id, so for_job would send them to the wrong server.

        @param tool_request_id: from _request_kmindex_job.
        @returns: the job id, or None while the request is still queued.
        @raises GalaxySubmitNotStarted: Galaxy failed the request, so no job
            exists.
        @raises ToolRequestNotFound: Galaxy has no such request.
        @raises Exception: Galaxy couldn't be asked, or didn't say.
        """
        response = await asyncio.to_thread(
            self.gi.make_get_request,
            f"{self.gi.url}/tool_requests/{tool_request_id}",
        )
        # Only Galaxy's own answer counts. Its lookup has no owner check and
        # never answers 403, so a 403, or a 404 without its JSON err_code, came
        # from a proxy or a WAF -- what a brownout looks like, and no reason to
        # stop waiting. 400 too, when it's Galaxy saying it can't decode the
        # id: a link carried over from another Galaxy, say.
        if galaxy_says_missing(response.status_code, getattr(response, "text", "")):
            raise ToolRequestNotFound(f"Galaxy has no tool request {tool_request_id}")
        if response.status_code != 200:
            raise Exception(
                f"Reading tool request {tool_request_id}: HTTP {response.status_code}"
            )
        detail = response.json() or {}
        jobs = detail.get("jobs") or []
        if jobs:
            return jobs[0]["id"]
        if detail.get("state") == "failed":
            message = detail.get("state_message") or {}
            if isinstance(message, dict):
                message = message.get("err_msg")
            raise GalaxySubmitNotStarted(
                f"Galaxy could not queue the kmindex query: {message}"
            )
        return None

    async def _job_for_tool_request(
        self, tool_request_id: str, timeout: Optional[float] = None
    ) -> str:
        """
        Wait for Galaxy to create the job a tool request asked for.

        @param tool_request_id: from _request_kmindex_job.
        @param timeout: seconds to wait; KMINDEX_TOOL_REQUEST_TIMEOUT if None.
        @returns: the job id.
        @raises GalaxySubmitNotStarted: Galaxy failed the request, so no job
            exists.
        @raises ToolRequestPending: no job within the timeout. The request may
            still become one, so this is ambiguous.
        """
        if timeout is None:
            timeout = KMINDEX_TOOL_REQUEST_TIMEOUT
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            try:
                job_id = await self.check_tool_request(tool_request_id)
            except GalaxySubmitNotStarted:
                raise
            except Exception as e:
                # Moments after Galaxy took the request, any refusal to show
                # it is more likely a blip than an answer.
                logger.warning(f"Reading tool request {tool_request_id} failed: {e}")
                job_id = None
            if job_id:
                return job_id
            if loop.time() >= deadline:
                raise ToolRequestPending(tool_request_id, timeout)
            await asyncio.sleep(KMINDEX_TOOL_REQUEST_POLL)

    def _fetch_shard(self, dataset_id: str) -> bytes:
        """
        One GET for a shard's content.

        bioblend's download_dataset polls show_dataset for an ok state before
        every download, and a retry repeats both -- two requests per shard
        against a Galaxy that is already rate-limiting us. A shard is only read
        once its job is ok, so the state check buys nothing.

        @param dataset_id: the shard's dataset.
        @returns: the raw content.
        """
        return self._fetch_dataset(dataset_id)

    def _fetch_dataset(self, dataset_id: str, limit: Optional[int] = None) -> bytes:
        """
        A dataset's raw content, in one display GET.

        @param dataset_id: the dataset.
        @param limit: when set, stream the body and stop once it passes this
            many bytes, so a caller can tell an oversized dataset from one at
            the limit without ever holding the rest of it.
        @returns: the content; with a limit, at most one chunk past it.
        @raises ShardFetchError: Galaxy answered with anything but 200.
        """
        r = self.gi.make_get_request(
            f"{self.gi.url}/datasets/{dataset_id}/display",
            params={"preview": "false"},
            **({"stream": True} if limit is not None else {}),
        )
        try:
            if r.status_code != 200:
                raise ShardFetchError(r.status_code, f"{dataset_id}: {r.text[:200]}")
            if limit is None:
                return r.content
            body = bytearray()
            for chunk in r.iter_content(chunk_size=8192):
                body.extend(chunk)
                if len(body) > limit:
                    break
            return bytes(body)
        finally:
            r.close()

    async def _download_shard(
        self, dataset_id: str, semaphore: asyncio.Semaphore
    ) -> Optional[dict]:
        """Download one shard's JSON, backing off when Galaxy rate-limits us."""
        delay = KMINDEX_BACKOFF_SECONDS
        for attempt in range(KMINDEX_DOWNLOAD_ATTEMPTS):
            try:
                async with semaphore:
                    content = await asyncio.to_thread(self._fetch_shard, dataset_id)
                return json.loads(content)
            except Exception as e:
                # Sleep outside the semaphore so a backing-off task doesn't
                # hold a slot the other shards could be using. A gateway error is
                # as transient as a rate limit, and a shard given up on is a
                # hole in the hit list until the hourly re-aggregation.
                if (
                    not _is_retryable_fetch_error(e)
                    or attempt == KMINDEX_DOWNLOAD_ATTEMPTS - 1
                ):
                    logger.warning(f"Shard {dataset_id} download failed: {e}")
                    return None
                await asyncio.sleep(
                    delay * (1 + random.random() * KMINDEX_BACKOFF_JITTER)
                )
                delay *= 2
        return None

    async def get_kmindex_results(
        self,
        job_id: str,
        limit: int = 100,
        offset: int = 0,
        sort: KmindexSort = "score",
        order: Optional[KmindexOrder] = None,
        lane: AggregationLane = "native",
        wait: Optional[bool] = None,
    ) -> KmindexResults:
        """Merge a kmindex job's per-shard outputs into one ranked hit list.

        @param lane: whose merge slots a cold merge takes. The native lane
            waits its turn, as it always has; the partner lane answers
            GalaxyJobAggregating when all its slots are taken instead of
            waiting, because its callers poll and a connection parked behind
            other partner merges is one the proxy will cut anyway.
        @param wait: whether a cold merge waits for a free slot. Defaults to
            the lane's own habit; False makes the native lane answer like the
            partner one, for callers who poll and shouldn't queue there.
        """
        if not self.is_available():
            raise Exception("Galaxy service not available")

        aggregate, source_job_id = await self._load_aggregate(job_id, lane, wait)

        ordering, sort, order = await self._ordering_for(
            aggregate, source_job_id, sort, order or _default_order(sort)
        )
        # Single exit, so a cache hit can't skip annotation -- an earlier
        # version returned straight from the pre-lock hit and silently served
        # every warm request unannotated.
        return await self._annotate_with_sra(
            self._page_kmindex(
                aggregate,
                job_id,
                limit,
                offset,
                ordering=ordering,
                sort=sort,
                order=order,
                export_job_id=source_job_id,
            )
        )

    async def _load_aggregate(
        self,
        job_id: str,
        lane: AggregationLane = "native",
        wait: Optional[bool] = None,
    ) -> Tuple[dict, str]:
        """The job's cached aggregate, merging its shards first on a miss.

        Shared by the listing and the filtered reads, so a filtered link opened
        after the aggregate expired re-aggregates too -- which rewrites the
        export the filter runs over.

        @param job_id: the kmindex job.
        @param lane: whose aggregation lock a cold merge takes.
        @param wait: whether to wait for a free slot; None means the lane's
            default (native waits, partner doesn't).
        @returns: the aggregate, and the job it lives under: job_id's job-cache
            original when job_id is a copy, else job_id itself. The export file
            is written under that job too.
        """
        requested_job_id = job_id
        cache_key = self._agg_cache_key(job_id)
        aggregate = await self.cache.get(cache_key)
        source_status: Optional[GalaxyJobStatus] = None
        if aggregate is None:
            # A job-cache copy shares its original's outputs, so every copy
            # reads one aggregate instead of re-merging thousands of shards
            # each. The status is handed on, so a cold read still makes one
            # show_job, not two.
            job_id, source_status = await self._resolve_source(job_id)
            if job_id != requested_job_id:
                cache_key = self._agg_cache_key(job_id)
                aggregate = await self.cache.get(cache_key)

        if aggregate is None:
            # Someone else is already merging this job. Say so rather than
            # queue on the lock behind them: the caller can ask again, and a
            # connection parked for the length of a 2,869-shard merge is one
            # the proxy will cut before the answer exists.
            marker_key = self._aggregating_key(job_id)
            if await self.cache.get(marker_key):
                raise GalaxyJobAggregating(
                    f"Results for job {requested_job_id} are still being merged"
                )

            # Cap cold merges within the lane: each one holds every hit in
            # memory until it is ranked and capped. Two readers of the same job
            # never both merge -- that is the claim below, not this.
            slots = _AGGREGATION_LANES[lane]
            # No await between this check and the acquire below, so on one event
            # loop a free slot is still free when async-with takes it.
            if wait is None:
                wait = lane != "partner"
            if not wait and slots.locked():
                raise GalaxyJobAggregating(
                    f"Results for job {requested_job_id} are queued behind other merges"
                )
            async with slots:
                # Re-check: whoever held the lock may have just built it.
                aggregate = await self.cache.get(cache_key)
                if aggregate is None:
                    # The lane only caps its own merges, and the check above
                    # races, so the job itself is claimed atomically: one
                    # merge per job across both lanes, and whoever loses is told
                    # to come back rather than merging it a second time.
                    if not await self.cache.claim(marker_key, CacheTTL.ONE_HOUR):
                        raise GalaxyJobAggregating(
                            f"Results for job {requested_job_id} are still being merged"
                        )
                    try:
                        # Re-check once more under the claim: the other lane can
                        # finish, cache its result and drop the marker between
                        # our miss above and this claim, and merging again then
                        # repeats the downloads -- and a second pass that loses
                        # shards would overwrite a complete result with a
                        # partial one.
                        aggregate = await self.cache.get(cache_key)
                        if aggregate is None:
                            aggregate = await self._aggregate_shards(
                                job_id, source_status
                            )
                    finally:
                        await self.cache.delete(marker_key)
        return aggregate, job_id

    async def _filterable_export(self, aggregate: dict, job_id: str) -> Path:
        """The export a filtered read runs over, or why there is none.

        @param aggregate: the job's aggregate.
        @param job_id: the kmindex job.
        @returns: the path of a current export.
        @raises KmindexFiltersUnavailable: with a reason the UI can show; its
            KmindexExportTooLarge subclass when the search can never have one.
        """
        export = self._export_state(aggregate, job_id)
        if export["status"] == EXPORT_TOO_LARGE:
            raise KmindexExportTooLarge(
                "Filtering needs the full match set on disk, and this search "
                "matched too many runs for one to be prepared."
            )
        path = export_file_path(self.settings.KMINDEX_EXPORT_DIR, job_id)
        current = False
        if export["status"] == EXPORT_AVAILABLE and path is not None:
            try:
                current = await asyncio.to_thread(export_is_current, path)
            except Exception as e:
                logger.warning(f"kmindex job {job_id}: unreadable export: {e}")
        if not current:
            raise KmindexFiltersUnavailable(
                "Filtering needs the full match set on disk, and it is not "
                "available for this search right now."
            )
        return path

    async def get_filtered_kmindex_results(
        self,
        job_id: str,
        filters: KmindexFilters,
        limit: int = 100,
        offset: int = 0,
        sort: KmindexSort = "score",
        order: Optional[KmindexOrder] = None,
    ) -> KmindexResults:
        """A page of the filtered match set, served from the export parquet.

        Filters every matched row, not the top 50,000, then caps what can be
        paged at KMINDEX_MAX_HITS the way the listing is, keeping the true
        count in filtered_matches; the filtered export stays uncapped. Needs
        neither Redis beyond the aggregate nor the mirror: rows in the file
        already carry their metadata. BioSample is the exception, read from the mirror
        when it can answer, since the export has no such column.

        @param job_id: the kmindex job.
        @param filters: a non-empty filter.
        @param limit: page size.
        @param offset: rows to skip.
        @param sort: column to order by.
        @param order: direction, defaulting as the listing does.
        @returns: the page, with filtered=True.
        @raises KmindexFiltersUnavailable: when there is no current export.
        """
        if not self.is_available():
            raise Exception("Galaxy service not available")
        aggregate, source_job_id = await self._load_aggregate(job_id)
        path = await self._filterable_export(aggregate, source_job_id)
        order = order or _default_order(sort)
        page = await asyncio.to_thread(
            kmindex_filters.subset_page,
            path,
            filters,
            limit,
            offset,
            sort,
            order,
            KMINDEX_MAX_HITS,
        )
        matched = page["matched"]
        export = self._export_state(aggregate, source_job_id)
        hits = [KmindexHit(**h) for h in page["hits"]]
        await self._fill_biosample(hits)
        return KmindexResults(
            job_id=job_id,
            query_name=aggregate.get("query_name"),
            total_hits=min(matched, KMINDEX_MAX_HITS),
            total_matches=aggregate["total_matches"],
            filtered_matches=matched,
            shards_failed=aggregate.get("shards_failed", 0),
            shards_searched=aggregate.get("shards_searched", 0),
            shards_with_hits=aggregate.get("shards_with_hits", 0),
            truncated=matched > KMINDEX_MAX_HITS,
            # The cap here is one rank cut over the filtered rows, not the
            # merge's cut across indexes, so per-index accounting has nothing
            # to say about it.
            per_index=[],
            cohort=aggregate.get("cohort"),
            geography=aggregate.get("geography"),
            export_bytes=export["bytes"],
            export_rows=export["rows"],
            export_status=export["status"],
            limit=limit,
            offset=offset,
            sort=sort,
            order=order,
            sra_mirror_available=True,
            sra_annotated=sum(1 for hit in hits if hit.sra is not None),
            filtered=True,
            hits=hits,
        )

    async def get_filtered_kmindex_summary(
        self, job_id: str, filters: KmindexFilters
    ) -> KmindexSummary:
        """The filtered cohort and geography, shaped as the unfiltered ones.

        @param job_id: the kmindex job.
        @param filters: the filter; an empty one summarizes the whole file.
        @returns: the summary.
        @raises KmindexFiltersUnavailable: when there is no current export.
        """
        if not self.is_available():
            raise Exception("Galaxy service not available")
        aggregate, source_job_id = await self._load_aggregate(job_id)
        path = await self._filterable_export(aggregate, source_job_id)
        summary = await asyncio.to_thread(kmindex_filters.subset_summary, path, filters)
        return KmindexSummary(
            cohort=summary["cohort"],
            geography=summary["geography"],
            matched=summary["matched"],
            total_matches=aggregate["total_matches"],
        )

    async def get_cached_kmindex_results(
        self, job_id: str, limit: int = 25, offset: int = 0
    ) -> Optional[KmindexResults]:
        """Page a job's aggregate if -- and only if -- it is already cached.

        The assistant's read path. get_kmindex_results builds the aggregate on
        a miss, which pulls every shard from Galaxy in a capped merge lane and
        can take over a minute cold; a chat turn has 110 seconds and a
        tool call far less. So this never aggregates: a miss is None and the
        caller sends the user to the results page, which does.

        Needs no Galaxy connection -- paging a cached aggregate is Redis plus
        the mirror -- so it is deliberately not gated on is_available().
        """
        cached = await self._cached_aggregate(job_id)
        if cached is None:
            return None
        aggregate, export_job_id = cached
        return await self._annotate_with_sra(
            self._page_kmindex(
                aggregate, job_id, limit, offset, export_job_id=export_job_id
            )
        )

    async def _cached_aggregate(self, job_id: str) -> Optional[Tuple[dict, str]]:
        """A job's aggregate from Redis alone, and the job it lives under.

        A job-cache copy's aggregate lives under its original; only the
        cached status is consulted to find it, so this never touches Galaxy.
        """
        aggregate = await self.cache.get(self._agg_cache_key(job_id))
        if aggregate is not None:
            return aggregate, job_id
        source = await self._cached_copied_from(job_id)
        if source:
            aggregate = await self.cache.get(self._agg_cache_key(source))
            if aggregate is not None:
                return aggregate, source
        return None

    async def get_cached_kmindex_export(self, job_id: str) -> Optional[Path]:
        """The job's current export parquet, if its aggregate is already
        cached.

        The assistant's way onto the whole match set. The results page reaches
        the export through _load_aggregate, which merges every shard on a miss;
        a chat turn can't wait for that, and the page is what pays for it. So
        this reads Redis, then asks _filterable_export (a stat and a footer
        read).

        The two ways of having no export are kept apart because only one of
        them is fixed by opening the results page. That re-aggregates, and so
        rewrites the export, only when the aggregate is not cached.

        @returns: the export's path, or None when the aggregate is not cached.
        @raises KmindexFiltersUnavailable: the aggregate is cached and has no
            current export behind it, which a visit to the page won't change.
            KmindexExportTooLarge when the search can never have one.
        """
        cached = await self._cached_aggregate(job_id)
        if cached is None:
            return None
        aggregate, export_job_id = cached
        return await self._filterable_export(aggregate, export_job_id)

    async def ensure_kmindex_export(
        self,
        job_id: str,
        lane: AggregationLane = "native",
    ) -> Path:
        """The job's current export parquet, merging its shards first if needed.

        The download's way onto the export. The file is only written by a merge,
        and a merge used to start only when someone opened the results, so a
        search handed straight from a script to a download had nothing to
        serve. This merges on demand instead, on the caller's lane, and by
        default without queueing for a slot: a downloader polls, so being told
        to come back is better than a connection parked behind other merges.

        A cached aggregate can outlive its file (swept, a redeployed volume, a
        file from before the score correction). Re-reading it would only report
        the same missing file, so it is dropped and the job merged once more.

        @param job_id: the kmindex job, or a job-cache copy of one.
        @param lane: whose merge slots a cold merge takes; a full lane answers
            GalaxyJobAggregating rather than queueing.
        @returns: the current export's path, under the job the file was
            written for (a copy's original).
        @raises GalaxyJobNotComplete, GalaxyJobAggregating, GalaxyJobFailed,
            GalaxyJobNotFound: as _load_aggregate does.
        @raises KmindexExportTooLarge: the search matched too many runs for an
            export ever to be written.
        @raises KmindexFiltersUnavailable: no export directory is configured, or
            a fresh merge still left no current file.
        """
        export_dir = self.settings.KMINDEX_EXPORT_DIR
        if export_file_path(export_dir, job_id) is None:
            raise KmindexFiltersUnavailable("No export directory is configured")

        # A file already on disk needs no merge, whoever asked for it last.
        source_job_id = await self.source_job_id(job_id)
        for candidate in dict.fromkeys((job_id, source_job_id)):
            path = export_file_path(export_dir, candidate)
            if path is not None and await asyncio.to_thread(usable_export_file, path):
                return path

        aggregate, export_job_id = await self._load_aggregate(
            job_id, lane=lane, wait=False
        )
        try:
            return await self._filterable_export(aggregate, export_job_id)
        except KmindexExportTooLarge:
            raise
        except KmindexFiltersUnavailable:
            claimed = (aggregate.get("export") or {}).get("status")
            if claimed != EXPORT_AVAILABLE:
                # The merge wrote nothing (no hits, no export capability, a
                # failed write), so merging again would only repeat that --
                # and the aggregate it would drop is what the results page
                # serves from.
                # No hits is only "matched nothing" when every shard was read:
                # a partial that lost shards may be missing the hits, and is
                # merged again once its hour is up.
                if not aggregate.get("hits") and not aggregate.get("shards_failed"):
                    raise KmindexExportEmpty(
                        f"Job {job_id} matched no runs, so there is nothing to download"
                    ) from None
                raise
        # The aggregate says a file was written, but it's gone or predates the
        # score correction. Drop every claim this job reads through, so the one
        # merge that follows is real, and let whatever it says stand.
        for key in dict.fromkeys((job_id, export_job_id, source_job_id)):
            await self.cache.delete(self._agg_cache_key(key))
        aggregate, export_job_id = await self._load_aggregate(
            job_id, lane=lane, wait=False
        )
        return await self._filterable_export(aggregate, export_job_id)

    async def source_job_id(self, job_id: str) -> str:
        """
        The job whose outputs this one shares: its job-cache original, if any.

        Galaxy answers a repeated query with a copy of the finished job, under a
        new id. The copy's outputs are the original's datasets, so results and
        the export are built once, under the original, and every copy reads
        them. Anything that keeps a link from being followed -- Galaxy down, the
        original purged -- stops at the last job that answered, which still has
        the outputs to merge.

        @param job_id: the job asked about.
        @returns: the original job's id, or job_id if it isn't a copy.
        """
        return (await self._resolve_source(job_id))[0]

    async def get_kmindex_query(self, job_id: str) -> dict:
        """
        What a search asked: its FASTA as Galaxy holds it, and its parameters.

        A job-cache copy answers with its original's, the job its results and
        export are built from; the query is the same either way, since that is
        what made it a copy. Never aggregates, so the most this costs is a
        status read, a show_job and a download of the query, a few kilobytes
        or, for a long gene, tens of them.

        @param job_id: the kmindex job.
        @returns: query_fasta, indexes, threshold, zvalue, kmer_size, tool_id,
            tool_version, galaxy_url and search_date.
        @raises GalaxyJobNotFound: Galaxy has no such job.
        @raises KmindexQueryUnavailable: it isn't a kmindex search, or its
            query dataset is gone.
        """
        if not self.is_available():
            raise Exception("Galaxy service not available")
        # One record, under the original. An original or an already-resolved
        # copy finds it from Redis alone, so a repeat ask costs no status read.
        cached = await self.cache.get(
            self._query_cache_key(await self._known_copy_of(job_id) or job_id)
        )
        if cached:
            return cached
        return await self._kmindex_query_record(await self.source_job_id(job_id))

    def _query_cache_key(self, job_id: str) -> str:
        return self.cache.make_key(
            KMINDEX_QUERY_PREFIX, {"job_id": job_id, "url": self.target.api_url}
        )

    async def _kmindex_query_record(
        self, job_id: str, job: Optional[dict] = None
    ) -> dict:
        """get_kmindex_query for exactly this job, copy or not.

        @param job_id: the job.
        @param job: its show_job dict, when the caller already holds it.
        """
        key = self._query_cache_key(job_id)
        cached = await self.cache.get(key)
        if cached:
            return cached
        if not isinstance(job, dict):
            try:
                # Not full_details: the plain job dict already carries tool_id,
                # tool_version, params, inputs and create_time.
                job = await asyncio.to_thread(self.gi.jobs.show_job, job_id)
            except BioblendConnectionError as e:
                if is_missing_job_error(e):
                    raise job_not_found(job_id, e) from e
                raise
        tool_id = job.get("tool_id") if isinstance(job, dict) else None
        if not isinstance(tool_id, str) or "kmindex_query" not in tool_id:
            raise KmindexQueryUnavailable(f"Job {job_id} is not a Logan search")
        source = (job.get("inputs") or {}).get(KMINDEX_QUERY_INPUT)
        dataset_id = source.get("id") if isinstance(source, dict) else None
        if not dataset_id:
            raise KmindexQueryUnavailable(f"Job {job_id} has no query input")
        params = job.get("params")
        query = {
            # The one place this reads which Galaxy it is talking to.
            "galaxy_url": self.target.base_url,
            "indexes": _submitted_index_names(params),
            "kmer_size": KMER_SIZE,
            "query_fasta": await asyncio.to_thread(self._fetch_query, dataset_id),
            "search_date": _search_date(job.get("create_time")),
            "threshold": _submitted_threshold(params),
            "tool_id": tool_id,
            "tool_version": job.get("tool_version"),
            "zvalue": _submitted_zvalue(params),
        }
        await self.cache.set(key, query, CacheTTL.THIRTY_DAYS)
        return query

    def _fetch_query(self, dataset_id: str) -> str:
        """
        The query dataset's content, byte for byte.

        One GET, like a shard: the dataset was ok before the job could run,
        so bioblend's state poll buys nothing.

        @param dataset_id: the job's fastx input.
        @returns: the FASTA as Galaxy holds it.
        @raises KmindexQueryUnavailable: Galaxy refused it as gone or not ours,
            or it is too big or not text (a gzip'd FASTA, say) to hand back.
        """
        try:
            content = self._fetch_dataset(dataset_id, limit=KMINDEX_QUERY_MAX_BYTES)
        except ShardFetchError as e:
            if e.status in (400, 403, 404):
                raise KmindexQueryUnavailable(
                    f"Query dataset {dataset_id} is gone: {e}"
                ) from e
            raise
        if len(content) > KMINDEX_QUERY_MAX_BYTES:
            raise KmindexQueryUnavailable(
                f"Query dataset {dataset_id} is over {KMINDEX_QUERY_MAX_BYTES} bytes"
            )
        try:
            return content.decode("utf-8")
        except UnicodeDecodeError as e:
            raise KmindexQueryUnavailable(
                f"Query dataset {dataset_id} is not UTF-8 text"
            ) from e

    async def _resolve_source(
        self, job_id: str
    ) -> Tuple[str, Optional[GalaxyJobStatus]]:
        """source_job_id, plus the source's status when it was read.

        @param job_id: the job asked about.
        @returns: the source job's id, and its status, or None if reading it
            failed.
        """
        known = await self._known_copy_of(job_id)
        if known:
            return known, None
        answered: Tuple[str, Optional[GalaxyJobStatus]] = (job_id, None)
        current, seen = job_id, {job_id}
        for _ in range(KMINDEX_COPY_HOPS):
            try:
                status = await self.get_job_status(current)
            except Exception as e:
                logger.info(f"Could not read job {current} following copy links: {e}")
                break
            answered = (current, status)
            parent = status.copied_from_job_id
            if not isinstance(parent, str) or not parent or parent in seen:
                break
            seen.add(parent)
            current = parent
        source, status = answered
        # Only a walk that reached a job which isn't itself a copy is worth
        # remembering for a month. One cut short by a failed read stops at a
        # copy, and caching that would keep this job merging there rather than
        # sharing the original's aggregate once Galaxy answers again.
        if source != job_id and status is not None and not status.copied_from_job_id:
            await self.cache.set(
                self._copy_of_key(job_id), source, CacheTTL.THIRTY_DAYS
            )
        return answered

    def _copy_of_key(self, job_id: str) -> str:
        return self.cache.make_key(KMINDEX_COPY_OF_PREFIX, {"job_id": job_id})

    async def _known_copy_of(self, job_id: str) -> Optional[str]:
        """The original a copy was already resolved to, from Redis alone."""
        known = await self.cache.get(self._copy_of_key(job_id))
        return known if isinstance(known, str) and known else None

    async def _cached_copied_from(self, job_id: str) -> Optional[str]:
        """The job-cache original, read from the status cache alone.

        @param job_id: the job asked about.
        @returns: the original's id, or None when it isn't a copy or its
            status isn't cached.
        """
        known = await self._known_copy_of(job_id)
        if known:
            return known
        cached = await self.cache.get(
            self.cache.make_key("galaxy:job_status", {"job_id": job_id})
        )
        return (cached or {}).get("copied_from_job_id")

    def _agg_cache_key(self, job_id: str) -> str:
        """Where a job's aggregate lives, for the mirror we are serving from.

        The mirror's capability set is part of the key, not just of the value.
        A capability the mirror cannot serve is skipped rather than attempted,
        and the result is a steady state worth caching for the full TTL -- correct
        while the process runs, because a file cannot grow a column underneath
        it. But the whole point of the per-capability check is the window
        where the backend is deployed ahead of a mirror rebuild, and that
        window ends with a restart onto a wider file. Keyed on job id alone,
        every aggregate computed during the window would keep serving without
        geography for the rest of its TTL after the mirror that has it is live.

        Folding the fingerprint in makes that restart a clean miss instead: one
        re-aggregation per job at the moment the capability set actually
        changes, and full-day caching either side of it. The alternative --
        shortening the TTL whenever a capability was skipped -- would pay an
        hourly re-aggregation for the entire deploy-ahead window rather than
        one at the end of it, which is the cost the one-hour TTL exists to
        bound in the first place.

        @param job_id: the kmindex job.
        @returns: the cache key.
        """
        fingerprint = (
            self.sra_mirror.capability_fingerprint() if self.sra_mirror else "none"
        )
        return self.cache.make_key(
            KMINDEX_AGG_CACHE_PREFIX, {"job_id": job_id, "mirror": fingerprint}
        )

    def _aggregating_key(self, job_id: str) -> str:
        """Where the marker saying this job is mid-merge lives.

        @param job_id: the kmindex job.
        @returns: the cache key.
        """
        return self.cache.make_key(KMINDEX_AGGREGATING_PREFIX, {"job_id": job_id})

    async def _ordering_for(
        self,
        aggregate: dict,
        job_id: str,
        sort: KmindexSort,
        order: KmindexOrder,
    ) -> Tuple[Optional[List[int]], KmindexSort, KmindexOrder]:
        """
        How to walk the listed hits for a sort, and which sort that turned out
        to be.

        Returns (ordering, sort, order). `ordering` is a permutation of hit
        positions, or None for the stored order, which is score descending.
        The sort and order come back because they can change: a metadata sort
        needs the mirror, and when the mirror cannot answer the page is served
        in score order and says so, rather than 500ing or pretending.
        """
        hits = aggregate["hits"]
        descending = order == "desc"
        if sort == "score":
            return (
                (None if descending else list(range(len(hits) - 1, -1, -1))),
                sort,
                order,
            )
        if sort == "accession":
            # reverse=True keeps ties in listing order, which is score rank.
            return (
                sorted(
                    range(len(hits)),
                    key=lambda i: hits[i]["accession"],
                    reverse=descending,
                ),
                sort,
                order,
            )
        if not self._mirror_can(CAPABILITY_ANNOTATION):
            return None, "score", "desc"

        # A permutation only fits the listing it was built over, and the listing
        # under one job id can change while a two-hour permutation is still
        # cached: a partial aggregate lives an hour, and the one that replaces
        # it can hold different accessions at the same length -- both capped at
        # KMINDEX_MAX_HITS, say. A length check can't see that, and the stale
        # permutation would silently misorder every page, so the listing itself
        # goes in the key.
        listing = hashlib.sha256(
            "\n".join(h["accession"] for h in hits).encode()
        ).hexdigest()
        key = self.cache.make_key(
            KMINDEX_ORDER_CACHE_PREFIX,
            {
                "job_id": job_id,
                "listing": listing,
                "mirror": self.sra_mirror.capability_fingerprint(),
                "order": order,
                "sort": sort,
            },
        )
        cached = await self.cache.get(key)
        if cached is not None:
            return list(cached), sort, order
        try:
            ordering = await asyncio.to_thread(
                self.sra_mirror.order_hits, hits, sort, descending
            )
        except ValueError as e:
            # order_hits only raises this for a column it has no expression
            # for, which means KmindexSort and _SORTABLE_COLUMNS have drifted:
            # the header stays clickable and never lights up, and every request
            # for it silently serves score order. That is a bug in this repo
            # rather than a mirror having a bad day, so it is louder.
            logger.error(
                f"kmindex job {job_id}: {sort} is an accepted sort but the "
                f"mirror cannot order by it; serving score order: {e}"
            )
            return None, "score", "desc"
        except Exception as e:
            # A sort is a convenience on top of the listing; the listing must
            # still come back.
            logger.warning(f"kmindex job {job_id}: could not order by {sort}: {e}")
            return None, "score", "desc"
        await self.cache.set(key, ordering, KMINDEX_AGG_TTL)
        return ordering, sort, order

    def _mirror_can(self, capability: str) -> bool:
        """Whether the mirror can answer for one serving path.

        Narrower than is_available on purpose. The mirror is copied to the
        host out of band, so the backend routinely runs against a file older
        than itself; asking per capability keeps a query that is ahead of the
        file from taking the rest of the mirror down with it, and turns what
        used to be a per-request exception into one startup warning.
        """
        return bool(
            self.sra_mirror
            and self.sra_mirror.is_available()
            and self.sra_mirror.has_capability(capability)
        )

    async def _fill_biosample(self, hits: List[KmindexHit]) -> None:
        """
        Carry BioSample onto a filtered page from the mirror.

        The export predates the biosample column, so a page read from it has
        none, and the BioSample column would go blank the moment a filter is
        applied. Best effort, like annotation: the page is correct without it.
        """
        wanted = [hit.accession for hit in hits if hit.sra is not None]
        if not wanted or not (
            self._mirror_can(CAPABILITY_ANNOTATION)
            and self._mirror_can(CAPABILITY_BIOSAMPLE)
        ):
            return
        try:
            by_accession = await asyncio.to_thread(
                self.sra_mirror.runs_by_accession, wanted
            )
        except Exception as e:
            logger.warning(f"BioSample lookup for a filtered page failed: {e}")
            return
        for hit in hits:
            metadata = by_accession.get(hit.accession)
            if hit.sra is not None and metadata:
                hit.sra.biosample = metadata.get("biosample")

    async def _annotate_with_sra(self, results: KmindexResults) -> KmindexResults:
        """
        Join SRA mirror metadata onto the hits on this page.

        Only the current page is annotated -- a query can match tens of
        thousands of accessions, and nobody needs metadata for the ones they
        aren't looking at. Misses are left as None and should be rare: the
        mirror holds every SRA run as of its build, so a miss is a run newer
        than the mirror or one SRA has no run record for.
        """
        if not self._mirror_can(CAPABILITY_ANNOTATION):
            return results

        try:
            by_accession = await asyncio.to_thread(
                self.sra_mirror.runs_by_accession,
                [hit.accession for hit in results.hits],
            )
        except Exception as e:
            # Annotation is additive; a mirror problem shouldn't cost the
            # caller their search results.
            logger.warning(f"SRA annotation failed: {e}")
            return results

        results.sra_mirror_available = True
        for hit in results.hits:
            metadata = by_accession.get(hit.accession)
            if metadata:
                hit.sra = SraRunMetadata(**metadata)
                results.sra_annotated += 1
        return results

    async def _cohort_for(
        self, job_id: str, hits: List[dict]
    ) -> Tuple[Optional[dict], Optional[Exception]]:
        """
        Count and facet the complete hit set against the SRA mirror.

        Returns (cohort, error). The error separates a mirror that isn't
        configured -- a steady state, where retrying changes nothing and the
        result is safe to cache without a cohort -- from a read that broke,
        which must not be cached, because the pre-cap hit list it would have
        been computed from stops existing when aggregation returns. It is the
        exception itself so the caller's one report can carry it.

        Runs in a worker thread: the mirror is sync DuckDB, and this query
        takes about a second on a million-hit job, which is far too long to
        spend on the event loop.
        """
        if not self._mirror_can(CAPABILITY_COHORT):
            return None, None

        try:
            cohort = await asyncio.to_thread(
                self.sra_mirror.cohort_for_accessions,
                [hit["accession"] for hit in hits],
            )
        except Exception as e:
            # Nothing is salvaged from a failed read. The cohort is the number
            # every other count in the response is measured against, so a
            # partially-filled one would undermine exactly what it exists for.
            logger.warning(f"kmindex job {job_id}: cohort query failed: {e}")
            return None, e
        return cohort, None

    async def _geography_for(
        self, job_id: str, hits: List[dict]
    ) -> Tuple[Optional[dict], Optional[Exception]]:
        """
        Roll up where the complete hit set was sampled from.

        Third call in the same window as the cohort and the export, for the
        same reason: after this the hits are capped at 50,000 and the other
        million are only recoverable by re-downloading every shard from a
        rate-limited Galaxy.

        Returns (geography, error) on the cohort's contract. A mirror that
        cannot answer -- unconfigured, or a file predating the columns this
        needs -- is a steady state the aggregate is safe to cache without;
        a read that started and broke is not, because it would freeze a map
        that is only missing by accident.

        Hits rather than accessions, because the point layer colours by score
        and the score exists only on the hit. Whether the mirror can answer
        for coordinates at all is decided inside the query, one capability
        down: a file older than schema_version 6 still returns its countries.

        @param job_id: the job being aggregated, for the log line.
        @param hits: every hit, before the cap.
        @returns: the geography payload, and the error if the read failed.
        """
        if not self._mirror_can(CAPABILITY_GEOGRAPHY):
            return None, None

        try:
            geography = await asyncio.to_thread(
                self.sra_mirror.geography_for_hits, hits
            )
        except Exception as e:
            # Nothing partial is salvaged, for the cohort's reason: the
            # denominator beside the map is the number that makes the map
            # honest, and a half-filled one is worse than no map.
            logger.warning(f"kmindex job {job_id}: geography query failed: {e}")
            return None, e
        return geography, None

    def _exports_enabled(self) -> bool:
        """Whether aggregation writes an export at all on this deployment."""
        return bool(self.settings.KMINDEX_EXPORT_DIR) and self._mirror_can(
            CAPABILITY_EXPORT
        )

    async def _export_metadata(
        self, job_id: str, job: Optional[dict] = None
    ) -> Optional[Dict[str, str]]:
        """
        The search's provenance for its export's footer, or None.

        Additive like the export itself: a query Galaxy won't hand back costs
        the file its footer, not the file.

        @param job_id: the job being aggregated, never a copy.
        @param job: its show_job dict, when the aggregation already read it.
        @returns: logan.* footer key-values, or None.
        """
        try:
            return export_metadata(await self._kmindex_query_record(job_id, job))
        except Exception as e:
            logger.warning(
                f"kmindex job {job_id}: export goes out without its query: {e}"
            )
            return None

    async def _export_for(
        self,
        job_id: str,
        hits: List[dict],
        metadata: Optional[Dict[str, str]] = None,
    ) -> Tuple[Optional[dict], Optional[Exception]]:
        """
        Materialize the complete hit set, enriched, so it can be downloaded.

        Same window and the same reason as _cohort_for: the pre-cap list is
        alive here and nowhere else. Once aggregation returns, the aggregate
        holds 50,000 hits with no metadata on them, so rebuilding the full
        enriched set would mean re-downloading every shard and taking another
        merge slot.

        Additive, so it cannot cost anyone their search: a write that fails
        leaves the results correct and simply without a download. Returns
        (record, error) for the same reason _cohort_for does -- an unconfigured
        export is a steady state worth caching for the full TTL, a broken write
        is not.

        @param job_id: the job being aggregated; names the file.
        @param hits: every hit, before the cap, in ranked order.
        @param metadata: footer key-values to write with it, or None.
        @returns: the export record to store on the aggregate, and the error
            if the write failed.
        """
        if not self._exports_enabled():
            return None, None

        try:
            record = await asyncio.to_thread(
                self.sra_mirror.export_hits,
                job_id,
                hits,
                self.settings.KMINDEX_EXPORT_DIR,
                metadata=metadata,
            )
        except Exception as e:
            logger.warning(f"kmindex job {job_id}: export materialization failed: {e}")
            return None, e
        return record, None

    async def _download_collection(
        self, job_id: str, status: GalaxyJobStatus
    ) -> Optional[List[Optional[dict]]]:
        """
        Every shard in one request, from the job's output collection as a zip.

        One GET per shard is thousands of requests for an all-index search, and
        Galaxy rate-limits us well before that. Galaxy streams the archive, so a
        big one does not trip the read timeout.

        @param job_id: the job, for logging.
        @param status: the job's status, carrying its outputs and collection.
        @returns: the parsed shards, or None to fall back to per-shard
            downloads -- no collection, a download that kept failing, or an
            archive whose member count does not match the job's outputs.
        """
        if not status.output_collection_id:
            return None
        delay = KMINDEX_BACKOFF_SECONDS
        for attempt in range(KMINDEX_COLLECTION_ATTEMPTS):
            try:
                shards = await asyncio.to_thread(
                    self._fetch_collection, status.output_collection_id
                )
            except Exception as e:
                if (
                    not _is_retryable_fetch_error(e)
                    or attempt == KMINDEX_COLLECTION_ATTEMPTS - 1
                ):
                    logger.warning(
                        f"kmindex job {job_id}: collection download failed, "
                        f"falling back to per-shard downloads: {e}"
                    )
                    return None
                await asyncio.sleep(
                    delay * (1 + random.random() * KMINDEX_BACKOFF_JITTER)
                )
                delay *= 2
                continue
            if len(shards) != len(status.outputs):
                # Not knowing which outputs are missing, a short archive can't be
                # patched shard by shard -- and merging it anyway would report
                # the gap as "no hits" rather than as failed shards.
                logger.warning(
                    f"kmindex job {job_id}: collection held {len(shards)} shards "
                    f"but the job has {len(status.outputs)} outputs; falling back "
                    "to per-shard downloads"
                )
                return None
            return shards
        return None

    async def _download_merged(
        self, job_id: str, dataset_id: str
    ) -> List[Optional[dict]]:
        """
        Every shard from the job's one merged results dataset.

        @param job_id: the job, for logging.
        @param dataset_id: its merged output.
        @returns: one parsed shard per shard kmindex searched.
        @raises GalaxyJobFailed: Galaxy served the file whole at zero bytes,
            which won't change on a later read.
        @raises Exception: the file could not be read. Nothing else holds the
            hits, so an empty or partial answer here would be cached as a
            complete one; failing leaves the next read to try again.
        """
        delay = KMINDEX_BACKOFF_SECONDS
        for attempt in range(KMINDEX_MERGED_ATTEMPTS):
            try:
                document = await asyncio.to_thread(self._fetch_merged, dataset_id)
            except EmptyMergedResults as e:
                # A job that matched nothing still writes a key per shard, so
                # zero bytes is a run that died after kmindex reported success.
                # The file won't change: fail the job so the caller resubmits,
                # rather than erroring on every read. A warning, not an error:
                # it's Galaxy's fault and would otherwise repeat in Sentry on
                # every read, but it still wants a trace somewhere.
                logger.warning(
                    f"kmindex job {job_id} finished ok with an empty merged "
                    f"results file {dataset_id}"
                )
                # Galaxy's job cache only hands out original jobs, and skips
                # one with a deleted output. Without this, the same search
                # sent again comes back as a copy of this job and its file.
                # Not on the legacy Galaxy: it's read-only, and a resubmit
                # goes to the primary, whose job cache never sees this job.
                if not self.target.legacy:
                    try:
                        await asyncio.to_thread(self._delete_dataset, dataset_id)
                    except Exception as delete_error:
                        logger.warning(
                            f"kmindex job {job_id}: could not delete empty merged "
                            f"results {dataset_id}: {delete_error}"
                        )
                # The dataset id is in the warning above; this message reaches
                # the results page, partners and MCP clients, who can't use it.
                raise GalaxyJobFailed(
                    f"Job {job_id} finished, but its merged results are empty; "
                    "submit the search again"
                ) from e
            except Exception as e:
                # A stream cut short can arrive as truncated JSON rather than
                # as a transport error, the way a short archive fails to open --
                # or, cut inside a multi-byte character, as bytes that won't
                # decode at all.
                retryable = _is_retryable_fetch_error(e) or isinstance(
                    e, (json.JSONDecodeError, UnicodeDecodeError)
                )
                if not retryable or attempt == KMINDEX_MERGED_ATTEMPTS - 1:
                    raise Exception(
                        f"kmindex job {job_id}: could not read merged results "
                        f"{dataset_id}: {e}"
                    ) from e
                await asyncio.sleep(
                    delay * (1 + random.random() * KMINDEX_BACKOFF_JITTER)
                )
                delay *= 2
                continue
            try:
                shards = _split_merged(document)
            except ValueError as e:
                raise Exception(
                    f"kmindex job {job_id}: unreadable merged results {dataset_id}: {e}"
                ) from e
            if not shards:
                # kmindex keys every shard it searched, even ones with no hits,
                # so an empty document is a misread, not a query that matched
                # nothing.
                raise Exception(
                    f"kmindex job {job_id}: merged results {dataset_id} name no shards"
                )
            return shards
        raise AssertionError("unreachable")

    def _fetch_merged(self, dataset_id: str) -> object:
        """
        Download a merged results dataset to a temp file and parse it.

        Streamed to disk, so the download itself never joins its chunks into
        one buffer the way r.content would. json.load still reads the whole
        file in before parsing, so the raw bytes and the parsed result are both
        held at the peak; the collection path only ever held one member raw.
        """
        r = self.gi.make_get_request(
            f"{self.gi.url}/datasets/{dataset_id}/display",
            params={"preview": "false"},
            stream=True,
        )
        try:
            if r.status_code != 200:
                raise ShardFetchError(r.status_code, f"{dataset_id}: {r.text[:200]}")
            with tempfile.TemporaryFile() as body:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    body.write(chunk)
                # A stream cut short raises rather than ending cleanly when the
                # response says how long it is, so then a 200 with nothing in
                # it is the file itself. Without Content-Length or chunking, a
                # dropped connection reads as a clean end and json.load's
                # error retries it.
                framed = "content-length" in r.headers or "chunked" in (
                    r.headers.get("transfer-encoding", "").lower()
                )
                if body.tell() == 0 and framed:
                    raise EmptyMergedResults(dataset_id)
                body.seek(0)
                return json.load(body)
        finally:
            r.close()

    def _delete_dataset(self, dataset_id: str) -> None:
        """Mark a history dataset deleted, without purging it."""
        r = self.gi.make_delete_request(
            f"{self.gi.url}/datasets",
            payload={"datasets": [{"id": dataset_id, "src": "hda"}]},
        )
        if r.status_code != 200:
            raise Exception(f"HTTP {r.status_code}: {r.text[:200]}")
        # A dataset Galaxy refused still answers 200, listed under errors.
        errors = r.json().get("errors")
        if errors:
            raise Exception(f"{dataset_id}: {errors}")

    def _fetch_collection(self, collection_id: str) -> List[Optional[dict]]:
        """
        Download a collection's zip to a temp file and parse each member.

        @param collection_id: the HDCA.
        @returns: one parsed shard per member, None for a member that isn't
            valid JSON (counted as a failed shard, as a failed download is).
        """
        r = self.gi.make_get_request(
            f"{self.gi.url}/dataset_collections/{collection_id}/download",
            stream=True,
        )
        try:
            if r.status_code != 200:
                raise ShardFetchError(
                    r.status_code, f"collection {collection_id}: {r.text[:200]}"
                )
            with tempfile.TemporaryFile() as archive:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    archive.write(chunk)
                archive.seek(0)
                shards: List[Optional[dict]] = []
                with zipfile.ZipFile(archive) as z:
                    for member in z.infolist():
                        # Shards are the .json members; anything else Galaxy
                        # adds to the archive would inflate the count and
                        # force the per-shard fallback for nothing.
                        if member.is_dir() or not member.filename.endswith(".json"):
                            continue
                        try:
                            shards.append(json.loads(z.read(member)))
                        except ValueError:
                            logger.warning(
                                f"collection {collection_id}: {member.filename} "
                                "is not valid JSON"
                            )
                            shards.append(None)
                return shards
        finally:
            r.close()

    async def _download_each_shard(
        self, job_id: str, status: GalaxyJobStatus
    ) -> List[Optional[dict]]:
        """
        One GET per shard, then a slower sweep for the ones that failed.

        @param job_id: the job, for logging.
        @param status: the job's status, carrying its outputs.
        @returns: one parsed shard per output, None where the download failed.
        """
        semaphore = asyncio.Semaphore(KMINDEX_MAX_CONCURRENT_DOWNLOADS)
        shards = list(
            await asyncio.gather(
                *(self._download_shard(o.dataset.id, semaphore) for o in status.outputs)
            )
        )

        # Second pass for stragglers. The rate limiter is bursty, so a handful
        # of shards can exhaust their budget while the rest sail through --
        # letting the pressure drop and retrying just those one at a time
        # recovers them without making every shard wait on a longer budget.
        stragglers = [i for i, shard in enumerate(shards) if shard is None]
        if stragglers:
            logger.info(
                f"kmindex job {job_id}: retrying {len(stragglers)} shards after "
                f"a {KMINDEX_RETRY_SWEEP_DELAY}s cooldown"
            )
            await asyncio.sleep(KMINDEX_RETRY_SWEEP_DELAY)
            single = asyncio.Semaphore(1)
            recovered = await asyncio.gather(
                *(
                    self._download_shard(status.outputs[i].dataset.id, single)
                    for i in stragglers
                )
            )
            for index, shard in zip(stragglers, recovered):
                shards[index] = shard

        return shards

    async def _aggregate_shards(
        self, job_id: str, status: Optional[GalaxyJobStatus] = None
    ) -> dict:
        """Download and merge every shard for a completed kmindex job.

        @param job_id: the job to merge.
        @param status: its status, when the caller just read it.
        """
        cache_key = self._agg_cache_key(job_id)

        if status is None:
            status = await self.get_job_status(job_id)
        if not status.is_complete:
            raise GalaxyJobNotComplete(
                f"Job {job_id} is not yet complete (state: {status.state})"
            )
        if not status.is_successful:
            raise GalaxyJobFailed(f"Job {job_id} failed with state: {status.state}")
        if not status.outputs:
            # A successful kmindex job always writes at least one shard, so no
            # outputs means we failed to read them rather than that the query
            # matched nothing. Refuse rather than cache an empty result.
            raise Exception(
                f"Job {job_id} reported success but exposed no output datasets"
            )

        # Read the job up front. Its parameters carry the submitted index
        # list, which attributes the shard keys, and the threshold the job ran
        # at, which is re-applied to the corrected scores; one fetch serves
        # both, so neither can end up thinking the parameters were readable
        # while the other did not. Taking it before the downloads keeps the
        # round trip off the span where both the full and the capped hit list
        # are alive. get_job_status already fetched the job dict, so on a cold
        # read it is handed over rather than fetched again.
        job = await self._job_dict(job_id, status.job)
        params = job.get("params") if isinstance(job, dict) else None
        params = params if isinstance(params, dict) else None
        submitted_indexes = _submitted_index_names(params)
        threshold = _submitted_threshold(params)
        # The query and parameters the export's footer carries, built from the
        # same job dict so the footer and the merge agree. Cached for a month,
        # so a re-aggregation or a copy's first read doesn't ask Galaxy again.
        footer = (
            await self._export_metadata(job_id, job)
            if self._exports_enabled()
            else None
        )

        merged_id = _merged_output_id(status.outputs)
        if merged_id:
            shards = await self._download_merged(job_id, merged_id)
        else:
            # A job from before the merged output: its shards are a collection.
            shards = await self._download_collection(job_id, status)
            if shards is None:
                shards = await self._download_each_shard(job_id, status)

        (
            hits,
            query_name,
            shards_with_hits,
            shards_failed,
            corrected_out,
        ) = await asyncio.to_thread(_merge_shard_hits, shards, threshold)

        if corrected_out:
            logger.info(
                f"kmindex job {job_id}: dropped {corrected_out} hits that fell "
                f"under the {threshold} threshold once their false-positive "
                "baseline was subtracted"
            )

        # Count before capping. The true match count is the number the caller
        # needs to judge the answer -- a 16S fragment matched 1,133,516
        # accessions against this 50,000 cap, and reporting only the cap
        # presents 4% of the result as the whole of it.
        total_matches = len(hits)

        # Summarize the whole match set before anything is thrown away. The
        # cap is a global score sort, so counting what survives it counts the
        # cap: on this job's real 1,133,516 hits the surviving 50,000 put
        # E. coli first at 70.2% and left Salmonella enterica -- the true
        # leader at 29.2% -- out of the top five entirely, with 947 of 10,927
        # organisms and 3,894 of 19,014 BioProjects still represented. Done
        # here, while the full list is the only one alive, so the peak is one
        # hit list rather than two plus a summary.
        cohort, cohort_error = await self._cohort_for(job_id, hits)

        # Where those runs came from, off the same list and in the same
        # window. Separate from the cohort's country facet because that one
        # lists a head of ten -- 42 countries rendered as ten bars on the
        # reference job -- and a choropleth needs all of them.
        geography, geography_error = await self._geography_for(job_id, hits)

        # Written from the same list, in the same window, for the same reason:
        # the capped list below has no metadata on it and is 4% of this one.
        export, export_error = await self._export_for(job_id, hits, footer)

        truncated = total_matches > KMINDEX_MAX_HITS
        capped = hits
        if truncated:
            logger.warning(
                f"kmindex job {job_id} returned {total_matches} hits; "
                f"capping at {KMINDEX_MAX_HITS}"
            )
            capped = hits[:KMINDEX_MAX_HITS]
        per_index = _summarize_indexes(hits, capped, submitted_indexes or [])
        hits = capped

        unattributed = next(
            (s for s in per_index if s["index"] == KMINDEX_UNATTRIBUTED), None
        )
        if unattributed:
            logger.warning(
                f"kmindex job {job_id}: {unattributed['hits_before_cap']} hits "
                "could not be attributed to a known index"
            )

        aggregate = {
            "cohort": cohort,
            # What was materialized, not what can be served: the file can be
            # swept or the volume reset while this entry still claims it, so
            # _page_kmindex checks the disk before advertising a download.
            "export": export,
            "geography": geography,
            "hits": hits,
            "per_index": per_index,
            "query_name": query_name,
            "shards_failed": shards_failed,
            "shards_searched": len(shards),
            "shards_with_hits": shards_with_hits,
            "total_matches": total_matches,
            "truncated": truncated,
        }

        # A dropped shard means missing accessions, and a hit count that looks
        # authoritative while being wrong is worse than a slow answer -- so the
        # missing shards are worth another attempt, but not on every request.
        # A search over every index is 2,869 downloads, and repeating all of
        # them for one lost shard serializes every other cold fetch behind the
        # lock while the reader waits. Keep the partial for an hour instead:
        # one re-aggregation per hour rather than one per request, a transient
        # failure still heals on its own, and the results page says how many
        # shards are missing while it stands. An unreadable index list is a
        # different case and still refuses the cache: hours of "(unattributed)"
        # parked beside a perfectly good hit list has no way to refresh itself.
        degraded = [
            (name, error)
            for name, error in (
                ("cohort query", cohort_error),
                ("geography query", geography_error),
                ("export materialization", export_error),
            )
            if error is not None
        ]
        # Whichever branch below logs is the aggregate's one event, so a broken
        # read's cause goes on it there too, not only in the last branch.
        cause = degraded[0][1] if degraded else None

        if shards_failed:
            ttl = CacheTTL.ONE_HOUR
            logger.error(
                f"kmindex job {job_id}: {shards_failed}/{len(shards)} shards "
                f"failed to download; returning a partial result cached for {ttl}s",
                exc_info=cause,
            )
            await self.cache.set(cache_key, aggregate, ttl)
        elif submitted_indexes is None:
            logger.error(
                f"kmindex job {job_id}: submitted index list unreadable; "
                "returning an unattributed breakdown uncached",
                exc_info=cause,
            )
        elif not submitted_indexes and total_matches:
            # Parsed, but empty: every shard key then attributes to nothing and
            # the breakdown is 100% "(unattributed)" -- the same unrefreshable
            # state as an unreadable list, so it gets the same refusal. Only a
            # hit list with something in it can land here; an empty one has
            # nothing to misattribute.
            logger.error(
                f"kmindex job {job_id}: submitted index list parsed as empty "
                f"but {total_matches} hits matched; returning an unattributed "
                "breakdown uncached",
                exc_info=cause,
            )
        else:
            # A failed cohort read deliberately does NOT veto the cache. Every
            # refusal above is about the hit list itself being wrong; the
            # cohort is an optional enrichment over a hit list that is correct,
            # and letting it block the cache inverts the cost. Re-aggregation
            # is 84-280 shard downloads and a merge slot, and the failure need
            # not be transient.
            #
            # The cause that produced this TTL -- a mirror on an older schema
            # reporting available and raising on every call, so every results
            # poll and every page click re-downloaded every shard -- no longer
            # reaches here: _initialize now checks the columns each capability
            # names, and a mirror that cannot answer is skipped rather than
            # attempted (see _mirror_can and _agg_cache_key). What is left is
            # the genuinely unpredictable: a corrupt page, a revoked handle, a
            # duckdb disagreement. A short TTL bounds the retry instead of
            # removing it -- one re-aggregation per hour rather than one per
            # request, and a transient failure still heals on its own. The
            # export is treated identically and for the same reason: it can
            # only be written while the full hit list is alive, so caching a
            # failed one for the full TTL means no download for that long.
            ttl = KMINDEX_AGG_TTL
            if degraded:
                ttl = CacheTTL.ONE_HOUR
                names = " and ".join(name for name, _error in degraded)
                # The cause goes on the event: as the warnings above alone it
                # only ever reached Sentry as a breadcrumb.
                logger.error(
                    f"kmindex job {job_id}: {names} failed; "
                    f"returning the hit list without, cached for {ttl}s so the "
                    "work is retried rather than repeated on every request",
                    exc_info=cause,
                )
            await self.cache.set(cache_key, aggregate, ttl)

        return aggregate

    async def _job_dict(
        self, job_id: str, job: Optional[dict] = None
    ) -> Optional[dict]:
        """
        The job's show_job dict, fetching it when the caller has none.

        GalaxyJobStatus drops the job dict on the way into the status cache, so
        a status read after the job completed -- which is every read the
        results page makes, since it polls status to completion first --
        arrives with none. One show_job here serves the index list, the
        threshold and the export's footer, which used to be read separately and
        disagree about whether the job's parameters were readable at all.

        The job's own echoed parameters rather than the tool's option list:
        building that form needs a history, and the history lookup's error path
        creates one per call, which would have a read-only results request
        writing to Galaxy. These are read-only, cannot be poisoned by an
        unrelated lookup failing, and answer for this job rather than for
        whatever the instance offers today.

        @param job_id: the job to read.
        @param job: the dict the caller already holds. Passing it avoids a
            show_job round trip per cold results request -- and with it a
            metadata call that has no retry budget, unlike the seven attempts
            plus straggler sweep every shard download gets, and whose failure
            used to discard the whole aggregation. None means "not carried", so
            fall back to fetching.
        @returns: the job dict, or None if it could not be read.
        """
        if isinstance(job, dict):
            return job
        try:
            job = await asyncio.to_thread(self.gi.jobs.show_job, job_id)
        except Exception as e:
            logger.warning(f"kmindex job {job_id}: could not read job parameters: {e}")
            return None
        return job if isinstance(job, dict) else None

    def _export_state(self, aggregate: dict, job_id: str) -> dict:
        """
        What the response may say about downloading this job's full match set.

        The aggregate is cached for KMINDEX_AGG_TTL; the file it describes is not.
        Retention sweeps it and a redeployed volume loses every export at once,
        so the cached record is a claim and the filesystem is the authority --
        an "available" with no file behind it is downgraded here rather than
        handed to the UI as a link that 404s. It costs one stat per page
        request, and that stat also supplies the size, so the UI can say how
        big the download is without a second round trip.

        A stat can only answer "is there a file, and how big" -- it does not
        open the parquet, so a file that exists but is corrupt still reports
        available and 404s on download. The write path cannot produce one, so
        that is external damage; the empty case is caught below because it is
        the one shape a stat can recognise.

        @param aggregate: the cached aggregate.
        @param job_id: the job being paged.
        @returns: status, size in bytes and row count, shaped for
            KmindexResults' export_ fields.
        """
        record = aggregate.get("export") or {}
        status = record.get("status", EXPORT_UNAVAILABLE)
        # An entry written by another version of this code is not worth a 500;
        # the honest reading of a status we don't recognise is "no download".
        if status not in (EXPORT_AVAILABLE, EXPORT_TOO_LARGE):
            status = EXPORT_UNAVAILABLE
        absent = {"bytes": None, "rows": None, "status": status}
        if status != EXPORT_AVAILABLE:
            return absent

        path = export_file_path(self.settings.KMINDEX_EXPORT_DIR, job_id)
        try:
            # is_file() as well as stat(): a directory would answer a size and
            # then fail the download.
            size = path.stat().st_size if path is not None and path.is_file() else None
        except OSError:
            size = None
        # A zero-byte file is the one unreadable state this stat can see. It
        # cannot be produced by the write path -- that renames into place and
        # unlinks a failed COPY -- so it means external damage, and offering two
        # download buttons over it would 404 both for as long as the aggregate
        # is cached.
        if size == 0:
            size = None
        if size is None:
            logger.info(
                f"kmindex job {job_id}: cached aggregate claims an export but "
                "no file is on disk; reporting no download"
            )
            return {**absent, "status": EXPORT_UNAVAILABLE}
        return {"bytes": size, "rows": record.get("rows"), "status": EXPORT_AVAILABLE}

    def _page_kmindex(
        self,
        aggregate: dict,
        job_id: str,
        limit: int,
        offset: int,
        ordering: Optional[List[int]] = None,
        sort: KmindexSort = "score",
        order: KmindexOrder = "desc",
        export_job_id: Optional[str] = None,
    ) -> KmindexResults:
        """Slice a cached aggregate into a page of results, in the given order.

        @param job_id: the job the caller asked for, which the page names.
        @param export_job_id: the job the export file was written under, when
            that's a job-cache original rather than job_id.
        """
        hits = aggregate["hits"]
        if ordering is None:
            page = hits[offset : offset + limit]
        else:
            page = [hits[i] for i in ordering[offset : offset + limit]]
        export = self._export_state(aggregate, export_job_id or job_id)
        return KmindexResults(
            job_id=job_id,
            query_name=aggregate.get("query_name"),
            # total_hits is what's pageable, so it stays post-cap; total_matches
            # carries the true count. Neither is defaulted: the cache key is
            # versioned, so an entry written before these keys existed reads as
            # a miss and is recomputed, rather than being filled in with the
            # post-cap count and rendered as "50,000 matched, none missing".
            total_hits=len(hits),
            total_matches=aggregate["total_matches"],
            shards_failed=aggregate.get("shards_failed", 0),
            shards_searched=aggregate.get("shards_searched", 0),
            shards_with_hits=aggregate.get("shards_with_hits", 0),
            truncated=aggregate.get("truncated", False),
            per_index=aggregate["per_index"],
            # Absent on an aggregate cached before cohorts existed, and on one
            # built while the mirror was unavailable. Absent is the honest
            # answer in both cases: there is no partial cohort to render.
            cohort=aggregate.get("cohort"),
            # Same posture, and the cache prefix went to v3 so a pre-geography
            # entry reads as a miss rather than as a cohort with no geography.
            geography=aggregate.get("geography"),
            export_bytes=export["bytes"],
            export_rows=export["rows"],
            export_status=export["status"],
            limit=limit,
            offset=offset,
            sort=sort,
            order=order,
            hits=[KmindexHit(**h) for h in page],
        )

    async def get_kmindex_queue(self) -> KmindexQueueStatus:
        """How many searches are waiting, and how long recent ones waited.

        Read as whoever this service is -- callers hand in the service account,
        whose jobs are the ones worth counting. Cached for a minute.
        """
        if not self.is_available():
            raise Exception("Galaxy service not available")

        key = self._index_cache_key(KMINDEX_QUEUE_PREFIX)
        cached = await self.cache.get(key)
        if cached:
            return KmindexQueueStatus(**cached)
        async with _QUEUE_READ_LOCK:
            cached = await self.cache.get(key)
            if cached:
                return KmindexQueueStatus(**cached)
            last_good_key = self._index_cache_key(KMINDEX_QUEUE_LAST_GOOD_PREFIX)
            cooldown_key = self._index_cache_key(KMINDEX_QUEUE_COOLDOWN_PREFIX)
            # A read that just failed isn't retried by every caller in turn --
            # each would wait out its own timeout behind the lock. The cooldown
            # keeps why, so the callers it turns away hear the same answer.
            failure = await self.cache.get(cooldown_key)
            if not failure:
                try:
                    status = await asyncio.wait_for(
                        self._read_kmindex_queue(), KMINDEX_QUEUE_READ_TIMEOUT
                    )
                except Exception as e:
                    if _read_not_answered(e):
                        failure = "outage"
                        logger.warning(
                            f"kmindex queue read unanswered: {outage_cause(e)}"
                        )
                    else:
                        failure = "error"
                        logger.error(f"kmindex queue read failed: {e}")
                    await self.cache.set(
                        cooldown_key, failure, KMINDEX_QUEUE_COOLDOWN_SECONDS
                    )
                else:
                    snapshot = status.model_dump()
                    await self.cache.set(key, snapshot, KMINDEX_QUEUE_TTL)
                    await self.cache.set(
                        last_good_key, snapshot, KMINDEX_QUEUE_LAST_GOOD_TTL
                    )
                    return status
            # Galaxy didn't answer. An older snapshot, with its as_of saying
            # how old, beats an error for something polled to show a person.
            last_good = await self.cache.get(last_good_key)
            if last_good:
                return KmindexQueueStatus(**last_good)
            if failure == "outage":
                raise GalaxyNotAnswering("Galaxy did not answer for the kmindex queue")
            raise Exception("Galaxy did not answer for the kmindex queue")

    async def _service_user_id(self) -> str:
        """The service account's Galaxy user id, so a listing is its jobs only.

        Raises rather than returning nothing: listing without a user_id would
        count every user's searches on an admin key, and a failed read here
        then takes the same path as any failed queue read -- a cooldown and
        the last good snapshot.

        @returns: the encoded id.
        @raises Exception: when this isn't the service account, or Galaxy
            didn't say who it is.
        """
        if self.credential is not None and self.credential.kind != "service":
            raise Exception("The kmindex queue is read as the service account")
        url = self.target.api_url
        if url in _SERVICE_USER_IDS:
            return _SERVICE_USER_IDS[url]
        user = await asyncio.to_thread(self.gi.users.get_current_user)
        user_id = user.get("id") if isinstance(user, dict) else None
        if not isinstance(user_id, str) or not user_id:
            raise Exception("Galaxy did not say which user the service key is")
        _SERVICE_USER_IDS[url] = user_id
        return user_id

    def _listed_kmindex_tool_ids(self) -> List[str]:
        """The pinned kmindex tool id, then the earlier ones still worth counting."""
        pinned = self.settings.GALAXY_KMINDEX_TOOL_ID
        return [pinned, *(t for t in KMINDEX_EARLIER_TOOL_IDS if t != pinned)]

    async def _read_kmindex_queue(self) -> KmindexQueueStatus:
        now = datetime.now(timezone.utc)
        tool_id = self._listed_kmindex_tool_ids()
        user_id = await self._service_user_id()
        # Unfinished jobs get a listing of their own. Galaxy lists newest
        # update first, and a queued job's update_time stops moving once it is
        # queued, so in one shared listing the longest waits are the first to
        # fall off the end.
        active = await asyncio.to_thread(
            self.gi.jobs.get_jobs,
            state=sorted(_KMINDEX_WAITING_STATES | {"running"}),
            tool_id=tool_id,
            user_id=user_id,
            limit=KMINDEX_QUEUE_LISTING_LIMIT,
        )
        waiting = [j for j in active if j.get("state") in _KMINDEX_WAITING_STATES]
        running = sum(1 for j in active if j.get("state") == "running")
        oldest = min(
            (
                created
                for created in (_galaxy_time(j["create_time"]) for j in waiting)
                if now - created <= KMINDEX_STUCK_AFTER
            ),
            default=None,
        )

        since = now - timedelta(minutes=KMINDEX_QUEUE_WINDOW_MINUTES)
        # date_range_min is a date, matched against update_time.
        recent = await asyncio.to_thread(
            self.gi.jobs.get_jobs,
            state=sorted(_KMINDEX_FINISHED_STATES),
            tool_id=tool_id,
            user_id=user_id,
            date_range_min=since.date().isoformat(),
            limit=KMINDEX_QUEUE_LISTING_LIMIT,
            order_by="update_time",
        )
        finished = [
            j
            for j in recent
            if j.get("state") in _KMINDEX_FINISHED_STATES
            and _galaxy_time(j["update_time"]) >= since
        ]
        finished.sort(key=lambda j: j["update_time"], reverse=True)

        timings = await self._job_timings(finished, KMINDEX_QUEUE_METRIC_READS)
        waits = [
            t["wait"]
            for t in (timings.get(j["id"]) for j in finished)
            if t and t.get("wait") is not None
        ]

        def minutes(seconds: Optional[float]) -> Optional[float]:
            return None if seconds is None else round(seconds / 60, 1)

        return KmindexQueueStatus(
            as_of=now.isoformat(timespec="seconds"),
            oldest_waiting_minutes=minutes(
                (now - oldest).total_seconds() if oldest else None
            ),
            recent_searches=len(waits),
            recent_wait_minutes=minutes(_percentile(waits, 0.5) if waits else None),
            recent_wait_p90_minutes=minutes(_percentile(waits, 0.9) if waits else None),
            running=running,
            waiting=len(waiting),
            window_minutes=KMINDEX_QUEUE_WINDOW_MINUTES,
        )

    async def _job_timings(self, jobs: List[dict], max_reads: int) -> Dict[str, dict]:
        """Each finished job's wait and run time, from cache or its metrics.

        Reads at most max_reads jobs' metrics from Galaxy, in list order, so a
        list sorted newest first fills in the newest. A failed read is left
        out and not cached, so the next build tries it again.
        @returns: job id -> {"wait", "run", "copy"}, for the jobs it has.
        """
        timings: Dict[str, dict] = {}
        missing: List[Tuple[dict, str]] = []
        for job in jobs:
            key = self.cache.make_key(
                KMINDEX_QUEUE_TIMING_PREFIX,
                {"job": job["id"], "url": self.target.api_url},
            )
            entry = await self.cache.get(key)
            if entry is None:
                missing.append((job, key))
            else:
                timings[job["id"]] = entry

        slots = asyncio.Semaphore(KMINDEX_QUEUE_METRIC_CONCURRENCY)

        async def read(job: dict, key: str) -> None:
            async with slots:
                try:
                    entry = await self._job_timing(job)
                except Exception as e:
                    logger.warning(
                        f"kmindex queue: no metrics for job {job['id']}: {e}"
                    )
                    return
            await self.cache.set(key, entry, CacheTTL.THIRTY_DAYS)
            timings[job["id"]] = entry

        await asyncio.gather(*(read(job, key) for job, key in missing[:max_reads]))
        return timings

    async def _job_timing(self, job: dict) -> dict:
        """A finished job's seconds waiting to start and running.

        A job-cache copy never queued or ran: Galaxy copies the original's
        metrics onto it, so its start lands before its own submit. It comes
        back as a copy with neither figure. A job that finished without a
        start time has neither too.

        The metrics are stamped by the compute node's clock and create_time by
        Galaxy's, so a node running behind can put a real job's start before
        its submit too. Galaxy only reuses finished jobs, so a copy's end is
        before its submit as well; a real job's end is after it, by its whole
        run.
        """
        metrics = await asyncio.to_thread(self.gi.jobs.get_metrics, job["id"])
        raw = {m.get("name"): m.get("raw_value") for m in metrics}
        if raw.get("start_epoch") is None:
            return {"copy": False, "run": None, "wait": None}
        start = float(raw["start_epoch"])
        created = _galaxy_time(job["create_time"]).timestamp()
        wait = start - created
        end = float(raw["end_epoch"]) if raw.get("end_epoch") is not None else None
        if wait < 0 and (end is None or end < created):
            return {"copy": True, "run": None, "wait": None}
        run = end - start if end is not None else None
        # A skewed clock that hides the wait means it was shorter than the skew.
        return {"copy": False, "run": run, "wait": max(wait, 0.0)}

    async def get_kmindex_queue_history(self, hours: int = 24) -> KmindexQueueHistory:
        """Every search submitted in the last `hours`, with how long it waited.

        Timestamps, durations and query sizes -- no job ids or query content --
        because the page that shows this is public, just unlisted. Cached for
        five minutes.
        """
        if not self.is_available():
            raise Exception("Galaxy service not available")
        hours = max(1, min(hours, KMINDEX_HISTORY_MAX_HOURS))
        key = self.cache.make_key(
            KMINDEX_HISTORY_PREFIX,
            {
                "hours": hours,
                "tool": self.settings.GALAXY_KMINDEX_TOOL_ID,
                "url": self.target.api_url,
            },
        )
        cached = await self.cache.get(key)
        if cached:
            return KmindexQueueHistory(**cached)
        async with _HISTORY_READ_LOCK:
            cached = await self.cache.get(key)
            if cached:
                return KmindexQueueHistory(**cached)
            try:
                history = await asyncio.wait_for(
                    self._read_kmindex_history(hours), KMINDEX_HISTORY_READ_TIMEOUT
                )
            except Exception as e:
                if _read_not_answered(e):
                    raise GalaxyNotAnswering(
                        "Galaxy did not answer for the kmindex history"
                    ) from e
                raise
            await self.cache.set(key, history.model_dump(), KMINDEX_HISTORY_TTL)
            return history

    async def _list_kmindex_jobs_since(
        self, since: datetime
    ) -> Tuple[List[dict], bool]:
        """The service account's kmindex jobs, back to the first one before `since`.

        Read newest first, a page at a time and one page after another. A
        search submitted mid-read pushes every row down one, which repeats a
        row on the next page but never skips one; pages read side by side
        could not promise that. It does lean on create_time being unique per
        job: Galaxy sorts on it alone, so two jobs sharing one across a page
        break could come back in either order.

        @returns: the jobs, each once, and whether the page ceiling cut the
            listing short of `since`.
        """
        user_id = await self._service_user_id()
        tool_id = self._listed_kmindex_tool_ids()

        async def read(offset: int, limit: int) -> List[dict]:
            return await asyncio.to_thread(
                self.gi.jobs.get_jobs,
                tool_id=tool_id,
                user_id=user_id,
                # A date, matched against update_time. A job submitted in the
                # window was updated in it too, so this covers the window; it
                # also reaches back to midnight, which is why the loop stops
                # itself at the first job from before `since`.
                date_range_min=since.date().isoformat(),
                limit=limit,
                offset=offset,
                order_by="create_time",
            )

        jobs: Dict[str, dict] = {}
        for page in range(KMINDEX_HISTORY_MAX_PAGES):
            listed = await read(
                page * KMINDEX_HISTORY_PAGE_SIZE, KMINDEX_HISTORY_PAGE_SIZE
            )
            for job in listed:
                jobs[job["id"]] = job
            if len(listed) < KMINDEX_HISTORY_PAGE_SIZE or any(
                _galaxy_time(job["create_time"]) < since for job in listed
            ):
                return list(jobs.values()), False
        # Full pages to the ceiling only cut the window short if a job in it
        # lies past them; a listing that ends right there is complete.
        past = await read(KMINDEX_HISTORY_MAX_PAGES * KMINDEX_HISTORY_PAGE_SIZE, 1)
        cut = any(_galaxy_time(job["create_time"]) >= since for job in past)
        return list(jobs.values()), cut

    async def _read_kmindex_history(self, hours: int) -> KmindexQueueHistory:
        now = datetime.now(timezone.utc)
        since = now - timedelta(hours=hours)
        listed, truncated = await self._list_kmindex_jobs_since(since)
        jobs = sorted(
            (j for j in listed if _galaxy_time(j["create_time"]) >= since),
            key=lambda j: j["create_time"],
        )
        finished = [j for j in jobs if j.get("state") in _KMINDEX_FINISHED_STATES]
        timings = await self._job_timings(
            sorted(finished, key=lambda j: j["create_time"], reverse=True),
            KMINDEX_HISTORY_METRIC_READS,
        )

        def minutes(seconds: Optional[float]) -> Optional[float]:
            return None if seconds is None else round(seconds / 60, 1)

        sizes = await kmindex_submissions.query_bases_for(j["id"] for j in jobs)
        rows: List[KmindexQueueHistoryRow] = []
        for job in jobs:
            state = job.get("state", "")
            created = _galaxy_time(job["create_time"])
            wait = run = None
            cached = waiting = False
            if state in _KMINDEX_FINISHED_STATES:
                timing = timings.get(job["id"]) or {}
                cached = bool(timing.get("copy"))
                wait, run = timing.get("wait"), timing.get("run")
            elif state == "running":
                # Metrics only land when a job ends; Galaxy last touched a
                # running job when it started, which is close enough.
                wait = (_galaxy_time(job["update_time"]) - created).total_seconds()
            elif state in _KMINDEX_WAITING_STATES:
                waiting = True
                if now - created <= KMINDEX_STUCK_AFTER:
                    wait = (now - created).total_seconds()
            rows.append(
                KmindexQueueHistoryRow(
                    cached=cached,
                    run_minutes=minutes(run),
                    state=state,
                    still_waiting=waiting,
                    submitted=created.isoformat(timespec="seconds"),
                    wait_minutes=minutes(wait),
                    query_bases=sizes.get(job["id"]) if sizes else None,
                )
            )

        waits = [
            r.wait_minutes
            for r in rows
            if r.wait_minutes is not None and not r.still_waiting
        ]
        runs = [r.run_minutes for r in rows if r.run_minutes is not None]
        return KmindexQueueHistory(
            as_of=now.isoformat(timespec="seconds"),
            cache_hits=sum(1 for r in rows if r.cached),
            hours=hours,
            query_bases_total=(
                None
                if sizes is None
                else sum(r.query_bases for r in rows if r.query_bases is not None)
            ),
            rows=rows,
            run_p50_minutes=_percentile(runs, 0.5) if runs else None,
            searches=len(rows),
            truncated=truncated,
            wait_max_minutes=max(waits) if waits else None,
            wait_p50_minutes=_percentile(waits, 0.5) if waits else None,
            wait_p90_minutes=_percentile(waits, 0.9) if waits else None,
        )

    async def get_job_status(self, job_id: str) -> GalaxyJobStatus:
        """Get the current status of a Galaxy job using BioBLEND."""
        if not self.is_available():
            raise Exception("Galaxy service not available")

        # Check cache first
        cache_key = self.cache.make_key("galaxy:job_status", {"job_id": job_id})
        cached_status = await self.cache.get(cache_key)

        # A settled entry lives an hour; anything else was written with the
        # short live TTL, so finding it at all means it is fresh enough.
        if cached_status:
            return GalaxyJobStatus(**cached_status)

        try:
            # bioblend is synchronous, so every call goes through a thread --
            # this backend also serves the assistant and MCP, and blocking the
            # event loop on a Galaxy round-trip stalls all of them.
            job_data = await asyncio.to_thread(self.gi.jobs.show_job, job_id)
            # Debug, not info: every open search polls this every three
            # seconds, and the job dict carries the tool's parameters.
            logger.debug("Galaxy job %s full response: %s", job_id, job_data)

            state = job_data["state"]
            if state in TERMINAL_JOB_STATES and state != GalaxyJobState.OK:
                # stderr and exit_code only come in the full dict, which is too
                # heavy for every poll. A failed status is cached for an hour,
                # so this runs about once per failed job.
                try:
                    job_data = await asyncio.to_thread(
                        self.gi.jobs.show_job, job_id, full_details=True
                    )
                except Exception as e:
                    logger.warning("Full details for failed job %s: %s", job_id, e)
            status = GalaxyJobStatus(
                job_id=job_id,
                state=state,
                created_time=job_data["create_time"],
                updated_time=job_data["update_time"],
                is_complete=state in TERMINAL_JOB_STATES,
                is_successful=state == GalaxyJobState.OK,
                stdout=None,
                stderr=(job_data.get("stderr") or "")[-STDERR_TAIL:] or None,
                exit_code=job_data.get("exit_code"),
                copied_from_job_id=job_data.get("copied_from_job_id"),
                # Carried for in-process callers (see the field's comment);
                # excluded from both the response and the cached model_dump.
                job=job_data,
            )

            logger.debug(
                "Galaxy job %s state: %s, complete: %s, successful: %s",
                job_id,
                state,
                status.is_complete,
                status.is_successful,
            )

            if state == GalaxyJobState.PAUSED:
                await self._report_paused_job(job_id, job_data)

            # Only a successful job's outputs are ever read. Hand over the job
            # dict already fetched above rather than making _get_job_outputs
            # re-fetch it.
            if status.is_successful:
                status.outputs = await self._get_job_outputs(job_id, job_data)
                status.output_collection_id = _output_collection_id(job_data)
            if state in SETTLED_JOB_STATES:
                await self.cache.set(cache_key, status.model_dump(), CacheTTL.ONE_HOUR)
            else:
                await self.cache.set(
                    cache_key, status.model_dump(), LIVE_JOB_STATUS_TTL
                )

            return status

        except Exception as e:
            if isinstance(e, BioblendConnectionError) and is_missing_job_error(e):
                raise job_not_found(job_id, e) from e
            # Every open search polls this, so an outage would otherwise be a
            # Sentry event per poll; the routes answer it with a 503.
            if _read_not_answered(e):
                logger.warning(
                    "Galaxy isn't answering a job status read for %s: %s",
                    job_id,
                    outage_cause(e),
                )
            else:
                logger.error("BioBLEND error getting job status for %s: %s", job_id, e)
            raise Exception(f"Failed to get job status using BioBLEND: {str(e)}") from e

    async def _report_paused_job(self, job_id: str, job_data: dict) -> None:
        """Log an error, and so a Sentry issue, when a service-account job is paused."""
        # A user's own quota is theirs to manage; the service account's being
        # full fails every anonymous and partner search.
        if self.credential.kind != "service":
            return
        # Over quota, every job pauses at once and each is re-polled every few
        # seconds; once an hour is enough to say the account is stuck.
        if not await self.cache.claim("galaxy:paused_reported", CacheTTL.ONE_HOUR):
            return

        quota_percent = None
        try:
            user = await asyncio.to_thread(self.gi.users.get_current_user)
            quota_percent = user.get("quota_percent")
        except Exception as e:
            logger.warning(f"Could not read Galaxy quota for paused job {job_id}: {e}")

        logger.error(
            "Galaxy paused service-account job %s (tool %s, quota used %s%%, info %r)",
            job_id,
            job_data.get("tool_id"),
            quota_percent,
            job_data.get("info"),
        )

    async def get_job_results(self, job_id: str) -> GalaxyJobResult:
        """Get the complete results from a finished Galaxy job."""
        if not self.is_available():
            raise Exception("Galaxy service not available")

        # Check cache first
        cache_key = self.cache.make_key("galaxy:job_results", {"job_id": job_id})
        cached_results = await self.cache.get(cache_key)
        if cached_results:
            return GalaxyJobResult(**cached_results)

        try:
            # Get job status first
            status = await self.get_job_status(job_id)

            if not status.is_complete:
                raise GalaxyJobNotComplete(
                    f"Job {job_id} is not yet complete (state: {status.state})"
                )

            if not status.is_successful:
                raise GalaxyJobFailed(f"Job {job_id} failed with state: {status.state}")

            # Get output contents
            results = {}
            for output in status.outputs:
                try:
                    content = await self._get_dataset_content(output.dataset.id)
                    results[output.name] = content
                except Exception as e:
                    logger.warning(
                        f"Failed to get content for output {output.name}: {e}"
                    )
                    results[output.name] = f"Error retrieving content: {str(e)}"

            # Create result object
            result = GalaxyJobResult(
                job_id=job_id,
                status=status.state,
                outputs=status.outputs,
                results=results,
                created_time=status.created_time,
                completed_time=status.updated_time,
            )

            # Cache results for 24 hours
            await self.cache.set(cache_key, result.model_dump(), CacheTTL.ONE_DAY)
            return result

        except (GalaxyJobNotComplete, GalaxyJobFailed, GalaxyJobNotFound):
            # What the job did (or that there is no such job), not a failure
            # to ask; the wrapper below would
            # flatten both back into the "Failed to ..." message the API layer
            # used to have to guess at.
            raise
        except Exception as e:
            logger.error(f"Error getting job results: {e}")
            raise Exception(f"Failed to get job results: {str(e)}") from e

    async def _upload_tabular_data(
        self, data: str, filename: str, history_id: str
    ) -> str:
        """Upload tabular data to Galaxy using BioBLEND and return dataset ID."""
        try:
            # Use BioBLEND's paste_content method for uploading text data
            upload_result = await asyncio.to_thread(
                self.gi.tools.paste_content,
                content=data,
                history_id=history_id,
                file_name=filename,
                file_type="tabular",
            )

            logger.info(f"BioBLEND upload response: {upload_result}")

            # Get the output dataset ID from the outputs
            outputs = upload_result.get("outputs", [])
            if not outputs:
                raise Exception("No outputs returned from BioBLEND upload")

            dataset_id = outputs[0]["id"]
            logger.info(f"Uploaded data to dataset: {dataset_id} using BioBLEND")
            return dataset_id

        except Exception as e:
            logger.error(f"BioBLEND upload failed: {e}")
            raise Exception(f"Failed to upload data using BioBLEND: {str(e)}") from e

    async def _run_random_lines_tool(
        self, input_dataset_id: str, num_lines: int, history_id: str
    ) -> str:
        """Run the random lines tool using BioBLEND and return job ID."""
        try:
            tool_inputs = {
                "input": {"src": "hda", "id": input_dataset_id},
                "num_lines": str(num_lines),
                "seed_source|seed_source_selector": "no_seed",
            }

            # Use BioBLEND to run the tool
            tool_response = await asyncio.to_thread(
                self.gi.tools.run_tool,
                history_id=history_id,
                tool_id=self.settings.GALAXY_RANDOM_LINES_TOOL_ID,
                tool_inputs=tool_inputs,
            )

            logger.info(f"BioBLEND tool response: {tool_response}")

            # Get the job ID
            jobs = tool_response.get("jobs", [])
            if not jobs:
                raise Exception("No jobs returned from BioBLEND tool execution")

            job_id = jobs[0]["id"]
            logger.info(f"Started random lines tool with BioBLEND job ID: {job_id}")
            return job_id

        except Exception as e:
            logger.error(f"BioBLEND tool execution failed: {e}")
            raise Exception(
                f"Failed to run random lines tool using BioBLEND: {str(e)}"
            ) from e

    async def _get_job_outputs(
        self, job_id: str, job_details: Optional[dict] = None
    ) -> List[GalaxyJobOutput]:
        """
        Get output information for a job using BioBLEND.

        @param job_id: the job whose outputs to read.
        @param job_details: an already-fetched job dict. Callers that just
            fetched one pass it in; re-fetching is a second identical GET
            against a rate-limited Galaxy for a dict we already hold.
        @returns: one entry per output dataset.
        """
        try:
            if job_details is None:
                job_details = await asyncio.to_thread(self.gi.jobs.show_job, job_id)

            # Built from the job dict alone. A show_dataset per output was one
            # serial GET per shard -- thousands for an all-index search -- fired
            # on the poll that first sees the job finish. Galaxy 429'd partway
            # through, the status 500'd uncached, and the next poll restarted
            # the burst, so a finished job could never be read. Nothing reads
            # the extra fields; the id is all a shard download needs.
            return [
                GalaxyJobOutput(
                    id=output_data["id"],
                    name=output_name,
                    dataset=GalaxyDataset(id=output_data["id"], name=output_name),
                )
                for output_name, output_data in job_details.get("outputs", {}).items()
            ]

        except Exception as e:
            # Never degrade to an empty list here. A kmindex job's outputs ARE
            # its results, so "we couldn't read them" and "there weren't any"
            # are indistinguishable downstream -- and the caller would go on to
            # cache the empty set for a day as a complete, zero-hit answer.
            logger.error(f"BioBLEND error getting job outputs for {job_id}: {e}")
            raise Exception(f"Failed to get outputs for job {job_id}: {str(e)}") from e

    async def _get_dataset_content(self, dataset_id: str) -> str:
        """Get the actual content of a dataset using BioBLEND."""
        try:
            # Use BioBLEND to download dataset content
            content = await asyncio.to_thread(
                self.gi.datasets.download_dataset, dataset_id
            )
            if isinstance(content, bytes):
                return content.decode("utf-8")
            return str(content)

        except Exception as e:
            logger.error(f"BioBLEND error getting dataset content: {e}")
            return f"Error retrieving dataset content: {str(e)}"

    def _history_target(self, today: str) -> Tuple[str, object, int]:
        """The history jobs land in: its name, its lock's account, its TTL.

        @param today: the UTC date that names a service history, read once by
            the caller so the name and the day it's filed under agree.

        Service-account jobs go to a "BRC ANALYTICS JOBS - <UTC date>" history
        (or history_name's, if the service was built with one); a signed-in
        user's jobs go to a single "BRC Logan Search" history in their own
        account -- the bearer token scopes the lookup and create_history to
        that user.

        Service histories turn over daily because every search adds an upload
        and a collection of one dataset per index shard -- thousands for an
        all-index search -- so one history would grow without end.
        """
        if self.credential is not None and self.credential.kind == "user":
            return "BRC Logan Search", self.credential.user_sub, HISTORY_ID_TTL
        name = f"{self.history_name or 'BRC ANALYTICS JOBS'} - {today}"
        # Keyed by name too: two service histories on one account are separate
        # find-or-creates, and must not wait on each other.
        return name, ("service", name), SERVICE_HISTORY_ID_TTL

    def _history_cache_key(self, account: object, name: str) -> Optional[str]:
        """Where the resolved id is cached, or None when it must not be.

        A user credential without a sub can't be told apart from another one,
        so its history is looked up every time rather than risk handing one
        user's history id to another.
        """
        if account is None:
            return None
        return self.cache.make_key(
            HISTORY_ID_CACHE_PREFIX,
            {
                "account": list(account) if isinstance(account, tuple) else account,
                "name": name,
                "url": self.target.api_url,
            },
        )

    async def _get_or_create_shared_history(self) -> str:
        """Find or create the history jobs land in, from cache when possible.

        Raises rather than inventing a stand-in history: a failure here is
        before anything ran, so the submit is safe to retry, and a timestamped
        stray per failure only made the account's history list longer.
        """
        self._require_writable()
        today = _today()
        name, account, ttl = self._history_target(today)
        key = self._history_cache_key(account, name)
        self._history_key = key
        if isinstance(account, tuple):
            _forget_past_service_histories(today)
            _SERVICE_HISTORY_DAYS[account] = today
            if key:
                _SERVICE_HISTORY_DAYS[key] = today

        cached = await self._cached_history_id(key)
        if cached:
            return cached

        async with _HISTORY_LOCKS[account]:
            # Whoever held the lock may have just resolved it.
            cached = await self._cached_history_id(key)
            if cached:
                return cached

            try:
                history_id = await asyncio.to_thread(self._find_history, name)
                if history_id:
                    logger.info(f"Using existing shared history: {history_id} ({name})")
                else:
                    logger.info(f"Creating new shared history: {name}")
                    new_history = await asyncio.to_thread(
                        self.gi.histories.create_history, name=name
                    )
                    history_id = new_history["id"]
                    logger.info(f"Created shared history: {history_id} ({name})")
            except Exception as e:
                # An unlinked user's 401 has to travel intact to the
                # connect-prompt mapping, so this re-raises as is.
                logger.error(f"Error getting or creating shared history: {e}")
                raise

            if key:
                _HISTORY_IDS[key] = history_id
                await self.cache.set(key, history_id, ttl)
            return history_id

    async def _cached_history_id(self, key: Optional[str]) -> Optional[str]:
        """The cached id under key, from this process or else from Redis."""
        if not key:
            return None
        history_id = _HISTORY_IDS.get(key)
        if history_id:
            return history_id
        history_id = await self.cache.get(key)
        if history_id:
            _HISTORY_IDS[key] = history_id
        return history_id

    async def _forget_shared_history(self) -> None:
        """Drop the cached id, so the next resolve goes back to Galaxy."""
        key = self._history_key
        if not key:
            return
        _HISTORY_IDS.pop(key, None)
        await self.cache.delete(key)

    def _find_history(self, name: str) -> Optional[str]:
        """The id of this account's live history called name, if there is one.

        bioblend's get_histories(name=...) lists every history and filters
        client-side, which is the read that timed out; Galaxy's q/qv filter
        does it server-side. The name is re-checked here anyway, so a Galaxy
        that ignored the filter would be slow rather than wrong.
        """
        r = self.gi.make_get_request(
            f"{self.gi.url}/histories",
            params={
                "keys": "id,name,update_time",
                "q": ["name", "deleted"],
                "qv": [name, "False"],
            },
        )
        if r.status_code != 200:
            raise BioblendConnectionError(
                f"History lookup failed with status {r.status_code}",
                body=r.text,
                status_code=r.status_code,
            )
        matches = [h for h in r.json() if h.get("name") == name]
        if not matches:
            return None
        # Several only if someone made one by hand; the busiest is the one
        # jobs have been going to.
        return max(matches, key=lambda h: h.get("update_time") or "")["id"]
