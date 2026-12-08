"""Reading published HyphAeon MEME selection reports from the asset catalog.

Like BionymGraphStore, this reads a gene's newest published `hyphaeon-selection`
bundle (`hyphaeon-meme.json`) from its public Galaxy URL on the server (no
credentials, bounded byte read, overall timeout, verified against the
manifest's size and sha256) and caches the parsed report in a bounded LRU
cache keyed by bundle id. Keeping the read on the server avoids browser CORS
coupling and guarantees integrity before the UI renders site-level results.
"""

import hashlib
import json
import logging
import math
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
)

from app.models.assets import BundleManifest
from app.models.selection import (
    AssemblySelectionGene,
    HyphaeonDownloads,
    HyphaeonDrivingSpecies,
    HyphaeonSelectionReport,
    HyphaeonSelectionTiming,
    HyphaeonSite,
    HyphaeonSiteAttribution,
)
from app.services.asset_catalog import AssetCatalog
from app.services.asset_galaxy import AnonymousAccessError, AnonymousClient

logger = logging.getLogger(__name__)

HYPHAEON_PRODUCER = "hyphaeon-selection"
REPORT_JSON_ROLE = "selection-report"
REPORT_CSV_ROLE = "selection-table"
MSA_FASTA_ROLE = "codon-alignment"
ASSETS_PREFIX = "/api/v1/assets"

# Refuse a report larger than 16 MiB even if a manifest claims more; real
# HyphAeon MEME JSON for a ~2,700-codon gene is ~440 KiB.
MAX_REPORT_BYTES = 16 * 1024 * 1024
MAX_CACHED_REPORTS = 128
FETCH_TIMEOUT = 10.0
FAILURE_TTL = 60.0


class SelectionUnavailable(RuntimeError):
    """A published HyphAeon selection report couldn't be fetched or verified."""


class ReportFetcher(Protocol):
    """Reads a published report's bytes and confirms its size and sha256."""

    def fetch(self, url: str, size: int, sha256: str) -> bytes: ...


class GalaxyReportFetcher:
    """Downloads a published report anonymously from Galaxy and verifies its
    recorded size and sha256 before returning the bytes."""

    def __init__(
        self,
        timeout: float = FETCH_TIMEOUT,
        max_bytes: int = MAX_REPORT_BYTES,
    ):
        self._timeout = timeout
        self._max_bytes = max_bytes

    def fetch(self, url: str, size: int, sha256: str) -> bytes:
        if size > self._max_bytes:
            raise SelectionUnavailable(
                f"report size {size} exceeds limit {self._max_bytes}"
            )
        try:
            with AnonymousClient(timeout=self._timeout) as client:
                raw = client.read(url, max_bytes=size)
        except AnonymousAccessError as exc:
            raise SelectionUnavailable(str(exc)) from exc
        if len(raw) != size:
            raise SelectionUnavailable(f"downloaded {len(raw)} bytes, expected {size}")
        digest = hashlib.sha256(raw).hexdigest()
        if digest != sha256:
            raise SelectionUnavailable(
                f"sha256 mismatch: expected {sha256}, got {digest}"
            )
        return raw


class _RawModel(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


class _RawSite(_RawModel):
    site: StrictInt = Field(ge=1)
    hyphaeon_lrt: float = Field(ge=0.0)
    p_value: float = Field(ge=0.0, le=1.0)
    q_value: float = Field(ge=0.0, le=1.0)
    is_invariable: StrictBool


class _RawDrivingSpecies(_RawModel):
    taxon: str
    taxon_index: StrictInt = Field(ge=0)
    observed_codon: str
    observed_aa: str
    consensus_codon: str
    consensus_aa: str
    delta_lrt: float
    pct_signal_explained: float
    mean_patristic_depth: Optional[float] = None


class _RawSelectionTiming(_RawModel):
    evolutionary_epoch: str
    mode_of_adaptation: str
    weighted_patristic_depth: Optional[float] = None
    tree_depth_ratio: Optional[float] = None


class _RawSiteAttribution(_RawModel):
    site_0indexed: StrictInt = Field(ge=0)
    site_1indexed: StrictInt = Field(ge=1)
    predicted_lrt: float = Field(ge=0.0)
    consensus_codon: str
    consensus_aa: str
    num_mutated_taxa: StrictInt = Field(ge=0)
    driving_species: Optional[List[_RawDrivingSpecies]] = None
    when_selection_occurred: Optional[_RawSelectionTiming] = None


class _RawHyphaeonReport(_RawModel):
    taxa_count: StrictInt = Field(ge=0)
    codon_count: StrictInt = Field(ge=0)
    runtime_sec: Optional[float] = Field(default=None, ge=0.0)
    filter_enabled: StrictBool = False
    artifacts_masked: Optional[List[Dict[str, Any]]] = None
    attribution_enabled: StrictBool = False
    attributions: Optional[Dict[str, _RawSiteAttribution]] = None
    sites: List[_RawSite]


def _stable_url(bundle_id: str, filename: str) -> str:
    return f"{ASSETS_PREFIX}/files/bundles/{bundle_id}/{filename}"


def _downloads(manifest: BundleManifest) -> HyphaeonDownloads:
    json_file = next((f for f in manifest.files if f.role == REPORT_JSON_ROLE), None)
    if json_file is None:
        raise SelectionUnavailable(
            f"bundle {manifest.bundle_id} has no {REPORT_JSON_ROLE} file"
        )
    csv_file = next((f for f in manifest.files if f.role == REPORT_CSV_ROLE), None)
    msa_file = next((f for f in manifest.files if f.role == MSA_FASTA_ROLE), None)
    return HyphaeonDownloads(
        report_json=_stable_url(manifest.bundle_id, json_file.filename),
        report_csv=(
            _stable_url(manifest.bundle_id, csv_file.filename)
            if csv_file is not None
            else None
        ),
        msa_fasta=(
            _stable_url(manifest.bundle_id, msa_file.filename)
            if msa_file is not None
            else None
        ),
        ro_crate=_stable_url(manifest.bundle_id, manifest.ro_crate.filename),
    )


def _reject_nonfinite(constant: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {constant}")


def _finite(value: float, label: str) -> float:
    if isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"{label} must be finite, got {value!r}")
    return float(value)


def _optional_finite(value: Optional[float], label: str) -> Optional[float]:
    if value is None:
        return None
    return _finite(value, label)


def build_selection_report(
    manifest: BundleManifest, raw_bytes: bytes
) -> HyphaeonSelectionReport:
    """Validate raw HyphAeon MEME JSON bytes and combine them with manifest
    provenance into the API response model."""
    if manifest.subject.gene is None:
        raise SelectionUnavailable(f"bundle {manifest.bundle_id} has no gene subject")
    try:
        payload = json.loads(
            raw_bytes.decode("utf-8"), parse_constant=_reject_nonfinite
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid selection report JSON: {exc}") from exc
    parsed = _RawHyphaeonReport.model_validate(payload)
    if len(parsed.sites) != parsed.codon_count:
        raise ValueError(
            f"codon_count is {parsed.codon_count}, but sites has {len(parsed.sites)}"
        )
    sites = [
        HyphaeonSite(
            site=s.site,
            hyphaeon_lrt=_finite(s.hyphaeon_lrt, "hyphaeon_lrt"),
            p_value=_finite(s.p_value, "p_value"),
            q_value=_finite(s.q_value, "q_value"),
            is_invariable=s.is_invariable,
        )
        for s in parsed.sites
    ]
    attributions: Dict[str, HyphaeonSiteAttribution] = {}
    for key, attr in (parsed.attributions or {}).items():
        timing = None
        if attr.when_selection_occurred is not None:
            t = attr.when_selection_occurred
            timing = HyphaeonSelectionTiming(
                evolutionary_epoch=t.evolutionary_epoch,
                mode_of_adaptation=t.mode_of_adaptation,
                weighted_patristic_depth=_optional_finite(
                    t.weighted_patristic_depth, "weighted_patristic_depth"
                ),
                tree_depth_ratio=_optional_finite(
                    t.tree_depth_ratio, "tree_depth_ratio"
                ),
            )
        attributions[key] = HyphaeonSiteAttribution(
            site_0indexed=attr.site_0indexed,
            site_1indexed=attr.site_1indexed,
            predicted_lrt=_finite(attr.predicted_lrt, "predicted_lrt"),
            consensus_codon=attr.consensus_codon,
            consensus_aa=attr.consensus_aa,
            num_mutated_taxa=attr.num_mutated_taxa,
            driving_species=[
                HyphaeonDrivingSpecies(
                    taxon=sp.taxon,
                    taxon_index=sp.taxon_index,
                    observed_codon=sp.observed_codon,
                    observed_aa=sp.observed_aa,
                    consensus_codon=sp.consensus_codon,
                    consensus_aa=sp.consensus_aa,
                    delta_lrt=_finite(sp.delta_lrt, "delta_lrt"),
                    pct_signal_explained=_finite(
                        sp.pct_signal_explained, "pct_signal_explained"
                    ),
                    mean_patristic_depth=_optional_finite(
                        sp.mean_patristic_depth, "mean_patristic_depth"
                    ),
                )
                for sp in (attr.driving_species or [])
            ],
            when_selection_occurred=timing,
        )

    return HyphaeonSelectionReport(
        bundle_id=manifest.bundle_id,
        assembly=manifest.subject.assembly,
        locus_tag=manifest.subject.gene.locus_tag,
        gene_uid=manifest.subject.gene.gene_uid,
        published_at=manifest.published_at,
        producer_version=manifest.producer.version,
        properties=dict(manifest.properties or {}),
        taxa_count=parsed.taxa_count,
        codon_count=parsed.codon_count,
        runtime_sec=_optional_finite(parsed.runtime_sec, "runtime_sec"),
        filter_enabled=parsed.filter_enabled,
        artifacts_masked=list(parsed.artifacts_masked or []),
        attribution_enabled=parsed.attribution_enabled,
        attributions=attributions,
        sites=sites,
        downloads=_downloads(manifest),
    )


class HyphaeonReportStore:
    """Bounded LRU in-memory cache of published HyphAeon selection reports
    keyed by bundle id."""

    def __init__(
        self,
        catalog: AssetCatalog,
        fetcher: Optional[ReportFetcher] = None,
        producer: str = HYPHAEON_PRODUCER,
        failure_ttl: float = FAILURE_TTL,
        clock: Callable[[], float] = time.monotonic,
        max_cached: int = MAX_CACHED_REPORTS,
    ):
        self._catalog = catalog
        self._fetcher: ReportFetcher = fetcher or GalaxyReportFetcher()
        self._producer = producer
        self._failure_ttl = failure_ttl
        self._clock = clock
        self._max_cached = max(1, max_cached)
        self._built: "OrderedDict[str, HyphaeonSelectionReport]" = OrderedDict()
        self._cache_lock = threading.Lock()
        self._failed: Dict[str, Tuple[float, str]] = {}
        self._locks: Dict[str, threading.Lock] = {}
        self._locks_lock = threading.Lock()

    def _lock(self, bundle_id: str) -> threading.Lock:
        with self._locks_lock:
            return self._locks.setdefault(bundle_id, threading.Lock())

    def _get_cached(self, bundle: str) -> Optional[HyphaeonSelectionReport]:
        with self._cache_lock:
            report = self._built.get(bundle)
            if report is not None:
                self._built.move_to_end(bundle)
            return report

    def _put_cached(self, bundle: str, report: HyphaeonSelectionReport) -> None:
        with self._cache_lock:
            self._built[bundle] = report
            self._built.move_to_end(bundle)
            while len(self._built) > self._max_cached:
                self._built.popitem(last=False)

    def get_report(self, gene_uid: UUID) -> Optional[HyphaeonSelectionReport]:
        """The gene's newest published HyphAeon selection report, or None if
        no bundle exists for the gene.

        Raises:
            SelectionUnavailable: A bundle exists, but its report could not be
                fetched, verified, or parsed.
        """
        manifest = self._catalog.gene_latest(gene_uid, self._producer)
        if manifest is None:
            return None
        bundle = manifest.bundle_id
        cached = self._get_cached(bundle)
        if cached is not None:
            return cached
        with self._lock(bundle):
            cached = self._get_cached(bundle)
            if cached is not None:
                return cached
            failed = self._failed.get(bundle)
            if failed is not None and self._clock() - failed[0] < self._failure_ttl:
                raise SelectionUnavailable(failed[1])
            try:
                report = self._fetch_and_build(manifest)
            except (SelectionUnavailable, ValidationError, ValueError) as exc:
                reason = f"bundle {bundle}: {exc}"
                self._failed[bundle] = (self._clock(), reason)
                logger.error("HyphAeon selection report unavailable: %s", reason)
                raise SelectionUnavailable(reason) from exc
            self._failed.pop(bundle, None)
            self._put_cached(bundle, report)
            return report

    def _fetch_and_build(self, manifest: BundleManifest) -> HyphaeonSelectionReport:
        report_file = next(
            (f for f in manifest.files if f.role == REPORT_JSON_ROLE), None
        )
        if report_file is None:
            raise SelectionUnavailable(f"it has no {REPORT_JSON_ROLE} file")
        raw = self._fetcher.fetch(report_file.url, report_file.size, report_file.sha256)
        return build_selection_report(manifest, raw)

    def list_assembly_genes(self, accession: str) -> List[AssemblySelectionGene]:
        """Manifest-only summary of every gene of `accession` with a published
        HyphAeon selection bundle, ordered by highest max_lrt then locus_tag."""
        summaries: List[AssemblySelectionGene] = []
        for group in self._catalog.assembly_gene_groups(accession, self._producer):
            manifest = group.bundles[0]
            if manifest.subject.gene is None:
                continue
            try:
                downloads = _downloads(manifest)
            except SelectionUnavailable as exc:
                logger.warning("Skipping incomplete selection bundle: %s", exc)
                continue
            summaries.append(
                AssemblySelectionGene(
                    bundle_id=manifest.bundle_id,
                    assembly=manifest.subject.assembly,
                    locus_tag=manifest.subject.gene.locus_tag,
                    gene_uid=manifest.subject.gene.gene_uid,
                    published_at=manifest.published_at,
                    producer_version=manifest.producer.version,
                    properties=dict(manifest.properties or {}),
                    downloads=downloads,
                )
            )

        def _sort_key(gene: AssemblySelectionGene) -> Tuple[float, str]:
            raw_lrt = gene.properties.get("max_lrt")
            lrt = (
                float(raw_lrt)
                if isinstance(raw_lrt, (int, float)) and not isinstance(raw_lrt, bool)
                else 0.0
            )
            return (-lrt, gene.locus_tag)

        summaries.sort(key=_sort_key)
        return summaries
