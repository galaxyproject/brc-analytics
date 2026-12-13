"""Serving comparative-genomics panel bundles (orthogroup tables, per-OG
selection reports, ZIP member downloads, and multi-panel gene selection).

Tables (`gene-selection-table` and `ortholog-table`) are warmed into memory in
a background thread at startup (isolated per panel so one failing panel never
takes down another) and cached by immutable `bundle_id`. Per-orthogroup drawer
payloads (`genes/{og}.json.gz`) and MSAs (`msa/{og}.fa`) are read on demand
from the panel's published `.zip` archive via `RemoteZipReader` HTTP Range
requests without downloading the full archive.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Protocol, Set, Tuple
from uuid import UUID

from app.models.asset_manifests import BundleFile, BundleManifest
from app.models.asset_primitives import PanelRank
from app.models.selection import (
    HyphaeonSelectionReport,
    PanelOrthogroupsResponse,
    SelectionAlternative,
)
from app.services.asset_catalog import AssetCatalog
from app.services.comparative_tables import (
    COMPARATIVE_ARCHIVE_ROLE,
    COMPARATIVE_SELECTION_PRODUCER,
    GENE_SELECTION_TABLE_ROLE,
    MAX_DRAWER_COMPRESSED_BYTES,
    MAX_DRAWER_JSON_BYTES,
    ORTHOLOG_TABLE_ROLE,
    ComparativeBundleUnavailable,
    GalaxyTableFetcher,
    GeneOrthogroupHit,
    IndexedMemberGene,
    PanelComparativeIndex,
    TableFetcher,
    build_comparative_selection_report,
    build_panel_index,
    estimate_index_memory_bytes,
    estimate_report_memory_bytes,
    hydrate_member_gene,
    safe_name,
)
from app.services.compression import DecompressionError, gunzip_bounded
from app.services.remote_zip import (
    MAX_ENTRY_COMPRESSED_BYTES,
    MAX_ENTRY_UNCOMPRESSED_BYTES,
    RemoteZipEntryNotFound,
    RemoteZipError,
    RemoteZipIndex,
    RemoteZipReader,
)
from app.services.single_flight_cache import SingleFlightLruCache

logger = logging.getLogger(__name__)


class ComparativeMemberNotFound(KeyError):
    """The requested archive member or orthogroup does not exist in the bundle."""


MAX_CACHED_INDEXES = 32
MAX_CACHED_INDEX_BYTES = 256 * 1024 * 1024
MAX_GENE_LOOKUP_BUNDLES = 512
MAX_GENE_LOOKUP_BYTES = 256 * 1024 * 1024
MAX_CACHED_REPORTS = 256
MAX_CACHED_REPORT_BYTES = 256 * 1024 * 1024
MAX_REPORT_ENTRY_BYTES = 64 * 1024 * 1024
MAX_CONCURRENT_BUNDLE_LOADS = 16
FAILURE_TTL = 60.0

# Narrower taxonomic scopes take precedence when a gene belongs to multiple
# curated panels (e.g. a P. vivax strain panel before a Plasmodium genus panel).
_RANK_PRIORITY: Dict[Optional[PanelRank], int] = {
    "species": 0,
    "genus": 1,
    "clade": 2,
    "custom": 3,
    None: 4,
}

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_ALLOWED_MEMBER_PREFIXES = ("genes/", "msa/", "tables/")
_LOGICAL_MEMBER_DIRS = frozenset(p.rstrip("/") for p in _ALLOWED_MEMBER_PREFIXES)
_MSA_SUFFIXES = (".fa", ".fasta", ".fa.gz", ".fasta.gz")


class GeneExistenceChecker(Protocol):
    """Checks which gene UIDs are present in the gene snapshot."""

    def existing_gene_uids(self, gene_uids: Iterable[UUID]) -> Set[UUID]: ...


@dataclass(frozen=True)
class MemberDownload:
    """Verified bytes and response metadata for one proxied ZIP archive entry."""

    content: bytes
    media_type: str
    filename: str


@dataclass(frozen=True)
class _BundleGeneLookup:
    manifest: BundleManifest
    panel_id: str
    panel_title: str
    rank: Optional[PanelRank]
    gene_to_hits: Dict[UUID, Tuple[GeneOrthogroupHit, ...]]
    weight_bytes: int

    def matches(self, target_gene_uid: UUID) -> List["_CandidateMatch"]:
        hits = self.gene_to_hits.get(target_gene_uid, ())
        return [
            _CandidateMatch(
                manifest=self.manifest,
                panel_id=self.panel_id,
                panel_title=self.panel_title,
                rank=self.rank,
                hit=hit,
            )
            for hit in hits
        ]


@dataclass(frozen=True)
class _CandidateMatch:
    manifest: BundleManifest
    panel_id: str
    panel_title: str
    rank: Optional[PanelRank]
    hit: GeneOrthogroupHit

    def to_alternative(self) -> SelectionAlternative:
        return SelectionAlternative(
            panel_id=self.panel_id,
            panel_title=self.panel_title,
            rank=self.rank,
            orthogroup_id=self.hit.orthogroup_id,
            orthogroup_class=self.hit.orthogroup_class,
            bundle_id=self.manifest.bundle_id,
        )

    def sort_key(self) -> Tuple[int, str, str, str]:
        return (
            _RANK_PRIORITY.get(self.rank, 4),
            self.panel_id,
            self.hit.orthogroup_id,
            self.manifest.bundle_id,
        )


def _find_role(manifest: BundleManifest, role: str) -> Optional[BundleFile]:
    return next((f for f in manifest.files if f.role == role), None)


def _validate_logical_member_path(member_path: str) -> str:
    """Validate a caller-supplied archive-relative member path.

    Only explicit safe subpaths (`manifest.json`, `genes/...`, `msa/...`,
    `tables/...`) with clean filename segments are permitted.
    """
    if (
        not member_path
        or member_path.startswith("/")
        or "\\" in member_path
        or "\x00" in member_path
        or ".." in member_path
    ):
        raise ComparativeMemberNotFound("Invalid member path")
    parts = member_path.split("/")
    if any(not _SAFE_SEGMENT_RE.fullmatch(part) for part in parts):
        raise ComparativeMemberNotFound("Invalid member path")
    if member_path == "manifest.json":
        return member_path
    if len(parts) == 2 and member_path.startswith(_ALLOWED_MEMBER_PREFIXES):
        return member_path
    raise ComparativeMemberNotFound("Unsupported archive member path")


def _detect_archive_prefix(zip_index: RemoteZipIndex) -> str:
    """Discover the single top-level directory prefix inside a comparative ZIP.

    `hyphaeon_bundle.py` wraps entries under `{bundle_id}_{bundle_version}/`;
    flat archives without a wrapper directory are also supported.
    """
    if "manifest.json" in zip_index.entries:
        return ""
    manifest_prefixes = [
        name.removesuffix("manifest.json")
        for name in zip_index.entries
        if name.endswith("/manifest.json") and name.count("/") == 1
    ]
    if len(manifest_prefixes) == 1:
        return manifest_prefixes[0]
    roots = {name.split("/", 1)[0] for name in zip_index.entries if "/" in name}
    if len(roots) == 1 and all("/" in name for name in zip_index.entries):
        root = next(iter(roots))
        if root not in _LOGICAL_MEMBER_DIRS:
            return f"{root}/"
    return ""


def _media_type_for(filename: str) -> str:
    lower = filename.lower()
    if lower.endswith(".gz"):
        return "application/gzip"
    if lower.endswith(".json"):
        return "application/json"
    if lower.endswith(".tsv"):
        return "text/tab-separated-values; charset=utf-8"
    return "text/plain; charset=utf-8"


def _resolve_msa_member(
    zip_index: RemoteZipIndex, prefix: str, og_id: str
) -> Optional[str]:
    stem = safe_name(og_id)
    for suffix in _MSA_SUFFIXES:
        logical = f"msa/{stem}{suffix}"
        if f"{prefix}{logical}" in zip_index.entries:
            return logical
    return None


class ComparativeBundleStore:
    """Cached table indexes, Range-backed ZIP reads, and multi-panel gene
    selection serving for comparative panel bundles."""

    def __init__(
        self,
        catalog: AssetCatalog,
        *,
        table_fetcher: Optional[TableFetcher] = None,
        zip_reader: Optional[RemoteZipReader] = None,
        producer: str = COMPARATIVE_SELECTION_PRODUCER,
        max_cached_indexes: int = MAX_CACHED_INDEXES,
        max_cached_index_bytes: int = MAX_CACHED_INDEX_BYTES,
        max_cached_reports: int = MAX_CACHED_REPORTS,
        max_cached_report_bytes: int = MAX_CACHED_REPORT_BYTES,
        max_report_entry_bytes: int = MAX_REPORT_ENTRY_BYTES,
        max_concurrent_loads: int = MAX_CONCURRENT_BUNDLE_LOADS,
        failure_ttl: float = FAILURE_TTL,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._catalog = catalog
        self._table_fetcher: TableFetcher = table_fetcher or GalaxyTableFetcher()
        self._zip_reader: RemoteZipReader = zip_reader or RemoteZipReader()
        self._producer = producer

        self._index_cache: SingleFlightLruCache[
            str, PanelComparativeIndex, ComparativeBundleUnavailable
        ] = SingleFlightLruCache(
            max_entries=max_cached_indexes,
            max_bytes=max_cached_index_bytes,
            max_concurrent_loads=max_concurrent_loads,
            error_cls=ComparativeBundleUnavailable,
            failure_ttl=failure_ttl,
            weigh=estimate_index_memory_bytes,
            clock=clock,
        )

        # Keyed by (bundle_id, orthogroup_id); stores the base orthogroup report
        # before overlaying request-specific focal gene / catalog flags / alternatives.
        self._report_cache: SingleFlightLruCache[
            Tuple[str, str], HyphaeonSelectionReport, ComparativeBundleUnavailable
        ] = SingleFlightLruCache(
            max_entries=max_cached_reports,
            max_bytes=max_cached_report_bytes,
            max_entry_bytes=max_report_entry_bytes,
            max_concurrent_loads=max_concurrent_loads,
            error_cls=ComparativeBundleUnavailable,
            failure_ttl=0.0,
            weigh=estimate_report_memory_bytes,
            clock=clock,
        )

        # Lightweight gene-to-OG lookup retained separately from full index tables
        # so multi-panel gene selection never thrashes the index LRU.
        self._gene_lookup_lock = threading.Lock()
        self._gene_lookup: "OrderedDict[str, _BundleGeneLookup]" = OrderedDict()
        self._gene_lookup_bytes = 0

        self._stop = threading.Event()
        self._warmer: Optional[threading.Thread] = None

    def start(self) -> None:
        """Warm published comparative panel table indexes off the boot path."""
        if self._warmer is not None:
            return
        self._warmer = threading.Thread(
            target=self._warm_all_panels,
            name="comparative-bundle-warmer",
            daemon=True,
        )
        self._warmer.start()

    def close(self) -> None:
        """Signal any in-progress background warm loop to stop."""
        self._stop.set()

    def _warm_all_panels(self) -> None:
        for panel_id in self._catalog.published_panel_ids():
            if self._stop.is_set():
                return
            manifest = self._catalog.panel_latest(panel_id, self._producer)
            if manifest is None:
                continue
            try:
                self._get_index(manifest)
                logger.info(
                    "Warmed comparative bundle index for panel %s (%s)",
                    panel_id,
                    manifest.bundle_id,
                )
            except ComparativeBundleUnavailable as exc:
                # Per-panel degradation: one unreachable panel never blocks others.
                logger.warning(
                    "Failed to warm comparative panel %s (%s): %s",
                    panel_id,
                    manifest.bundle_id,
                    exc,
                )

    def _panel_title(self, panel_id: str) -> str:
        definition = self._catalog.panel_definition(panel_id)
        return definition.title if definition is not None else panel_id

    def _panel_rank(self, manifest: BundleManifest) -> Optional[PanelRank]:
        panel = manifest.subject.panel
        if panel is None:
            return None
        definition = self._catalog.panel_definition(panel.panel_id)
        if definition is not None and definition.rank is not None:
            return definition.rank
        return panel.rank

    def _resolve_panel_bundle(
        self, panel_id: str, bundle_id: Optional[str] = None
    ) -> Optional[BundleManifest]:
        if bundle_id is not None:
            manifest = self._catalog.bundle(bundle_id)
            if (
                manifest is None
                or manifest.subject.panel is None
                or manifest.subject.panel.panel_id != panel_id
                or manifest.producer.id != self._producer
            ):
                return None
            return manifest
        return self._catalog.panel_latest(panel_id, self._producer)

    def _record_gene_lookup(
        self, manifest: BundleManifest, index: PanelComparativeIndex
    ) -> _BundleGeneLookup:
        panel = manifest.subject.panel
        assert panel is not None
        hit_count = sum(len(hits) for hits in index.gene_to_hits.values())
        weight = 1024 + hit_count * 256
        entry = _BundleGeneLookup(
            manifest=manifest,
            panel_id=panel.panel_id,
            panel_title=self._panel_title(panel.panel_id),
            rank=self._panel_rank(manifest),
            gene_to_hits=index.gene_to_hits,
            weight_bytes=weight,
        )
        with self._gene_lookup_lock:
            prev = self._gene_lookup.pop(manifest.bundle_id, None)
            if prev is not None:
                self._gene_lookup_bytes -= prev.weight_bytes
            if weight <= MAX_GENE_LOOKUP_BYTES:
                self._gene_lookup[manifest.bundle_id] = entry
                self._gene_lookup.move_to_end(manifest.bundle_id)
                self._gene_lookup_bytes += weight
                while (
                    len(self._gene_lookup) > MAX_GENE_LOOKUP_BUNDLES
                    or self._gene_lookup_bytes > MAX_GENE_LOOKUP_BYTES
                ):
                    _, evicted = self._gene_lookup.popitem(last=False)
                    self._gene_lookup_bytes -= evicted.weight_bytes
        return entry

    def _get_cached_lookup(self, bundle_id: str) -> Optional[_BundleGeneLookup]:
        with self._gene_lookup_lock:
            entry = self._gene_lookup.get(bundle_id)
            if entry is not None:
                self._gene_lookup.move_to_end(bundle_id)
            return entry

    def _get_index(self, manifest: BundleManifest) -> PanelComparativeIndex:
        index = self._index_cache.get_or_load(
            manifest.bundle_id,
            lambda: self._load_index(manifest),
            format_error=lambda key, exc: f"bundle {key}: {exc}",
            on_error=lambda reason: logger.error(
                "Comparative panel index unavailable: %s", reason
            ),
        )
        self._record_gene_lookup(manifest, index)
        return index

    def _load_index(self, manifest: BundleManifest) -> PanelComparativeIndex:
        sel_file = _find_role(manifest, GENE_SELECTION_TABLE_ROLE)
        if sel_file is None:
            raise ComparativeBundleUnavailable(
                f"bundle has no {GENE_SELECTION_TABLE_ROLE} file"
            )
        orth_file = _find_role(manifest, ORTHOLOG_TABLE_ROLE)
        if orth_file is None:
            raise ComparativeBundleUnavailable(
                f"bundle has no {ORTHOLOG_TABLE_ROLE} file"
            )
        sel_raw = self._table_fetcher.fetch(
            sel_file.url, sel_file.size, sel_file.sha256
        )
        orth_raw = self._table_fetcher.fetch(
            orth_file.url, orth_file.size, orth_file.sha256
        )
        return build_panel_index(
            manifest,
            sel_raw,
            sel_file.filename,
            orth_raw,
            orth_file.filename,
        )

    def _archive_file(self, manifest: BundleManifest) -> BundleFile:
        archive = _find_role(manifest, COMPARATIVE_ARCHIVE_ROLE)
        if archive is None:
            raise ComparativeBundleUnavailable(
                f"bundle {manifest.bundle_id} has no {COMPARATIVE_ARCHIVE_ROLE} file"
            )
        if archive.datatype != "zip" and not archive.filename.endswith(".zip"):
            raise ComparativeBundleUnavailable(
                f"bundle {manifest.bundle_id} comparative archive must be a .zip file"
            )
        return archive

    def list_orthogroups(
        self,
        panel_id: str,
        *,
        og_class: Optional[str] = None,
        q: Optional[str] = None,
        bundle_id: Optional[str] = None,
        offset: int = 0,
        limit: int = 50,
        gene_catalog: Optional[GeneExistenceChecker] = None,
    ) -> Optional[PanelOrthogroupsResponse]:
        """Paginated, filterable orthogroup summary table for one panel bundle."""
        manifest = self._resolve_panel_bundle(panel_id, bundle_id)
        if manifest is None:
            return None
        index = self._get_index(manifest)
        filtered = list(index.orthogroups)
        if og_class is not None:
            filtered = [og for og in filtered if og.orthogroup_class == og_class]
        if q is not None and q.strip():
            needle = q.strip().lower()
            filtered = [
                og
                for og in filtered
                if needle in og.orthogroup_id.lower()
                or (og.ref_gene_id is not None and needle in og.ref_gene_id.lower())
                or any(needle in m.locus_tag.lower() for m in og.members)
            ]
        total = len(filtered)
        page = filtered[offset : offset + limit]
        present_uids: Optional[Set[UUID]] = None
        if gene_catalog is not None and page:
            uids = [m.gene_uid for og in page for m in og.members]
            present_uids = gene_catalog.existing_gene_uids(uids)
        return PanelOrthogroupsResponse(
            panel_id=panel_id,
            panel_title=self._panel_title(panel_id),
            bundle_id=manifest.bundle_id,
            is_current_composition=self._catalog.is_current_composition(manifest),
            total=total,
            offset=offset,
            limit=limit,
            available_classes=list(index.available_classes),
            orthogroups=[og.to_summary(present_uids) for og in page],
        )

    def _load_base_report_with_index(
        self, manifest: BundleManifest, og_id: str
    ) -> Optional[Tuple[HyphaeonSelectionReport, PanelComparativeIndex]]:
        """Fetch and cache the base orthogroup report for (bundle_id, og_id),
        returning (report, index) so callers don't reload an evicted index."""
        index = self._get_index(manifest)
        og = index.by_og_id.get(og_id)
        if og is None:
            return None
        key = (manifest.bundle_id, og_id)

        def _fetch_report() -> HyphaeonSelectionReport:
            archive = self._archive_file(manifest)
            try:
                zip_index = self._zip_reader.get_index(
                    manifest.bundle_id, archive.url, archive.size
                )
            except RemoteZipError as exc:
                raise ComparativeBundleUnavailable(str(exc)) from exc
            prefix = _detect_archive_prefix(zip_index)
            logical_json = f"genes/{safe_name(og_id)}.json.gz"
            zip_member = f"{prefix}{logical_json}"
            try:
                gz_bytes = self._zip_reader.read_entry(
                    manifest.bundle_id,
                    archive.url,
                    archive.size,
                    zip_member,
                    max_compressed_bytes=MAX_DRAWER_COMPRESSED_BYTES,
                    max_uncompressed_bytes=MAX_DRAWER_COMPRESSED_BYTES,
                )
                json_bytes = gunzip_bounded(gz_bytes, MAX_DRAWER_JSON_BYTES)
            except RemoteZipEntryNotFound as exc:
                raise ComparativeMemberNotFound(str(exc)) from exc
            except DecompressionError as exc:
                raise ComparativeBundleUnavailable(str(exc)) from exc
            msa_logical = _resolve_msa_member(zip_index, prefix, og_id)
            panel = manifest.subject.panel
            assert panel is not None
            return build_comparative_selection_report(
                manifest,
                self._panel_title(panel.panel_id),
                og,
                json_bytes,
                report_member_path=logical_json,
                msa_member_path=msa_logical,
            )

        try:
            report = self._report_cache.get_or_load(key, _fetch_report)
        except ComparativeMemberNotFound:
            return None
        return report, index

    def _overlay_request_context(
        self,
        report: HyphaeonSelectionReport,
        index: PanelComparativeIndex,
        *,
        focal_member: Optional[IndexedMemberGene] = None,
        gene_catalog: Optional[GeneExistenceChecker] = None,
        alternatives: Iterable[SelectionAlternative] = (),
    ) -> HyphaeonSelectionReport:
        og = index.by_og_id.get(report.orthogroup_id or "")
        present_uids: Optional[Set[UUID]] = None
        if gene_catalog is not None and og is not None and og.members:
            present_uids = gene_catalog.existing_gene_uids(
                m.gene_uid for m in og.members
            )
        updates: Dict[str, object] = {
            "alternatives": list(alternatives),
        }
        if og is not None:
            updates["member_genes"] = [
                hydrate_member_gene(m, present_uids) for m in og.members
            ]
        if focal_member is not None:
            updates["assembly"] = focal_member.assembly
            updates["locus_tag"] = focal_member.locus_tag
            updates["gene_uid"] = focal_member.gene_uid
        return report.model_copy(update=updates)

    def get_orthogroup_selection(
        self,
        panel_id: str,
        og_id: str,
        *,
        bundle_id: Optional[str] = None,
        gene_catalog: Optional[GeneExistenceChecker] = None,
    ) -> Optional[HyphaeonSelectionReport]:
        """Per-orthogroup HyphAeon selection report pinned to one panel bundle."""
        manifest = self._resolve_panel_bundle(panel_id, bundle_id)
        if manifest is None:
            return None
        loaded = self._load_base_report_with_index(manifest, og_id)
        if loaded is None:
            return None
        base, index = loaded
        return self._overlay_request_context(base, index, gene_catalog=gene_catalog)

    def _latest_panel_manifests(self) -> List[BundleManifest]:
        manifests: List[BundleManifest] = []
        seen: Set[str] = set()
        for pid in self._catalog.published_panel_ids():
            latest = self._catalog.panel_latest(pid, self._producer)
            if latest is not None and latest.bundle_id not in seen:
                manifests.append(latest)
                seen.add(latest.bundle_id)
        return manifests

    def _get_or_load_lookup(self, manifest: BundleManifest) -> _BundleGeneLookup:
        lookup = self._get_cached_lookup(manifest.bundle_id)
        if lookup is not None:
            return lookup
        index = self._get_index(manifest)
        return self._record_gene_lookup(manifest, index)

    def _collect_cached_alternatives(
        self,
        target_gene_uid: UUID,
        pinned_lookup: Optional[_BundleGeneLookup],
    ) -> List[_CandidateMatch]:
        matches: List[_CandidateMatch] = []
        seen_bundles: Set[str] = set()
        for manifest in self._latest_panel_manifests():
            lookup = self._get_cached_lookup(manifest.bundle_id)
            if lookup is None:
                continue
            seen_bundles.add(manifest.bundle_id)
            matches.extend(lookup.matches(target_gene_uid))
        if (
            pinned_lookup is not None
            and pinned_lookup.manifest.bundle_id not in seen_bundles
        ):
            matches.extend(pinned_lookup.matches(target_gene_uid))
        matches.sort(key=lambda m: m.sort_key())
        return matches

    def _resolve_pinned_selector(
        self,
        target_gene_uid: UUID,
        *,
        panel_id: Optional[str],
        bundle_id: Optional[str],
        orthogroup_id: Optional[str],
    ) -> Optional[Tuple[_CandidateMatch, List[_CandidateMatch]]]:
        if bundle_id is not None:
            manifest = self._catalog.bundle(bundle_id)
            if (
                manifest is None
                or manifest.subject.panel is None
                or manifest.producer.id != self._producer
            ):
                return None
            if panel_id is not None and manifest.subject.panel.panel_id != panel_id:
                return None
        else:
            assert panel_id is not None
            manifest = self._catalog.panel_latest(panel_id, self._producer)
            if manifest is None:
                return None

        lookup = self._get_or_load_lookup(manifest)
        pinned_matches = [
            m
            for m in lookup.matches(target_gene_uid)
            if orthogroup_id is None or m.hit.orthogroup_id == orthogroup_id
        ]
        pinned_matches.sort(key=lambda m: m.sort_key())
        if not pinned_matches:
            return None
        alternatives = self._collect_cached_alternatives(target_gene_uid, lookup)
        return pinned_matches[0], alternatives

    def _resolve_unpinned_selector(
        self,
        target_gene_uid: UUID,
        *,
        orthogroup_id: Optional[str],
    ) -> Optional[Tuple[_CandidateMatch, List[_CandidateMatch]]]:
        matches: List[_CandidateMatch] = []
        failed: List[str] = []
        for manifest in self._latest_panel_manifests():
            try:
                lookup = self._get_or_load_lookup(manifest)
            except ComparativeBundleUnavailable as exc:
                failed.append(str(exc))
                continue
            matches.extend(lookup.matches(target_gene_uid))
        matches.sort(key=lambda m: m.sort_key())
        if orthogroup_id is not None:
            candidates = [m for m in matches if m.hit.orthogroup_id == orthogroup_id]
        else:
            candidates = matches
        if not candidates:
            if failed:
                raise ComparativeBundleUnavailable(failed[0])
            return None
        return candidates[0], matches

    def get_gene_selection(
        self,
        target_gene_uid: UUID,
        *,
        panel_id: Optional[str] = None,
        bundle_id: Optional[str] = None,
        orthogroup_id: Optional[str] = None,
        gene_catalog: Optional[GeneExistenceChecker] = None,
        extra_alternatives: Iterable[SelectionAlternative] = (),
    ) -> Optional[HyphaeonSelectionReport]:
        """Resolve a gene's comparative selection report across published
        panels, honoring optional `?panel=`, `?bundle_id=`, and `?orthogroup=`
        selectors and attaching `alternatives[]`."""
        if panel_id is not None or bundle_id is not None:
            resolved = self._resolve_pinned_selector(
                target_gene_uid,
                panel_id=panel_id,
                bundle_id=bundle_id,
                orthogroup_id=orthogroup_id,
            )
        else:
            resolved = self._resolve_unpinned_selector(
                target_gene_uid,
                orthogroup_id=orthogroup_id,
            )
        if resolved is None:
            return None
        selected, matches = resolved
        alternatives = [m.to_alternative() for m in matches]
        alternatives.extend(extra_alternatives)

        loaded = self._load_base_report_with_index(
            selected.manifest, selected.hit.orthogroup_id
        )
        if loaded is None:
            return None
        base, index = loaded
        return self._overlay_request_context(
            base,
            index,
            focal_member=selected.hit.member,
            gene_catalog=gene_catalog,
            alternatives=alternatives,
        )

    def get_bundle_member(
        self, bundle_id: str, member_path: str
    ) -> Optional[MemberDownload]:
        """Read and verify one bounded file from a comparative bundle's ZIP."""
        logical = _validate_logical_member_path(member_path)
        manifest = self._catalog.bundle(bundle_id)
        if manifest is None or manifest.subject.panel is None:
            return None
        archive = _find_role(manifest, COMPARATIVE_ARCHIVE_ROLE)
        if archive is None:
            return None
        if archive.datatype != "zip" and not archive.filename.endswith(".zip"):
            raise ComparativeBundleUnavailable(
                f"bundle {bundle_id} comparative archive must be a .zip file"
            )
        try:
            zip_index = self._zip_reader.get_index(bundle_id, archive.url, archive.size)
        except RemoteZipError as exc:
            raise ComparativeBundleUnavailable(str(exc)) from exc
        prefix = _detect_archive_prefix(zip_index)
        zip_member = f"{prefix}{logical}"
        try:
            content = self._zip_reader.read_entry(
                bundle_id,
                archive.url,
                archive.size,
                zip_member,
                max_compressed_bytes=MAX_ENTRY_COMPRESSED_BYTES,
                max_uncompressed_bytes=MAX_ENTRY_UNCOMPRESSED_BYTES,
            )
        except RemoteZipEntryNotFound as exc:
            raise ComparativeMemberNotFound(str(exc)) from exc
        except RemoteZipError as exc:
            raise ComparativeBundleUnavailable(str(exc)) from exc
        filename = logical.rsplit("/", 1)[-1]
        return MemberDownload(
            content=content,
            media_type=_media_type_for(filename),
            filename=filename,
        )
