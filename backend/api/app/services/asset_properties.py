"""Deterministic extractors that compute scalar bundle properties from a
producer's published output files.

Each extractor reads only the local copies of the output roles it declares,
and returns a flat dictionary of scalar metrics (plus optional enum flags)
that the publisher validates against the producer's `properties` schema,
injects as Schema.org PropertyValue entities into the Workflow Run RO-Crate,
and records on the bundle manifest.
"""

import gzip
import math
import statistics
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Set,
    TextIO,
    Tuple,
)
from urllib.parse import unquote

from app.models.assets import PropertyValue

GZIP_MAGIC = b"\x1f\x8b"
LOW_TRANSFER_RATE_PCT = 80.0
HIGH_PARTIAL_RATE_RATIO = 0.10
# OSError covers BadGzipFile; EOFError and zlib.error cover truncated/corrupt gzip.
_READ_ERRORS = (OSError, EOFError, zlib.error, UnicodeDecodeError)
_SECONDARY_TP_TAGS = frozenset({"S", "i"})
_VALID_TP_TAGS = frozenset({"P", "S", "I", "i"})


class PropertyExtractionError(ValueError):
    """A bundle's outputs couldn't be parsed into valid scalar properties."""


@dataclass(frozen=True)
class PropertyExtractor:
    """One named extractor and the output roles it needs downloaded."""

    roles: FrozenSet[str]
    extract: Callable[[Mapping[str, Path]], Dict[str, PropertyValue]]


def _open_text(path: Path) -> TextIO:
    with path.open("rb") as fh:
        magic = fh.read(len(GZIP_MAGIC))
    if magic == GZIP_MAGIC:
        return gzip.open(path, "rt", encoding="utf-8")
    return path.open("r", encoding="utf-8")


def _parse_gff3_attributes(raw: str) -> Dict[str, str]:
    attrs: Dict[str, str] = {}
    for part in raw.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, value = part.split("=", 1)
        attrs[key.strip()] = unquote(value.strip())
    return attrs


def _required_unit_float(attrs: Mapping[str, str], key: str, lineno: int) -> float:
    raw = attrs.get(key)
    if raw is None or raw == "":
        raise PropertyExtractionError(
            f"projected-annotations line {lineno} is missing required GFF3 "
            f"attribute {key}"
        )
    try:
        value = float(raw)
    except ValueError as exc:
        raise PropertyExtractionError(
            f"projected-annotations line {lineno}: GFF3 attribute {key} isn't "
            f"a number: {raw!r}"
        ) from exc
    if not math.isfinite(value) or not (0.0 <= value <= 1.0):
        raise PropertyExtractionError(
            f"projected-annotations line {lineno}: GFF3 attribute {key} must "
            f"be in [0, 1], got {raw!r}"
        )
    return value


def liftoff_stats(
    gff_lines: Iterable[str], unmapped_lines: Iterable[str]
) -> Dict[str, PropertyValue]:
    """Compute scalar transfer metrics from Liftoff GFF3 and unmapped lines.

    Requires Liftoff's GFF3 attributes (ID, coverage, sequence_ID,
    extra_copy_number) on every gene row so GTF or malformed output fails
    publish rather than silently producing zeroed metrics. Only primary
    mappings (extra_copy_number == "0") count toward the donor-gene
    denominator so extra-copy paralogs never push the transfer rate above 100%.
    """
    genes_transferred = 0
    genes_partial = 0
    coverages: List[float] = []
    identities: List[float] = []

    for lineno, line in enumerate(gff_lines, 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        columns = stripped.split("\t")
        if len(columns) < 9:
            raise PropertyExtractionError(
                f"projected-annotations line {lineno} has {len(columns)} "
                "columns, expected 9"
            )
        if columns[2] != "gene":
            continue
        attrs = _parse_gff3_attributes(columns[8])
        if not attrs.get("ID"):
            raise PropertyExtractionError(
                f"projected-annotations line {lineno} is missing required GFF3 "
                "attribute ID (is the output GTF instead of GFF3?)"
            )
        extra_copy = attrs.get("extra_copy_number")
        if extra_copy is None or extra_copy == "":
            raise PropertyExtractionError(
                f"projected-annotations line {lineno} is missing required GFF3 "
                "attribute extra_copy_number"
            )
        if not extra_copy.isascii() or not extra_copy.isdigit():
            raise PropertyExtractionError(
                f"projected-annotations line {lineno}: GFF3 attribute "
                f"extra_copy_number isn't a non-negative integer: {extra_copy!r}"
            )
        cov = _required_unit_float(attrs, "coverage", lineno)
        seq_id = _required_unit_float(attrs, "sequence_ID", lineno)
        if extra_copy != "0":
            continue
        genes_transferred += 1
        if attrs.get("partial_mapping", "").lower() == "true":
            genes_partial += 1
        coverages.append(cov)
        identities.append(seq_id)

    genes_unmapped = 0
    for line in unmapped_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            genes_unmapped += 1

    donor_genes_total = genes_transferred + genes_unmapped
    pct_genes_transferred = (
        round(100.0 * genes_transferred / donor_genes_total, 2)
        if donor_genes_total > 0
        else 0.0
    )
    # 0.0 when no genes transferred (empty outcome); every transferred gene is
    # guaranteed to have valid coverage and sequence_ID above.
    median_coverage = round(statistics.median(coverages), 4) if coverages else 0.0
    median_sequence_identity = (
        round(statistics.median(identities), 4) if identities else 0.0
    )

    flags: List[str] = []
    if donor_genes_total > 0 and pct_genes_transferred < LOW_TRANSFER_RATE_PCT:
        flags.append("low_transfer_rate")
    if (
        genes_transferred > 0
        and (genes_partial / genes_transferred) > HIGH_PARTIAL_RATE_RATIO
    ):
        flags.append("high_partial_rate")
    flags.sort()

    if genes_transferred == 0:
        outcome = "empty"
    elif flags:
        outcome = "partial"
    else:
        outcome = "ok"

    return {
        "outcome": outcome,
        "flags": flags,
        "donor_genes_total": donor_genes_total,
        "genes_transferred": genes_transferred,
        "genes_unmapped": genes_unmapped,
        "genes_partial": genes_partial,
        "pct_genes_transferred": pct_genes_transferred,
        "median_coverage": median_coverage,
        "median_sequence_identity": median_sequence_identity,
    }


def _read_role(
    files: Mapping[str, Path],
    role: str,
    parse: Callable[[Iterable[str]], Dict[str, PropertyValue]],
) -> Dict[str, PropertyValue]:
    path = files[role]
    try:
        with _open_text(path) as fh:
            return parse(fh)
    except _READ_ERRORS as exc:
        raise PropertyExtractionError(
            f"couldn't read {role} file {path.name}: {exc}"
        ) from exc


def _checked_lines(fh: TextIO, role: str, name: str) -> Iterator[str]:
    try:
        yield from fh
    except _READ_ERRORS as exc:
        raise PropertyExtractionError(
            f"couldn't read {role} file {name}: {exc}"
        ) from exc


def extract_liftoff_stats(files: Mapping[str, Path]) -> Dict[str, PropertyValue]:
    """Read projected-annotations (plain or bgzipped GFF3) and unmapped files
    and compute Liftoff transfer metrics."""
    annotations_path = files["projected-annotations"]
    unmapped_path = files["unmapped"]
    try:
        ann_ctx = _open_text(annotations_path)
    except _READ_ERRORS as exc:
        raise PropertyExtractionError(
            f"couldn't read projected-annotations file {annotations_path.name}: {exc}"
        ) from exc
    with ann_ctx as ann_fh:
        try:
            unm_ctx = _open_text(unmapped_path)
        except _READ_ERRORS as exc:
            raise PropertyExtractionError(
                f"couldn't read unmapped file {unmapped_path.name}: {exc}"
            ) from exc
        with unm_ctx as unm_fh:
            return liftoff_stats(
                _checked_lines(ann_fh, "projected-annotations", annotations_path.name),
                _checked_lines(unm_fh, "unmapped", unmapped_path.name),
            )


def _tsv_rows(
    lines: Iterable[str],
    role: str,
    *,
    min_cols: Optional[int] = None,
    exact_cols: Optional[int] = None,
) -> Iterator[Tuple[int, List[str]]]:
    """Yield (lineno, tab-split columns) stripping only line endings so leading
    or trailing tabs never shift columns."""
    for lineno, line in enumerate(lines, 1):
        raw = line.rstrip("\r\n")
        if not raw:
            continue
        columns = raw.split("\t")
        if exact_cols is not None and len(columns) != exact_cols:
            raise PropertyExtractionError(
                f"{role} line {lineno} has {len(columns)} columns, "
                f"expected {exact_cols}"
            )
        if min_cols is not None and len(columns) < min_cols:
            raise PropertyExtractionError(
                f"{role} line {lineno} has {len(columns)} columns, "
                f"expected at least {min_cols}"
            )
        yield lineno, columns


def _non_negative_int(raw: str, label: str, lineno: int) -> int:
    if not raw.isascii() or not raw.isdigit():
        raise PropertyExtractionError(
            f"{label} line {lineno}: expected non-negative integer, got {raw!r}"
        )
    return int(raw)


def _seq_name(raw: str, label: str, field: str, lineno: int) -> str:
    if not raw or any(ch.isspace() for ch in raw):
        raise PropertyExtractionError(
            f"{label} line {lineno}: invalid {field} name {raw!r}"
        )
    return raw


def _paf_alignment_type(tags: List[str], lineno: int) -> Optional[str]:
    tp_value: Optional[str] = None
    for tag in tags:
        if not tag.startswith("tp:A:"):
            continue
        value = tag[5:]
        if value not in _VALID_TP_TAGS:
            raise PropertyExtractionError(
                f"alignment line {lineno}: unknown tp tag {tag!r}"
            )
        if tp_value is not None:
            raise PropertyExtractionError(f"alignment line {lineno}: duplicate tp tag")
        tp_value = value
    return tp_value


def paf_stats(paf_lines: Iterable[str]) -> Dict[str, PropertyValue]:
    """Compute scalar alignment metrics from minimap2 PAF lines.

    Counts primary and secondary (`tp:A:S`, `tp:A:i`) alignments separately and
    aggregates sequence counts, aligned bases, and matching bases over primary
    alignments only so repeat secondary hits do not inflate primary totals.
    """
    primary_alignments = 0
    secondary_alignments = 0
    aligned_bases = 0
    matching_bases = 0
    query_seqs: Set[str] = set()
    target_seqs: Set[str] = set()

    for lineno, columns in _tsv_rows(paf_lines, "alignment", min_cols=12):
        qname = _seq_name(columns[0], "alignment", "query", lineno)
        qlen = _non_negative_int(columns[1], "alignment", lineno)
        qstart = _non_negative_int(columns[2], "alignment", lineno)
        qend = _non_negative_int(columns[3], "alignment", lineno)
        strand = columns[4]
        tname = _seq_name(columns[5], "alignment", "target", lineno)
        tlen = _non_negative_int(columns[6], "alignment", lineno)
        tstart = _non_negative_int(columns[7], "alignment", lineno)
        tend = _non_negative_int(columns[8], "alignment", lineno)
        matches = _non_negative_int(columns[9], "alignment", lineno)
        block_len = _non_negative_int(columns[10], "alignment", lineno)
        mapq = _non_negative_int(columns[11], "alignment", lineno)

        if strand not in {"+", "-"}:
            raise PropertyExtractionError(
                f"alignment line {lineno}: invalid strand {strand!r}"
            )
        if qlen == 0 or not (qstart < qend <= qlen):
            raise PropertyExtractionError(
                f"alignment line {lineno}: invalid query interval "
                f"{qstart}..{qend} for length {qlen}"
            )
        if tlen == 0 or not (tstart < tend <= tlen):
            raise PropertyExtractionError(
                f"alignment line {lineno}: invalid target interval "
                f"{tstart}..{tend} for length {tlen}"
            )
        if block_len == 0:
            raise PropertyExtractionError(
                f"alignment line {lineno}: block length must be positive"
            )
        if matches > block_len:
            raise PropertyExtractionError(
                f"alignment line {lineno}: matching bases ({matches}) exceeds "
                f"block length ({block_len})"
            )
        if mapq > 255:
            raise PropertyExtractionError(
                f"alignment line {lineno}: mapq ({mapq}) exceeds 255"
            )

        tp = _paf_alignment_type(columns[12:], lineno)
        if tp in _SECONDARY_TP_TAGS:
            secondary_alignments += 1
        else:
            primary_alignments += 1
            query_seqs.add(qname)
            target_seqs.add(tname)
            matching_bases += matches
            aligned_bases += block_len

    mean_identity = (
        round(matching_bases / aligned_bases, 4) if aligned_bases > 0 else 0.0
    )
    outcome = "empty" if primary_alignments == 0 else "ok"
    return {
        "outcome": outcome,
        "primary_alignments": primary_alignments,
        "secondary_alignments": secondary_alignments,
        "target_sequences_aligned": len(target_seqs),
        "query_sequences_aligned": len(query_seqs),
        "aligned_bases": aligned_bases,
        "matching_bases": matching_bases,
        "mean_sequence_identity": mean_identity,
    }


def extract_paf_stats(files: Mapping[str, Path]) -> Dict[str, PropertyValue]:
    """Read an alignment PAF (plain or gzipped) and compute scalar PAF metrics."""
    return _read_role(files, "alignment", paf_stats)


def idxstats_summary(idxstats_lines: Iterable[str]) -> Dict[str, PropertyValue]:
    """Compute scalar mapping metrics from `samtools idxstats` tabular output."""
    reference_sequences = 0
    reference_length_bp = 0
    mapped_reads = 0
    unmapped_reads = 0
    seen_refs: Set[str] = set()

    for lineno, columns in _tsv_rows(idxstats_lines, "mapping-stats", exact_cols=4):
        ref = _seq_name(columns[0], "mapping-stats", "reference", lineno)
        if ref in seen_refs:
            raise PropertyExtractionError(
                f"mapping-stats line {lineno}: duplicate reference {ref!r}"
            )
        seen_refs.add(ref)
        seq_len = _non_negative_int(columns[1], "mapping-stats", lineno)
        mapped = _non_negative_int(columns[2], "mapping-stats", lineno)
        unmapped = _non_negative_int(columns[3], "mapping-stats", lineno)
        if ref == "*":
            if seq_len != 0 or mapped != 0:
                raise PropertyExtractionError(
                    f"mapping-stats line {lineno}: '*' row must have length 0 "
                    "and mapped 0"
                )
        else:
            reference_sequences += 1
            reference_length_bp += seq_len
        mapped_reads += mapped
        unmapped_reads += unmapped

    total_reads = mapped_reads + unmapped_reads
    pct_mapped = (
        round(100.0 * mapped_reads / total_reads, 2) if total_reads > 0 else 0.0
    )
    outcome = "empty" if mapped_reads == 0 else "ok"
    return {
        "outcome": outcome,
        "reference_sequences": reference_sequences,
        "reference_length_bp": reference_length_bp,
        "mapped_reads": mapped_reads,
        "unmapped_reads": unmapped_reads,
        "pct_mapped_reads": pct_mapped,
    }


def extract_idxstats_summary(files: Mapping[str, Path]) -> Dict[str, PropertyValue]:
    """Read a `samtools idxstats` file and compute scalar mapping metrics."""
    return _read_role(files, "mapping-stats", idxstats_summary)


EXTRACTORS: Mapping[str, PropertyExtractor] = {
    "liftoff-stats": PropertyExtractor(
        roles=frozenset({"projected-annotations", "unmapped"}),
        extract=extract_liftoff_stats,
    ),
    "paf-stats": PropertyExtractor(
        roles=frozenset({"alignment"}),
        extract=extract_paf_stats,
    ),
    "idxstats-summary": PropertyExtractor(
        roles=frozenset({"mapping-stats"}),
        extract=extract_idxstats_summary,
    ),
}
