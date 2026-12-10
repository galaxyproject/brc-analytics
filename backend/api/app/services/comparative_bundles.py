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
    ComparativeMemberNotFound,
    GalaxyTableFetcher,
    GeneOrthogroupHit,
    IndexedMemberGene,
    PanelComparativeIndex,
    TableFetcher,
    build_comparative_selection_report,
    build_panel_index,
    hydrate_member_gene,
    safe_name,
)
from app.services.remote_zip import (
    MAX_ENTRY_COMPRESSED_BYTES,
    MAX_ENTRY_UNCOMPRESSED_BYTES,
    RemoteZipEntryNotFound,
    RemoteZipError,
    RemoteZipIndex,
    RemoteZipReader,
    gunzip_bounded,
)

logger = logging.getLogger(__name__)

MAX_CACHED_INDEXES = 32
MAX_CACHED_REPORTS = 256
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
        return f"{next(iter(roots))}/"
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
        max_cached_reports: int = MAX_CACHED_REPORTS,
        failure_ttl: float = FAILURE_TTL,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._catalog = catalog
        self._table_fetcher: TableFetcher = table_fetcher or GalaxyTableFetcher()
        self._zip_reader: RemoteZipReader = zip_reader or RemoteZipReader()
        self._producer = producer
        self._max_cached_indexes = max(1, max_cached_indexes)
        self._max_cached_reports = max(1, max_cached_reports)
        self._failure_ttl = failure_ttl
        self._clock = clock

        self._indexes: "OrderedDict[str, PanelComparativeIndex]" = OrderedDict()
        self._index_cache_lock = threading.Lock()
        self._index_failed: Dict[str, Tuple[float, str]] = {}
        self._index_locks: Dict[str, threading.Lock] = {}
        self._index_locks_lock = threading.Lock()

        # Keyed by (bundle_id, orthogroup_id); stores the base orthogroup report
        # before overlaying request-specific focal gene / catalog flags / alternatives.
        self._reports: "OrderedDict[Tuple[str, str], HyphaeonSelectionReport]" = (
            OrderedDict()
        )
        self._report_cache_lock = threading.Lock()
        self._report_locks: Dict[Tuple[str, str], threading.Lock] = {}
        self._report_locks_lock = threading.Lock()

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

    def _index_lock(self, bundle_id: str) -> threading.Lock:
        with self._index_locks_lock:
            return self._index_locks.setdefault(bundle_id, threading.Lock())

    def _report_lock(self, key: Tuple[str, str]) -> threading.Lock:
        with self._report_locks_lock:
            return self._report_locks.setdefault(key, threading.Lock())

    def _get_cached_index(self, bundle_id: str) -> Optional[PanelComparativeIndex]:
        with self._index_cache_lock:
            idx = self._indexes.get(bundle_id)
            if idx is not None:
                self._indexes.move_to_end(bundle_id)
            return idx

    def _put_cached_index(self, bundle_id: str, index: PanelComparativeIndex) -> None:
        with self._index_cache_lock:
            self._indexes[bundle_id] = index
            self._indexes.move_to_end(bundle_id)
            while len(self._indexes) > self._max_cached_indexes:
                self._indexes.popitem(last=False)

    def _get_cached_report(
        self, key: Tuple[str, str]
    ) -> Optional[HyphaeonSelectionReport]:
        with self._report_cache_lock:
            report = self._reports.get(key)
            if report is not None:
                self._reports.move_to_end(key)
            return report

    def _put_cached_report(
        self, key: Tuple[str, str], report: HyphaeonSelectionReport
    ) -> None:
        with self._report_cache_lock:
            self._reports[key] = report
            self._reports.move_to_end(key)
            while len(self._reports) > self._max_cached_reports:
                self._reports.popitem(last=False)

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

    def _get_index(self, manifest: BundleManifest) -> PanelComparativeIndex:
        bundle_id = manifest.bundle_id
        cached = self._get_cached_index(bundle_id)
        if cached is not None:
            return cached
        with self._index_lock(bundle_id):
            cached = self._get_cached_index(bundle_id)
            if cached is not None:
                return cached
            failed = self._index_failed.get(bundle_id)
            if failed is not None and self._clock() - failed[0] < self._failure_ttl:
                raise ComparativeBundleUnavailable(failed[1])
            try:
                index = self._load_index(manifest)
            except ComparativeBundleUnavailable as exc:
                reason = f"bundle {bundle_id}: {exc}"
                self._index_failed[bundle_id] = (self._clock(), reason)
                logger.error("Comparative panel index unavailable: %s", reason)
                raise ComparativeBundleUnavailable(reason) from exc
            self._index_failed.pop(bundle_id, None)
            self._put_cached_index(bundle_id, index)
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

    def _load_base_report(
        self, manifest: BundleManifest, og_id: str
    ) -> Optional[HyphaeonSelectionReport]:
        """Fetch and cache the base orthogroup report for (bundle_id, og_id)."""
        index = self._get_index(manifest)
        og = index.by_og_id.get(og_id)
        if og is None:
            return None
        key = (manifest.bundle_id, og_id)
        cached = self._get_cached_report(key)
        if cached is not None:
            return cached
        with self._report_lock(key):
            cached = self._get_cached_report(key)
            if cached is not None:
                return cached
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
            except RemoteZipEntryNotFound:
                return None
            except RemoteZipError as exc:
                raise ComparativeBundleUnavailable(str(exc)) from exc
            msa_logical = _resolve_msa_member(zip_index, prefix, og_id)
            panel = manifest.subject.panel
            assert panel is not None
            report = build_comparative_selection_report(
                manifest,
                self._panel_title(panel.panel_id),
                og,
                json_bytes,
                report_member_path=logical_json,
                msa_member_path=msa_logical,
            )
            self._put_cached_report(key, report)
            return report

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
        base = self._load_base_report(manifest, og_id)
        if base is None:
            return None
        index = self._get_index(manifest)
        return self._overlay_request_context(base, index, gene_catalog=gene_catalog)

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
        """Resolve a gene's comparative selection report across all published
        panels, honoring optional `?panel=`, `?bundle_id=`, and `?orthogroup=`
        selectors and attaching `alternatives[]`."""
        manifests_to_scan: List[BundleManifest] = []
        seen_bundles: Set[str] = set()
        for pid in self._catalog.published_panel_ids():
            latest = self._catalog.panel_latest(pid, self._producer)
            if latest is not None and latest.bundle_id not in seen_bundles:
                manifests_to_scan.append(latest)
                seen_bundles.add(latest.bundle_id)

        explicit_bundle_manifest: Optional[BundleManifest] = None
        if bundle_id is not None:
            cand = self._catalog.bundle(bundle_id)
            if (
                cand is None
                or cand.subject.panel is None
                or cand.producer.id != self._producer
            ):
                return None
            if panel_id is not None and cand.subject.panel.panel_id != panel_id:
                return None
            explicit_bundle_manifest = cand
            if cand.bundle_id not in seen_bundles:
                manifests_to_scan.append(cand)
                seen_bundles.add(cand.bundle_id)

        matches: List[_CandidateMatch] = []
        failed_by_panel: Dict[str, str] = {}
        failed_by_bundle: Dict[str, str] = {}

        for manifest in manifests_to_scan:
            panel = manifest.subject.panel
            assert panel is not None
            try:
                index = self._get_index(manifest)
            except ComparativeBundleUnavailable as exc:
                failed_by_panel[panel.panel_id] = str(exc)
                failed_by_bundle[manifest.bundle_id] = str(exc)
                continue
            hits = index.gene_to_hits.get(target_gene_uid, ())
            if not hits:
                continue
            title = self._panel_title(panel.panel_id)
            rank = self._panel_rank(manifest)
            for hit in hits:
                matches.append(
                    _CandidateMatch(
                        manifest=manifest,
                        panel_id=panel.panel_id,
                        panel_title=title,
                        rank=rank,
                        hit=hit,
                    )
                )

        matches.sort(key=lambda m: m.sort_key())

        # Alternatives include every discovered panel analysis (plus any caller-
        # supplied single-gene alternatives) in deterministic precedence order.
        alternatives = [m.to_alternative() for m in matches]
        alternatives.extend(extra_alternatives)

        selected: Optional[_CandidateMatch] = None
        if explicit_bundle_manifest is not None:
            if explicit_bundle_manifest.bundle_id in failed_by_bundle:
                raise ComparativeBundleUnavailable(
                    failed_by_bundle[explicit_bundle_manifest.bundle_id]
                )
            bundle_matches = [
                m
                for m in matches
                if m.manifest.bundle_id == explicit_bundle_manifest.bundle_id
                and (orthogroup_id is None or m.hit.orthogroup_id == orthogroup_id)
            ]
            selected = bundle_matches[0] if bundle_matches else None
        elif panel_id is not None:
            if panel_id in failed_by_panel:
                raise ComparativeBundleUnavailable(failed_by_panel[panel_id])
            panel_matches = [
                m
                for m in matches
                if m.panel_id == panel_id
                and (orthogroup_id is None or m.hit.orthogroup_id == orthogroup_id)
            ]
            selected = panel_matches[0] if panel_matches else None
        elif orthogroup_id is not None:
            og_matches = [m for m in matches if m.hit.orthogroup_id == orthogroup_id]
            if not og_matches and failed_by_bundle:
                raise ComparativeBundleUnavailable(
                    next(iter(failed_by_bundle.values()))
                )
            selected = og_matches[0] if og_matches else None
        else:
            if matches:
                selected = matches[0]
            elif failed_by_bundle:
                raise ComparativeBundleUnavailable(
                    next(iter(failed_by_bundle.values()))
                )

        if selected is None:
            return None

        base = self._load_base_report(selected.manifest, selected.hit.orthogroup_id)
        if base is None:
            return None
        index = self._get_index(selected.manifest)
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
