"""Galaxy API integration models."""

from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Union
from uuid import UUID

from pydantic import BaseModel, Field, computed_field, field_validator

from app.services.logan_stats import ani_estimate


class GalaxyJobState(str, Enum):
    """Galaxy job states, as galaxy.schema.schema.JobState defines them."""

    NEW = "new"
    RESUBMITTED = "resubmitted"
    UPLOAD = "upload"
    WAITING = "waiting"
    QUEUED = "queued"
    RUNNING = "running"
    OK = "ok"
    ERROR = "error"
    FAILED = "failed"
    PAUSED = "paused"
    DELETING = "deleting"
    DELETED = "deleted"
    STOPPING = "stop"
    STOPPED = "stopped"
    SKIPPED = "skipped"
    # Only reported by older Galaxy releases.
    DELETED_NEW = "deleted_new"


# States a job will not leave without someone stepping in, so there is nothing
# left to poll for: Galaxy's Job.is_terminal, plus FAILED (set alongside
# erroring every output) and the older DELETED_NEW. PAUSED is here although a
# user can resume it -- nobody resumes an anonymous search, and polling one
# forever is the worse failure.
TERMINAL_JOB_STATES = frozenset(
    {
        GalaxyJobState.OK,
        GalaxyJobState.ERROR,
        GalaxyJobState.FAILED,
        GalaxyJobState.PAUSED,
        GalaxyJobState.DELETED,
        GalaxyJobState.DELETED_NEW,
        GalaxyJobState.STOPPED,
        GalaxyJobState.SKIPPED,
    }
)

# The subset that will not change at all -- Galaxy's Job.terminal_states -- and
# so is safe to answer from cache. A paused job can still be resumed.
SETTLED_JOB_STATES = frozenset(
    {
        GalaxyJobState.OK,
        GalaxyJobState.ERROR,
        GalaxyJobState.DELETED,
        GalaxyJobState.DELETED_NEW,
    }
)


class GalaxyJobSubmission(BaseModel):
    """Request model for submitting a job to Galaxy."""

    tabular_data: str = Field(..., description="Tabular data content (TSV format)")
    num_random_lines: int = Field(
        default=10, ge=1, le=1000, description="Number of random lines to select"
    )
    filename: Optional[str] = Field(
        default="input_data", description="Name for the uploaded file"
    )


MAX_QUERY_BASES = 5000

# The header given to a pasted sequence that has none. kmindex reports hits
# under it, so the results read it back as "no name" -- which is why it's
# something nobody would type, unlike "query".
UNNAMED_QUERY = "brc_unnamed_query"


def query_bases(sequence: str) -> int:
    """Bases in a FASTA query, not counting header lines or whitespace."""
    return sum(
        len(line.strip()) for line in sequence.splitlines() if not line.startswith(">")
    )


class KmindexSettings(BaseModel):
    """How to run a Logan/kmindex search, whatever it looks for."""

    indexes: List[str] = Field(
        ...,
        min_length=1,
        description=(
            "kmindex index names to search in one job, e.g. "
            "['METAGENOMIC_ENV', 'GENOMIC_BCT']"
        ),
    )
    # kmindex indexes s-mers and queries (s+z)-mers; z=6 is the tool default and
    # matches a standard k-mer query.
    zvalue: int = Field(default=6, ge=0, le=16, description="Z-value")
    # Range and default follow logan-search.org, which is authoritative for Logan.
    threshold: float = Field(
        default=0.5, ge=0.25, le=1.0, description="Minimum proportion of shared k-mers"
    )

    @field_validator("indexes")
    @classmethod
    def distinct_and_nonempty(cls, value: List[str]) -> List[str]:
        """
        Drop blanks and de-duplicate.

        Duplicates matter beyond tidiness: kmindex keys its output JSON by shard,
        so the same index twice would merge its hits into the ranked list twice.
        There is no upper bound: every registered index in one job is a supported
        query, and a shard the download path cannot fetch is reported on the
        results page rather than prevented here.
        """
        seen: List[str] = []
        for name in value:
            cleaned = name.strip()
            if cleaned and cleaned not in seen:
                seen.append(cleaned)

        if not seen:
            raise ValueError("Select at least one index")
        return seen


class KmindexSearch(KmindexSettings):
    """A Logan/kmindex search, ready to send to Galaxy or keep until it can be.

    Its sequence can be any length, for a gene's. One that a caller gives is a
    KmindexQuerySubmission, which caps it.
    """

    sequence: str = Field(..., description="Query sequence in FASTA format")
    filename: Optional[str] = Field(
        default="query", description="Name for the uploaded query file"
    )

    @field_validator("sequence")
    @classmethod
    def has_header(cls, value: str) -> str:
        """
        Give a bare pasted sequence a FASTA header.

        kmindex segfaults on a query with no header line, and API and MCP
        callers often send just the bases.
        """
        stripped = value.lstrip()
        if not stripped:
            return value
        if not stripped.startswith(">"):
            return f">{UNNAMED_QUERY}\n" + value
        # Galaxy gets the query stripped anyway; stripping here too means the
        # record and base-count checks below see an indented header as one.
        return stripped

    @field_validator("sequence")
    @classmethod
    def single_record(cls, value: str) -> str:
        """
        Reject multi-record FASTA.

        kmindex reports hits per query record, but the merged view collapses
        them into one ranked list -- so a two-record query silently returns
        both sets of accessions under the first record's name. Until the
        aggregate is keyed by query, one record per submission.
        """
        if sum(1 for line in value.splitlines() if line.startswith(">")) > 1:
            raise ValueError(
                "Submit one sequence per query; multi-record FASTA is not supported"
            )
        return value


class KmindexQuerySubmission(KmindexSearch):
    """Request model for a Logan/kmindex sequence search."""

    # max_length is a cheap guard on the raw payload so a multi-megabyte body
    # is rejected before it is parsed; within_base_limit below enforces
    # the real limit on base count.
    sequence: str = Field(
        ...,
        max_length=MAX_QUERY_BASES * 4,
        description="Query sequence in FASTA format",
    )

    @field_validator("sequence")
    @classmethod
    def within_base_limit(cls, value: str) -> str:
        """
        Cap the query at MAX_QUERY_BASES actual bases.

        The UI enforces the same ceiling, but the UI is not the only caller --
        without this the limit is advisory and a direct API request can hand
        an arbitrarily long query to a 96-core node.
        """
        bases = query_bases(value)
        if bases > MAX_QUERY_BASES:
            raise ValueError(f"Query is {bases} bases; the limit is {MAX_QUERY_BASES}")
        return value


class _NotifyEmail(BaseModel):
    """What a search from the web form may also ask for.

    Only the native submit routes take this. They split the address off before
    anything else sees the search, so the pending records, the fingerprint and
    the analytics all keep handling a plain KmindexSearch.
    """

    notify_email: Optional[str] = Field(
        default=None,
        max_length=254,
        description="Email the searcher when the search finishes (anonymous only)",
    )


class KmindexWebSubmission(KmindexQuerySubmission, _NotifyEmail):
    """A search from the web form for a sequence the reader gives."""


class KmindexGeneSubmission(KmindexSettings, _NotifyEmail):
    """A search from the web form for a gene, whose sequence we look up."""

    gene_uid: UUID


class SraRunMetadata(BaseModel):
    """Run metadata from the local SRA mirror, joined onto a search hit."""

    assay_type: Optional[str] = None
    bioproject: Optional[str] = None
    # Null on a mirror older than schema_version 5, which has no such column.
    biosample: Optional[str] = None
    country: Optional[str] = None
    instrument: Optional[str] = None
    library_layout: Optional[str] = None
    mbases: Optional[int] = None
    organism: Optional[str] = None
    platform: Optional[str] = None
    release_date: Optional[str] = None
    study: Optional[str] = None


# What the results listing can be sorted by. Score and accession are ordered in
# the service; the rest are answered by the SRA mirror, and fall back to score
# order when it cannot. The response echoes what was applied.
KmindexSort = Literal[
    "score", "accession", "organism", "platform", "country", "release_date"
]
KmindexOrder = Literal["asc", "desc"]


class KmindexHit(BaseModel):
    """A single SRA accession matched by a kmindex query."""

    accession: str = Field(..., description="SRA run accession, e.g. SRR13392923")
    score: float = Field(
        ...,
        description="Fraction of query k-mers shared, 0.0-1.0. For the 227 "
        "saturated samples Logan flags this is the raw kmindex ratio less the "
        "sample's false-positive baseline; see fp_correction",
    )
    shard: str = Field(..., description="Index shard the hit came from")
    fp_correction: Optional[float] = Field(
        default=None,
        description="False-positive baseline subtracted from the raw kmindex "
        "ratio to give score; absent when no correction applied. The raw "
        "ratio is score + fp_correction",
    )
    sra: Optional[SraRunMetadata] = Field(
        default=None,
        description="Mirror metadata, absent when the accession isn't mirrored",
    )

    @computed_field(  # type: ignore[prop-decorator]
        description="Mash Screen ANI estimate, score ** (1/31) to four places; "
        "null when the corrected score is negative"
    )
    @property
    def ani(self) -> Optional[float]:
        return ani_estimate(self.score)


class KmindexIndexSummary(BaseModel):
    """Per-index hit counts either side of the global cap."""

    hits_after_cap: int
    hits_before_cap: int
    index: str


class KmindexFacetValue(BaseModel):
    """One value of a cohort facet, with how many matched runs carry it."""

    count: int
    value: str


class KmindexFacet(BaseModel):
    """A facet computed over every matched run, not just the pageable ones."""

    name: str = Field(
        ...,
        description="assay_type | platform | librarylayout | instrument | "
        "country | release_year",
    )
    other: int = Field(
        ...,
        description="Matched runs whose value is real but outside the listed "
        "values -- the long tail, kept as a count so the parts still sum",
    )
    unknown: int = Field(
        ...,
        description="Matched runs with no usable value for this facet, "
        "including SRA's literal sentinels -- 'uncalculated' for country "
        "and 'unspecified' for instrument",
    )
    values: List[KmindexFacetValue]


class KmindexCohort(BaseModel):
    """
    Counts over the complete pre-cap hit set, joined against the SRA mirror.

    The paged hits are the top of a global score sort, so counting them
    describes the cap rather than the query: on a real 1,133,516-hit job the
    visible 50,000 put E. coli first at 70% and dropped Salmonella enterica --
    the actual leader at 29% -- out of the list entirely. These numbers are
    computed before the cap, so they answer for the whole match set.
    """

    bioprojects: int
    countries: int
    facets: List[KmindexFacet]
    in_mirror: int = Field(
        ...,
        description="Matched accessions the mirror knows about, of `total`; "
        "every count here is out of this, not out of `total`",
    )
    organisms: int
    studies: int
    top_organisms: List[KmindexFacetValue] = Field(
        default=[],
        description="Ten most frequent organisms. Not a facet: the tail is "
        "10,000 names long and the mirror carries no taxid on runs, so a "
        "taxonomic rollup is not free",
    )
    total: int = Field(..., description="Hits before the cap; equals total_matches")


class KmindexGeographyCountry(BaseModel):
    """One country the map can draw, with how many matched runs came from it."""

    count: int
    iso_a3: str = Field(..., description="ISO 3166-1 alpha-3")
    iso_n3: str = Field(
        ...,
        description="ISO 3166-1 numeric, zero-padded. This is what the "
        "choropleth joins on -- world-110m keys its features by numeric id, "
        "not by alpha-3, so joining on the code above would match nothing",
    )
    value: str = Field(
        ...,
        description="Canonical country name. Not the raw SRA string: several "
        "of those share one code (Gaza Strip and West Bank are both PSE) and "
        "the rollup is keyed by code",
    )


class KmindexGeographyLocation(BaseModel):
    """One coordinate the cohort was sampled at, and what was found there."""

    avg_score: Optional[float] = Field(
        None,
        description="Mean kmindex score over the runs at this point. Null "
        "only if none of them carried a score",
    )
    lat: float
    lon: float
    n: int = Field(..., description="Matched runs recorded at this point")


class KmindexGeography(BaseModel):
    """
    Where the complete pre-cap hit set was sampled from.

    Separate from the cohort's country facet, which lists a head of ten and
    rolls the rest into `other` -- that renders the reference job's 42
    countries as ten bars. This carries all of them.

    `countries`, `unmapped_countries` and `unknown` partition the matched runs
    and sum to `in_mirror`, so the map can be reconciled rather than trusted.
    That matters more here than anywhere else on the card: a cohort where
    geography is recorded for a fifth of the runs is the normal case, not the
    edge case, and a map that draws 42 countries without saying so is the
    defect this exists to fix.
    """

    countries: List[KmindexGeographyCountry] = Field(
        default=[],
        description="Every country in the match set that the committed "
        "boundary asset can draw, largest first. Not a top ten",
    )
    in_mirror: int = Field(
        ...,
        description="Matched accessions the mirror knows about; every count "
        "here is out of this, and equals the cohort's in_mirror",
    )
    recorded: int = Field(
        ..., description="Matched runs with a usable country, drawable or not"
    )
    unknown: int = Field(
        ...,
        description="Matched runs with no country recorded -- NULL, empty, or "
        "SRA's 'uncalculated' sentinel, folded together exactly as the "
        "cohort's country facet does so the two cannot disagree on screen",
    )
    unmapped_countries: List[KmindexFacetValue] = Field(
        default=[],
        description="Recorded countries the map cannot place, by raw SRA "
        "value. Two causes, deliberately not distinguished: the value is not "
        "a country (Borneo, the dissolved states), or it is one with no shape "
        "at 1:110m -- which is 65 of the mirror's 245 values, Hong Kong and "
        "Singapore included. Displayed, never silently dropped",
    )
    located: Optional[int] = Field(
        None,
        description="Matched runs carrying a usable coordinate. Reported "
        "against in_mirror on its own and never added to `recorded`: a run "
        "can have both, either or neither. Null when the mirror predates the "
        "coordinate columns, which is a fact about the file on the host",
    )
    locations: Optional[List[KmindexGeographyLocation]] = Field(
        None,
        description="Distinct sampling coordinates, largest first. Null on a "
        "mirror with no coordinates; an empty list means the cohort has none",
    )
    locations_precision: Optional[int] = Field(
        None,
        description="Decimal places the coordinates above were rounded to in "
        "order to fit, or null if they were left alone. 3 is about 110 m, 2 "
        "about 1.1 km, 1 about 11 km. Stated because rounding is a claim "
        "about resolution and hiding it is the same lie as hiding the "
        "unrecorded share",
    )
    locations_total: Optional[int] = Field(
        None,
        description="Distinct coordinates at that precision before the cap, "
        "so a reader can see how much of the map they are being shown",
    )
    locations_truncated: Optional[int] = Field(
        None,
        description="Matched runs at coordinates past the cap, i.e. drawn "
        "nowhere. Rounding merges points and keeps every run; this is the "
        "other kind of concession and the one that actually loses data",
    )


class KmindexResults(BaseModel):
    """Hits from a kmindex query, merged across every index shard."""

    job_id: str
    query_name: Optional[str] = None
    total_hits: int = Field(
        ..., description="Pageable hits, i.e. after the aggregation cap"
    )
    total_matches: int = Field(
        ...,
        description="Hits the query actually matched, before the aggregation "
        "cap; equals total_hits when not truncated",
    )
    shards_searched: int
    shards_with_hits: int
    shards_failed: int = Field(
        default=0,
        description="Shards whose output could not be fetched; >0 means the "
        "hit list is incomplete",
    )
    truncated: bool = Field(
        default=False,
        description="True when the merged hit list hit the aggregation cap",
    )
    per_index: List[KmindexIndexSummary] = Field(
        default=[],
        description="What each searched index contributed either side of the "
        "cap; the cap is one global score sort, so a small index searched "
        "alongside a large one keeps only a fraction of its hits",
    )
    cohort: Optional[KmindexCohort] = Field(
        default=None,
        description="Counts over every hit the query matched, before the cap. "
        "Absent when the mirror could not answer -- never partially filled, "
        "since the point of it is to be the trustworthy number",
    )
    geography: Optional[KmindexGeography] = Field(
        default=None,
        description="Where every matched run was sampled from, before the "
        "cap. Absent on the same terms as the cohort, and additionally when "
        "the deployed mirror predates the columns the query needs -- "
        "geography fails closed on its own so the rest of the mirror keeps "
        "serving",
    )
    export_bytes: Optional[int] = Field(
        default=None,
        description="Size of the downloadable export, which is the parquet "
        "download byte for byte; the TSV rendering is produced on request and "
        "is ~10x larger",
    )
    export_rows: Optional[int] = Field(
        default=None,
        description="Rows in that export -- every hit before the cap, so it "
        "equals total_matches rather than total_hits",
    )
    export_status: Literal["available", "too_large", "unavailable"] = Field(
        default="unavailable",
        description="Whether the full, mirror-enriched match set can be "
        "downloaded, and when it cannot, why: 'too_large' means the query "
        "matched more rows than are worth materializing, 'unavailable' that "
        "the mirror or export directory is unconfigured, that the write "
        "failed, or that the file has since been swept. 'available' is "
        "checked against the file on disk, not against the cached aggregate "
        "that claims it, so it is never set for a link that would 404",
    )
    limit: int
    offset: int
    sort: KmindexSort = Field(
        default="score",
        description="Column the hits on this page are ordered by -- what was "
        "applied, which is score when a metadata sort was requested but the "
        "mirror could not answer",
    )
    order: KmindexOrder = Field(default="desc", description="Direction of that sort")
    sra_mirror_available: bool = Field(
        default=False, description="Whether the SRA mirror was queryable"
    )
    sra_annotated: int = Field(
        default=0, description="Hits on this page found in the SRA mirror"
    )
    filtered: bool = Field(
        default=False,
        description="True when f.* filter parameters were applied. The page is "
        "then served from the export parquet, filtering the whole match set "
        "(not the capped listing): filtered_matches is how many rows the "
        "filter keeps, total_hits is that capped as the listing is, truncated "
        "says whether the cap bit, per_index is empty, and cohort/geography "
        "stay the unfiltered ones; the filtered pair is GET .../summary",
    )
    filtered_matches: Optional[int] = Field(
        default=None,
        description="Rows the filter keeps, before the cap; set only when "
        "filtered. The filtered export carries all of them",
    )
    hits: List[KmindexHit] = []


class KmindexSummary(BaseModel):
    """The cohort and geography of a filtered match set."""

    cohort: KmindexCohort = Field(
        ...,
        description="Headline counts apply every filter; each facet is counted "
        "with every filter except its own, so its parts sum to its own total "
        "rather than to in_mirror",
    )
    geography: KmindexGeography = Field(
        ..., description="Counted with every filter except country"
    )
    matched: int = Field(..., description="Rows of the match set the filter keeps")
    total_matches: int = Field(..., description="Rows of the whole match set")


class KmindexQueueStatus(BaseModel):
    """
    How backed up Logan searches are right now, from Galaxy's view.

    Covers searches on the BRC service account -- every partner search and
    anonymous site search, not ones signed-in users run as themselves. Galaxy
    can't see the rest of the cluster's queue, so this says how our own jobs
    are faring rather than predicting a start time.
    """

    waiting: int = Field(..., description="Searches submitted but not started")
    running: int
    oldest_waiting_minutes: Optional[float] = Field(
        None,
        description="How long the longest-waiting search has waited so far, "
        "leaving out searches that look stuck",
    )
    recent_wait_minutes: Optional[float] = Field(
        None,
        description="Median wait from submit to start, over searches that "
        "finished within window_minutes; None when there were none",
    )
    recent_wait_p90_minutes: Optional[float] = None
    recent_searches: int = Field(
        ..., description="Searches the recent figures are drawn from"
    )
    window_minutes: int
    as_of: str = Field(..., description="When Galaxy was read, UTC ISO 8601")


class KmindexQueueHistoryRow(BaseModel):
    """One search's timing and size. Deliberately no job id or query content."""

    submitted: str = Field(..., description="UTC ISO 8601")
    state: str
    cached: bool = Field(
        ..., description="Answered from Galaxy's job cache; never queued"
    )
    still_waiting: bool = Field(
        ...,
        description="Not started yet; wait_minutes is the wait so far, or "
        "None once the search looks stuck",
    )
    wait_minutes: Optional[float] = None
    run_minutes: Optional[float] = None
    query_bases: Optional[int] = Field(
        None,
        description="Bases in the query, across all its sequences; None when "
        "this server has no record of the search",
    )


class KmindexQueueHistory(BaseModel):
    """Searches submitted over the last `hours`, for the unlisted stats page."""

    as_of: str
    hours: int
    searches: int
    cache_hits: int
    wait_p50_minutes: Optional[float] = Field(
        None, description="Over searches that started, excluding cache hits"
    )
    wait_p90_minutes: Optional[float] = None
    wait_max_minutes: Optional[float] = None
    run_p50_minutes: Optional[float] = None
    truncated: bool = Field(
        ..., description="The listing hit its page ceiling, so older rows are missing"
    )
    query_bases_total: Optional[int] = Field(
        None,
        description="Sum of query_bases over the rows that have one; None when "
        "this server keeps no record of searches",
    )
    rows: List[KmindexQueueHistoryRow]


class GalaxyJobResponse(BaseModel):
    """Response model for job submission."""

    job_id: str = Field(..., description="Galaxy job ID for tracking")
    upload_dataset_id: Optional[str] = Field(
        default=None,
        description="ID of the uploaded dataset, for tools that upload one first",
    )
    status: str = Field(default="submitted", description="Initial job status")
    message: str = Field(default="Job submitted successfully")
    identity: Optional[str] = Field(
        default=None, description="Which credential ran the job: service or user"
    )


class KmindexSubmitQueued(BaseModel):
    """A search Galaxy accepted but hasn't made a job for yet (HTTP 202)."""

    identity: Optional[str] = Field(
        default=None, description="Which credential the search runs as"
    )
    message: str
    status: Literal["queued"] = "queued"
    tool_request_id: str = Field(
        ..., description="Poll /kmindex/requests/{id} for the job"
    )


class KmindexSubmitHeld(BaseModel):
    """A search kept because Galaxy wasn't answering (HTTP 202)."""

    hold_id: str = Field(..., description="Poll /kmindex/holds/{id} for it")
    message: str
    status: Literal["held"] = "held"


class KmindexHoldStatus(BaseModel):
    """Where a search kept through a Galaxy outage has got to."""

    hold_id: str
    job_id: Optional[str] = Field(
        default=None, description="Set once Galaxy has made the job"
    )
    status: Literal["held", "queued", "submitted", "failed", "expired"]
    tool_request_id: Optional[str] = Field(
        default=None, description="Set once Galaxy has the search"
    )


class KmindexToolRequestStatus(BaseModel):
    """Whether Galaxy has made the job for a queued search yet."""

    job_id: Optional[str] = Field(
        default=None, description="Set once Galaxy has made the job"
    )
    status: Literal["queued", "submitted"]
    tool_request_id: str


class GalaxyAccountStatus(BaseModel):
    """Whether the caller can run Galaxy jobs as themselves."""

    galaxy_login_url: Optional[str] = None
    galaxy_user_id: Optional[str] = None
    galaxy_username: Optional[str] = None
    identity: str = Field(..., description="none, service, or user")
    linked: bool


class GalaxyDataset(BaseModel):
    """Model for Galaxy dataset information."""

    id: str
    name: str
    # Only filled where a caller has a dataset record to hand; a job's output
    # list carries ids and names, and fetching a record per output is what
    # rate-limited kmindex status reads.
    state: Optional[str] = None
    file_ext: Optional[str] = None
    file_size: Optional[int] = None
    created_time: Optional[str] = None
    updated_time: Optional[str] = None


class GalaxyJobOutput(BaseModel):
    """Model for Galaxy job output information."""

    id: str
    name: str
    dataset: GalaxyDataset


class GalaxyJobDetails(BaseModel):
    """Detailed information about a Galaxy job."""

    id: str
    tool_id: str
    state: GalaxyJobState
    created_time: str
    updated_time: str
    outputs: List[GalaxyJobOutput] = []
    inputs: Dict[str, Any] = {}
    stdout: Optional[str] = None
    stderr: Optional[str] = None
    exit_code: Optional[int] = None


class GalaxyJobStatus(BaseModel):
    """Status response for a Galaxy job."""

    job_id: str
    # A Galaxy newer than the enum can report a state it doesn't list, and that
    # should read as "not finished yet" rather than fail every status poll.
    state: Union[GalaxyJobState, str] = Field(union_mode="left_to_right")
    created_time: str
    updated_time: str
    is_complete: bool = Field(
        default=False, description="Whether the job has finished (success or failure)"
    )
    is_successful: bool = Field(
        default=False, description="Whether the job completed successfully"
    )
    outputs: List[GalaxyJobOutput] = []
    # The collection the outputs belong to, when the tool writes one: kmindex
    # before 0.7.1 (or with merge off) does, and downloading it as one archive
    # is one request instead of one per shard. Still read for those older jobs.
    output_collection_id: Optional[str] = None
    stdout: Optional[str] = None
    stderr: Optional[str] = None
    exit_code: Optional[int] = None
    # Set when Galaxy answered the request from its job cache: this job is a
    # copy of that one and shares its outputs.
    copied_from_job_id: Optional[str] = None
    # The show_job dict this status was built from, carried in-process so
    # callers that need its params, inputs or tool don't have to re-fetch it.
    # excluded, so it reaches neither the HTTP response (this is a public
    # response_model) nor the status cache, which is written via model_dump().
    # A reader therefore has to treat None as "not carried here", not as
    # "Galaxy had nothing to say about this job".
    # Deliberately Any rather than Dict: every consumer already opens with an
    # isinstance check, and validating the shape here would turn a job dict
    # Galaxy shaped unexpectedly from inert into a 500 on every job endpoint,
    # not just on index attribution.
    job: Optional[Any] = Field(default=None, exclude=True)


class GalaxyJobResult(BaseModel):
    """Final results from a completed Galaxy job."""

    job_id: str
    status: GalaxyJobState
    outputs: List[GalaxyJobOutput]
    results: Dict[str, str] = Field(
        default_factory=dict, description="Output dataset contents"
    )
    processing_time: Optional[str] = None
    created_time: str
    completed_time: Optional[str] = None


class GalaxyAPIError(BaseModel):
    """Model for Galaxy API errors."""

    error: str
    message: str
    status_code: int
    job_id: Optional[str] = None


# Internal Galaxy API request/response models (for service layer)


class GalaxyUploadRequest(BaseModel):
    """Internal model for Galaxy upload tool request."""

    tool_id: str
    history_id: str
    inputs: Dict[str, Any]


class GalaxyToolRequest(BaseModel):
    """Internal model for Galaxy tool execution request."""

    tool_id: str
    history_id: str
    inputs: Dict[str, Any]


class GalaxyAPIResponse(BaseModel):
    """Generic Galaxy API response wrapper."""

    success: bool = True
    data: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    status_code: int = 200
