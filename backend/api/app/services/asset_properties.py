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
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, FrozenSet, Iterable, List, Mapping, TextIO
from urllib.parse import unquote

from app.models.assets import PropertyValue

GZIP_MAGIC = b"\x1f\x8b"
LOW_TRANSFER_RATE_PCT = 80.0
HIGH_PARTIAL_RATE_RATIO = 0.10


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


def extract_liftoff_stats(files: Mapping[str, Path]) -> Dict[str, PropertyValue]:
    """Read projected-annotations (plain or bgzipped GFF3) and unmapped files
    and compute Liftoff transfer metrics."""
    annotations_path = files["projected-annotations"]
    unmapped_path = files["unmapped"]
    try:
        with _open_text(annotations_path) as ann_fh:
            try:
                with _open_text(unmapped_path) as unm_fh:
                    return liftoff_stats(ann_fh, unm_fh)
            except (OSError, UnicodeDecodeError, gzip.BadGzipFile) as exc:
                raise PropertyExtractionError(
                    f"couldn't read unmapped file {unmapped_path.name}: {exc}"
                ) from exc
    except (OSError, UnicodeDecodeError, gzip.BadGzipFile) as exc:
        raise PropertyExtractionError(
            f"couldn't read projected-annotations file {annotations_path.name}: {exc}"
        ) from exc


def _non_negative_int(raw: str, label: str, lineno: int) -> int:
    if not raw.isascii() or not raw.isdigit():
        raise PropertyExtractionError(
            f"{label} line {lineno}: expected non-negative integer, got {raw!r}"
        )
    return int(raw)


def paf_stats(paf_lines: Iterable[str]) -> Dict[str, PropertyValue]:
    """Compute scalar alignment metrics from minimap2 PAF lines.

    Counts primary and secondary (`tp:A:S`) alignments separately and aggregates
    aligned/matching bases over primary alignments only so repeat secondary hits
    do not inflate aligned totals or mean sequence identity.
    """
    primary_alignments = 0
    secondary_alignments = 0
    aligned_bases = 0
    matching_bases = 0
    query_seqs = set()
    target_seqs = set()

    for lineno, line in enumerate(paf_lines, 1):
        stripped = line.strip()
        if not stripped:
            continue
        columns = stripped.split("\t")
        if len(columns) < 12:
            raise PropertyExtractionError(
                f"alignment line {lineno} has {len(columns)} columns, "
                "expected at least 12"
            )
        _non_negative_int(columns[1], "alignment", lineno)
        _non_negative_int(columns[6], "alignment", lineno)
        matches = _non_negative_int(columns[9], "alignment", lineno)
        block_len = _non_negative_int(columns[10], "alignment", lineno)
        if matches > block_len:
            raise PropertyExtractionError(
                f"alignment line {lineno}: matching bases ({matches}) exceeds "
                f"block length ({block_len})"
            )
        query_seqs.add(columns[0])
        target_seqs.add(columns[5])
        if "tp:A:S" in columns[12:]:
            secondary_alignments += 1
        else:
            primary_alignments += 1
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
    paf_path = files["alignment"]
    try:
        with _open_text(paf_path) as fh:
            return paf_stats(fh)
    except (OSError, UnicodeDecodeError, gzip.BadGzipFile) as exc:
        raise PropertyExtractionError(
            f"couldn't read alignment file {paf_path.name}: {exc}"
        ) from exc


def idxstats_summary(idxstats_lines: Iterable[str]) -> Dict[str, PropertyValue]:
    """Compute scalar mapping metrics from `samtools idxstats` tabular output."""
    reference_sequences = 0
    reference_length_bp = 0
    mapped_reads = 0
    unmapped_reads = 0

    for lineno, line in enumerate(idxstats_lines, 1):
        stripped = line.strip()
        if not stripped:
            continue
        columns = stripped.split("\t")
        if len(columns) < 4:
            raise PropertyExtractionError(
                f"mapping-stats line {lineno} has {len(columns)} columns, expected 4"
            )
        seq_len = _non_negative_int(columns[1], "mapping-stats", lineno)
        mapped = _non_negative_int(columns[2], "mapping-stats", lineno)
        unmapped = _non_negative_int(columns[3], "mapping-stats", lineno)
        if columns[0] != "*":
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
    stats_path = files["mapping-stats"]
    try:
        with _open_text(stats_path) as fh:
            return idxstats_summary(fh)
    except (OSError, UnicodeDecodeError, gzip.BadGzipFile) as exc:
        raise PropertyExtractionError(
            f"couldn't read mapping-stats file {stats_path.name}: {exc}"
        ) from exc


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
