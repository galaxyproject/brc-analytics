"""Table parsing, gene-to-orthogroup indexing, and drawer payload adaptation
for comparative-genomics panel bundles (selection_hyphaeon).

Reads the two top-level tabular datasets published alongside a panel's
comparative ZIP archive (`gene-selection-table` and `ortholog-table`) and
adapts per-orthogroup `genes/{og}.json.gz` drawer payloads into
`HyphaeonSelectionReport`.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from dataclasses import dataclass, fields
from typing import Any, Dict, Iterable, List, Optional, Protocol, Set, Tuple
from uuid import UUID

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
)

from app.models.asset_manifests import BundleManifest
from app.models.asset_primitives import (
    FiniteFloat,
    bundle_member_url,
    gene_uid,
    stable_file_url,
)
from app.models.selection import (
    HyphaeonDownloads,
    HyphaeonSelectionReport,
    HyphaeonSite,
    HyphaeonSiteAttribution,
    OrthogroupMemberGene,
    PanelOrthogroupSummary,
    SelectionAlternative,
)
from app.services.asset_galaxy import (
    DEFAULT_ANONYMOUS_FETCH_TIMEOUT,
    AnonymousAccessError,
    AnonymousClient,
)
from app.services.compression import DecompressionError, gunzip_bounded

COMPARATIVE_SELECTION_PRODUCER = "selection-hyphaeon"
COMPARATIVE_ARCHIVE_ROLE = "comparative-bundle"
GENE_SELECTION_TABLE_ROLE = "gene-selection-table"
ORTHOLOG_TABLE_ROLE = "ortholog-table"

# Resource ceilings for downloaded tables and per-OG drawer payloads.
MAX_TABLE_DOWNLOAD_BYTES = 64 * 1024 * 1024
MAX_TABLE_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_TSV_FIELD_BYTES = 1024 * 1024
MAX_INDEXED_ORTHOGROUPS = 100_000
MAX_DRAWER_COMPRESSED_BYTES = 8 * 1024 * 1024
MAX_DRAWER_JSON_BYTES = 16 * 1024 * 1024
MAX_DRAWER_SITES = 100_000
FETCH_TIMEOUT = DEFAULT_ANONYMOUS_FETCH_TIMEOUT

csv.field_size_limit(max(csv.field_size_limit(), MAX_TSV_FIELD_BYTES))

_GZIP_MAGIC = b"\x1f\x8b"
_CELL_SPLIT = re.compile(r"[,|]")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.\-]")
_LIFTOFF_COPY_RE = re.compile(r"^(.+)_(\d{1,2})$")
# Strip a trailing 1-2 digit isoform suffix (.1, .2) without breaking 2-dot
# kinetoplastid locus tags (e.g. Tb927.1.100, LmjF.01.0010) or non-numeric tags.
_ISOFORM_SUFFIX_RE = re.compile(r"^([^.]+(?:\.[^.]+){2,}|[^.]+)\.(\d{1,2})$")


class ComparativeBundleUnavailable(RuntimeError):
    """A comparative bundle's tables or archive couldn't be fetched or verified."""


class TableFetcher(Protocol):
    """Downloads a published table anonymously and verifies its size and sha256."""

    def fetch(self, url: str, size: int, sha256: str) -> bytes: ...


class GalaxyTableFetcher:
    """Downloads a published file anonymously from Galaxy and verifies its
    recorded size and sha256 before returning the bytes."""

    def __init__(
        self,
        timeout: float = FETCH_TIMEOUT,
        max_bytes: int = MAX_TABLE_DOWNLOAD_BYTES,
        transport: Optional[httpx.BaseTransport] = None,
    ):
        self._timeout = timeout
        self._max_bytes = max_bytes
        self._transport = transport

    def fetch(self, url: str, size: int, sha256: str) -> bytes:
        if size > self._max_bytes:
            raise ComparativeBundleUnavailable(
                f"table size {size} exceeds limit {self._max_bytes}"
            )
        try:
            with AnonymousClient(
                transport=self._transport, timeout=self._timeout
            ) as client:
                raw = client.read(url, max_bytes=size)
        except AnonymousAccessError as exc:
            raise ComparativeBundleUnavailable(str(exc)) from exc
        if len(raw) != size:
            raise ComparativeBundleUnavailable(
                f"downloaded {len(raw)} bytes, expected {size}"
            )
        digest = hashlib.sha256(raw).hexdigest()
        if digest != sha256:
            raise ComparativeBundleUnavailable(
                f"sha256 mismatch: expected {sha256}, got {digest}"
            )
        return raw


def safe_name(value: str) -> str:
    """Match group_cds_by_og.py / hyphaeon_bundle.py safe archive filenames."""
    return _SAFE_NAME_RE.sub("_", value)


def normalize_gene_id(raw_id: str) -> str:
    """Collapse a Liftoff extra-copy suffix (g_2 -> g) like hyphaeon_bundle."""
    match = _LIFTOFF_COPY_RE.match(raw_id)
    if match and not match.group(1).endswith("_"):
        return match.group(1)
    return raw_id


def base_gene_id(raw_id: str) -> str:
    """Strip a trailing numeric isoform suffix (gene.1 -> gene)."""
    match = _ISOFORM_SUFFIX_RE.match(raw_id)
    return match.group(1) if match else raw_id


def normalize_locus_tag(raw_id: str) -> str:
    """Normalize an ortholog or selection table gene ID to a base locus tag."""
    return normalize_gene_id(base_gene_id(raw_id))


@dataclass(frozen=True, slots=True)
class IndexedMemberGene:
    """One member gene resolved from an ortholog table cell and panel snapshot."""

    assembly: str
    locus_tag: str
    gene_uid: UUID
    taxon: str


@dataclass(frozen=True, slots=True)
class IndexedOrthogroup:
    """One orthogroup row from gene_selection.tsv joined with ortholog members."""

    orthogroup_id: str
    orthogroup_class: Optional[str]
    ref_gene_id: Optional[str]
    chrom: Optional[str]
    start: Optional[int]
    end: Optional[int]
    strand: Optional[str]
    n_strains: Optional[int]
    max_copies: Optional[int]
    clique: Optional[float]
    density: Optional[float]
    codon_count: Optional[int]
    selected_sites_nominal05: int
    selected_sites_fdr10: int
    epistatic_sectors_count: int
    escape_hatch_codons_count: int
    mean_intrinsic_plasticity: Optional[float]
    primary_split_eigengap: Optional[float]
    dominant_epoch: Optional[str]
    members: Tuple[IndexedMemberGene, ...]

    def to_summary(
        self, present_uids: Optional[Set[UUID]] = None
    ) -> PanelOrthogroupSummary:
        scalar = {
            f.name: getattr(self, f.name) for f in fields(self) if f.name != "members"
        }
        return PanelOrthogroupSummary(
            **scalar,
            member_genes=[hydrate_member_gene(m, present_uids) for m in self.members],
        )


@dataclass(frozen=True)
class GeneOrthogroupHit:
    """One gene -> orthogroup membership inside a single panel bundle."""

    orthogroup_id: str
    orthogroup_class: Optional[str]
    member: IndexedMemberGene


@dataclass(frozen=True)
class PanelComparativeIndex:
    """In-memory index of one published comparative panel bundle."""

    bundle_id: str
    panel_id: str
    orthogroups: Tuple[IndexedOrthogroup, ...]
    by_og_id: Dict[str, IndexedOrthogroup]
    gene_to_hits: Dict[UUID, Tuple[GeneOrthogroupHit, ...]]
    available_classes: Tuple[str, ...]


def hydrate_member_gene(
    member: IndexedMemberGene, present_uids: Optional[Set[UUID]] = None
) -> OrthogroupMemberGene:
    return OrthogroupMemberGene(
        assembly=member.assembly,
        locus_tag=member.locus_tag,
        gene_uid=member.gene_uid,
        taxon=member.taxon,
        in_gene_catalog=(
            member.gene_uid in present_uids if present_uids is not None else False
        ),
    )


def _decode_table_text(
    raw: bytes, filename: str, max_uncompressed: int = MAX_TABLE_UNCOMPRESSED_BYTES
) -> str:
    data = raw
    if raw[:2] == _GZIP_MAGIC or filename.endswith(".gz"):
        try:
            data = gunzip_bounded(raw, max_uncompressed)
        except DecompressionError as exc:
            raise ComparativeBundleUnavailable(
                f"invalid gzip table {filename}: {exc}"
            ) from exc
    elif len(raw) > max_uncompressed:
        raise ComparativeBundleUnavailable(
            f"table {filename} size {len(raw)} exceeds limit {max_uncompressed}"
        )
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ComparativeBundleUnavailable(
            f"table {filename} is not valid UTF-8: {exc}"
        ) from exc


def _opt_str(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped and stripped != "-" else None


def _opt_int(value: Optional[str], field: str) -> Optional[int]:
    text = _opt_str(value)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            parsed = float(text)
        except ValueError as exc:
            raise ComparativeBundleUnavailable(
                f"invalid integer for {field}: {text!r}"
            ) from exc
        if not math.isfinite(parsed) or not parsed.is_integer():
            raise ComparativeBundleUnavailable(
                f"invalid integer for {field}: {text!r}"
            ) from None
        return int(parsed)


def _opt_float(value: Optional[str], field: str) -> Optional[float]:
    text = _opt_str(value)
    if text is None:
        return None
    try:
        parsed = float(text)
    except ValueError as exc:
        raise ComparativeBundleUnavailable(
            f"invalid number for {field}: {text!r}"
        ) from exc
    if not math.isfinite(parsed):
        raise ComparativeBundleUnavailable(f"non-finite number for {field}: {text!r}")
    return parsed


def _open_tsv_reader(
    text: str,
    table_name: str,
    *,
    max_field_bytes: int = MAX_TSV_FIELD_BYTES,
) -> Tuple[List[str], Iterable[Dict[Optional[str], Any]]]:
    """Create a TSV DictReader and yield rows while isolating csv.Error and
    enforcing an explicit per-field size bound."""
    try:
        reader = csv.DictReader(io.StringIO(text), delimiter="\t")
        fieldnames = list(reader.fieldnames or [])
    except csv.Error as exc:
        raise ComparativeBundleUnavailable(f"invalid {table_name} TSV: {exc}") from exc

    def _rows() -> Iterable[Dict[Optional[str], Any]]:
        try:
            for row in reader:
                for value in row.values():
                    if isinstance(value, str) and len(value) > max_field_bytes:
                        raise ComparativeBundleUnavailable(
                            f"{table_name} TSV field exceeds {max_field_bytes} bytes"
                        )
                    if isinstance(value, list) and any(
                        len(item) > max_field_bytes for item in value
                    ):
                        raise ComparativeBundleUnavailable(
                            f"{table_name} TSV field exceeds {max_field_bytes} bytes"
                        )
                yield row
        except csv.Error as exc:
            raise ComparativeBundleUnavailable(
                f"invalid {table_name} TSV: {exc}"
            ) from exc

    return fieldnames, _rows()


def _parse_ortholog_members(
    manifest: BundleManifest,
    ortholog_text: str,
    max_rows: int = MAX_INDEXED_ORTHOGROUPS,
    max_field_bytes: int = MAX_TSV_FIELD_BYTES,
) -> Dict[str, Tuple[IndexedMemberGene, ...]]:
    """Parse ortholog_table.tsv using the bundle manifest's panel snapshot."""
    panel = manifest.subject.panel
    if panel is None:
        raise ComparativeBundleUnavailable(
            f"bundle {manifest.bundle_id} has no panel subject"
        )
    raw_fields, rows_iter = _open_tsv_reader(
        ortholog_text, "ortholog table", max_field_bytes=max_field_bytes
    )
    fieldnames = set(raw_fields)
    if not fieldnames.intersection({"orthogroup_id", "og", "OG"}):
        raise ComparativeBundleUnavailable(
            "ortholog table is missing an orthogroup_id column"
        )
    present_members = [m for m in panel.members if m.label in fieldnames]
    if not present_members:
        raise ComparativeBundleUnavailable(
            f"ortholog table columns match none of panel {panel.panel_id}'s "
            "member labels"
        )

    members_by_og: Dict[str, Tuple[IndexedMemberGene, ...]] = {}
    row_count = 0
    for row in rows_iter:
        row_count += 1
        if row_count > max_rows:
            raise ComparativeBundleUnavailable(
                f"ortholog table exceeds {max_rows} rows"
            )
        og_id = _opt_str(row.get("orthogroup_id") or row.get("og") or row.get("OG"))
        if og_id is None:
            continue
        if og_id in members_by_og:
            raise ComparativeBundleUnavailable(
                f"duplicate orthogroup_id {og_id!r} in ortholog table"
            )
        resolved: List[IndexedMemberGene] = []
        seen_pairs: Set[Tuple[str, str]] = set()
        for member in present_members:
            raw_cell = row.get(member.label)
            if not raw_cell:
                continue
            for token in _CELL_SPLIT.split(raw_cell):
                cleaned = token.strip()
                if not cleaned or cleaned == "-":
                    continue
                locus_tag = normalize_locus_tag(cleaned)
                if not locus_tag:
                    continue
                pair = (member.accession, locus_tag)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                resolved.append(
                    IndexedMemberGene(
                        assembly=member.accession,
                        locus_tag=locus_tag,
                        gene_uid=gene_uid(member.accession, locus_tag),
                        taxon=member.label,
                    )
                )
        members_by_og[og_id] = tuple(resolved)
    return members_by_og


def _parse_selection_rows(
    sel_text: str,
    members_by_og: Dict[str, Tuple[IndexedMemberGene, ...]],
    *,
    max_rows: int,
    max_field_bytes: int,
) -> Tuple[List[IndexedOrthogroup], Tuple[str, ...]]:
    sel_fields, sel_rows = _open_tsv_reader(
        sel_text, "gene selection table", max_field_bytes=max_field_bytes
    )
    if "orthogroup_id" not in sel_fields:
        raise ComparativeBundleUnavailable(
            "gene selection table is missing an orthogroup_id column"
        )

    rows: List[IndexedOrthogroup] = []
    seen_ogs: Set[str] = set()
    classes: Set[str] = set()

    for row in sel_rows:
        if len(rows) >= max_rows:
            raise ComparativeBundleUnavailable(
                f"gene selection table exceeds {max_rows} rows"
            )
        og_id = _opt_str(row.get("orthogroup_id"))
        if og_id is None:
            continue
        if og_id in seen_ogs:
            raise ComparativeBundleUnavailable(
                f"duplicate orthogroup_id {og_id!r} in gene selection table"
            )
        seen_ogs.add(og_id)
        og_class = _opt_str(row.get("label"))
        if og_class is not None:
            classes.add(og_class)
        nominal05 = _opt_int(
            row.get("selected_sites_nominal05"), "selected_sites_nominal05"
        )
        fdr10 = _opt_int(row.get("selected_sites_fdr10"), "selected_sites_fdr10")
        sectors = _opt_int(
            row.get("epistatic_sectors_count"), "epistatic_sectors_count"
        )
        escape_hatches = _opt_int(
            row.get("escape_hatch_codons_count"), "escape_hatch_codons_count"
        )
        rows.append(
            IndexedOrthogroup(
                orthogroup_id=og_id,
                orthogroup_class=og_class,
                ref_gene_id=_opt_str(row.get("ref_gene_id")),
                chrom=_opt_str(row.get("chrom")),
                start=_opt_int(row.get("start"), "start"),
                end=_opt_int(row.get("end"), "end"),
                strand=_opt_str(row.get("strand")),
                n_strains=_opt_int(row.get("n_strains"), "n_strains"),
                max_copies=_opt_int(row.get("max_copies"), "max_copies"),
                clique=_opt_float(row.get("clique"), "clique"),
                density=_opt_float(row.get("density"), "density"),
                codon_count=_opt_int(row.get("codon_count"), "codon_count"),
                selected_sites_nominal05=nominal05 if nominal05 is not None else 0,
                selected_sites_fdr10=fdr10 if fdr10 is not None else 0,
                epistatic_sectors_count=sectors if sectors is not None else 0,
                escape_hatch_codons_count=(
                    escape_hatches if escape_hatches is not None else 0
                ),
                mean_intrinsic_plasticity=_opt_float(
                    row.get("mean_intrinsic_plasticity"),
                    "mean_intrinsic_plasticity",
                ),
                primary_split_eigengap=_opt_float(
                    row.get("primary_split_eigengap"), "primary_split_eigengap"
                ),
                dominant_epoch=_opt_str(row.get("dominant_epoch")),
                members=members_by_og.get(og_id, ()),
            )
        )

    rows.sort(
        key=lambda r: (
            -r.selected_sites_fdr10,
            -r.selected_sites_nominal05,
            r.orthogroup_id,
        )
    )
    return rows, tuple(sorted(classes))


def _index_gene_hits(
    rows: Iterable[IndexedOrthogroup],
) -> Dict[UUID, Tuple[GeneOrthogroupHit, ...]]:
    # Only index gene memberships for OGs that actually have selection rows, so
    # gene lookups never match an unanalyzed OG.
    hits_acc: Dict[UUID, List[GeneOrthogroupHit]] = {}
    for og in rows:
        for member in og.members:
            hits_acc.setdefault(member.gene_uid, []).append(
                GeneOrthogroupHit(
                    orthogroup_id=og.orthogroup_id,
                    orthogroup_class=og.orthogroup_class,
                    member=member,
                )
            )
    return {
        uid: tuple(sorted(hits, key=lambda h: (h.orthogroup_id, h.member.locus_tag)))
        for uid, hits in hits_acc.items()
    }


def build_panel_index(
    manifest: BundleManifest,
    gene_selection_raw: bytes,
    gene_selection_filename: str,
    ortholog_raw: bytes,
    ortholog_filename: str,
    *,
    max_rows: int = MAX_INDEXED_ORTHOGROUPS,
    max_table_uncompressed: int = MAX_TABLE_UNCOMPRESSED_BYTES,
    max_field_bytes: int = MAX_TSV_FIELD_BYTES,
) -> PanelComparativeIndex:
    """Build an in-memory PanelComparativeIndex from verified table bytes."""
    panel = manifest.subject.panel
    if panel is None:
        raise ComparativeBundleUnavailable(
            f"bundle {manifest.bundle_id} has no panel subject"
        )
    sel_text = _decode_table_text(
        gene_selection_raw, gene_selection_filename, max_table_uncompressed
    )
    orth_text = _decode_table_text(
        ortholog_raw, ortholog_filename, max_table_uncompressed
    )
    members_by_og = _parse_ortholog_members(
        manifest, orth_text, max_rows=max_rows, max_field_bytes=max_field_bytes
    )
    rows, available_classes = _parse_selection_rows(
        sel_text, members_by_og, max_rows=max_rows, max_field_bytes=max_field_bytes
    )
    return PanelComparativeIndex(
        bundle_id=manifest.bundle_id,
        panel_id=panel.panel_id,
        orthogroups=tuple(rows),
        by_og_id={r.orthogroup_id: r for r in rows},
        gene_to_hits=_index_gene_hits(rows),
        available_classes=available_classes,
    )


class _RawDrawerPayload(BaseModel):
    """Combined MEME + epistasis + splits drawer JSON emitted by
    selection_hyphaeon (hyphaeon_bundle.py)."""

    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    orthogroupId: Optional[str] = None
    refGeneId: Optional[str] = None
    focalTaxon: Optional[str] = None
    taxa_count: Optional[StrictInt] = Field(default=None, ge=0)
    codon_count: Optional[StrictInt] = Field(default=None, ge=0)
    runtime_sec: Optional[FiniteFloat] = Field(default=None, ge=0.0)
    filter_enabled: Optional[StrictBool] = None
    artifacts_masked: Optional[List[Dict[str, Any]]] = None
    attribution_enabled: Optional[StrictBool] = None
    attributions: Optional[Dict[str, HyphaeonSiteAttribution]] = None
    sites: List[HyphaeonSite]
    epistasis_edges: Optional[List[Dict[str, Any]]] = None
    epistasis_sectors: Optional[List[Dict[str, Any]]] = None
    splits: Optional[Dict[str, Any]] = None


def _reject_nonfinite(constant: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {constant}")


def _parse_drawer_payload(drawer_json_bytes: bytes, og_id: str) -> _RawDrawerPayload:
    try:
        raw_obj = json.loads(
            drawer_json_bytes.decode("utf-8"), parse_constant=_reject_nonfinite
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ComparativeBundleUnavailable(
            f"invalid drawer JSON for {og_id}: {exc}"
        ) from exc
    if not isinstance(raw_obj, dict):
        raise ComparativeBundleUnavailable(
            f"drawer payload for {og_id} must be a JSON object"
        )
    try:
        parsed = _RawDrawerPayload.model_validate(raw_obj)
    except ValidationError as exc:
        raise ComparativeBundleUnavailable(
            f"drawer payload for {og_id} failed validation: {exc}"
        ) from exc
    if parsed.orthogroupId is not None and parsed.orthogroupId != og_id:
        raise ComparativeBundleUnavailable(
            f"drawer orthogroupId {parsed.orthogroupId!r} does not match "
            f"requested {og_id!r}"
        )
    if parsed.codon_count is not None and len(parsed.sites) != parsed.codon_count:
        raise ComparativeBundleUnavailable(
            f"drawer codon_count is {parsed.codon_count}, "
            f"but sites has {len(parsed.sites)}"
        )
    if len(parsed.sites) > MAX_DRAWER_SITES:
        raise ComparativeBundleUnavailable(
            f"drawer for {og_id} exceeds {MAX_DRAWER_SITES} sites"
        )
    return parsed


def _resolve_focal_member(
    og: IndexedOrthogroup,
    reference_assembly: Optional[str],
    focal_member: Optional[IndexedMemberGene],
) -> Optional[IndexedMemberGene]:
    if focal_member is not None or reference_assembly is None:
        return focal_member
    if og.ref_gene_id is not None:
        normalized_ref = normalize_locus_tag(og.ref_gene_id)
        matched = next(
            (
                m
                for m in og.members
                if m.assembly == reference_assembly
                and m.locus_tag in {og.ref_gene_id, normalized_ref}
            ),
            None,
        )
        if matched is not None:
            return matched
    return next((m for m in og.members if m.assembly == reference_assembly), None)


def _build_downloads(
    manifest: BundleManifest,
    report_member_path: str,
    msa_member_path: Optional[str],
) -> HyphaeonDownloads:
    table_file = manifest.file_for_role(GENE_SELECTION_TABLE_ROLE)
    return HyphaeonDownloads(
        report_json=bundle_member_url(manifest.bundle_id, report_member_path),
        report_csv=(
            stable_file_url(manifest.bundle_id, table_file.filename)
            if table_file is not None
            else None
        ),
        msa_fasta=(
            bundle_member_url(manifest.bundle_id, msa_member_path)
            if msa_member_path is not None
            else None
        ),
        ro_crate=stable_file_url(manifest.bundle_id, manifest.ro_crate.filename),
    )


def estimate_index_memory_bytes(index: PanelComparativeIndex) -> int:
    """Estimate retained heap size for one cached PanelComparativeIndex."""
    member_count = sum(len(og.members) for og in index.orthogroups)
    return 4096 + len(index.orthogroups) * 512 + member_count * 512


def estimate_report_memory_bytes(report: HyphaeonSelectionReport) -> int:
    """Estimate retained heap size for one parsed HyphaeonSelectionReport."""
    driving = sum(len(a.driving_species) for a in report.attributions.values())
    splits_bytes = len(str(report.splits)) * 4 if report.splits is not None else 0
    return (
        4096
        + len(report.sites) * 1152
        + len(report.attributions) * 2304
        + driving * 768
        + len(report.epistasis_edges) * 512
        + len(report.epistasis_sectors) * 512
        + len(report.artifacts_masked) * 512
        + len(report.member_genes) * 512
        + splits_bytes
    )


def build_comparative_selection_report(
    manifest: BundleManifest,
    panel_title: str,
    og: IndexedOrthogroup,
    drawer_json_bytes: bytes,
    *,
    report_member_path: str,
    msa_member_path: Optional[str] = None,
    focal_member: Optional[IndexedMemberGene] = None,
    present_uids: Optional[Set[UUID]] = None,
    alternatives: Iterable[SelectionAlternative] = (),
) -> HyphaeonSelectionReport:
    """Validate a per-OG drawer JSON payload and build a HyphaeonSelectionReport."""
    panel = manifest.subject.panel
    if panel is None:
        raise ComparativeBundleUnavailable(
            f"bundle {manifest.bundle_id} has no panel subject"
        )
    parsed = _parse_drawer_payload(drawer_json_bytes, og.orthogroup_id)
    sites = list(parsed.sites)
    attributions = dict(parsed.attributions or {})
    resolved_focal = _resolve_focal_member(og, panel.reference_assembly, focal_member)
    downloads = _build_downloads(manifest, report_member_path, msa_member_path)

    taxa_count = (
        parsed.taxa_count
        if parsed.taxa_count is not None
        else (og.n_strains if og.n_strains is not None else len(panel.members))
    )
    codon_count = parsed.codon_count if parsed.codon_count is not None else len(sites)
    artifacts_masked = list(parsed.artifacts_masked or [])

    return HyphaeonSelectionReport(
        bundle_id=manifest.bundle_id,
        assembly=resolved_focal.assembly if resolved_focal is not None else None,
        locus_tag=resolved_focal.locus_tag if resolved_focal is not None else None,
        gene_uid=resolved_focal.gene_uid if resolved_focal is not None else None,
        published_at=manifest.published_at,
        producer_version=manifest.producer.version,
        properties=dict(manifest.properties or {}),
        taxa_count=taxa_count,
        codon_count=codon_count,
        runtime_sec=parsed.runtime_sec,
        filter_enabled=(
            parsed.filter_enabled
            if parsed.filter_enabled is not None
            else bool(artifacts_masked)
        ),
        artifacts_masked=artifacts_masked,
        attribution_enabled=(
            parsed.attribution_enabled
            if parsed.attribution_enabled is not None
            else bool(attributions)
        ),
        attributions=attributions,
        sites=sites,
        downloads=downloads,
        panel_id=panel.panel_id,
        panel_title=panel_title,
        orthogroup_id=og.orthogroup_id,
        orthogroup_class=og.orthogroup_class,
        member_genes=[hydrate_member_gene(m, present_uids) for m in og.members],
        focal_taxon=parsed.focalTaxon,
        epistasis_edges=list(parsed.epistasis_edges or []),
        epistasis_sectors=list(parsed.epistasis_sectors or []),
        splits=dict(parsed.splits) if parsed.splits is not None else None,
        alternatives=list(alternatives),
    )
