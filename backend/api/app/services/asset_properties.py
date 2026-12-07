"""Deterministic extractors that compute scalar bundle properties from a
producer's published output files.

Each extractor reads only the local copies of the output roles it declares,
and returns a flat dictionary of scalar metrics (plus optional enum flags)
that the publisher validates against the producer's `properties` schema,
injects as Schema.org PropertyValue entities into the Workflow Run RO-Crate,
and records on the bundle manifest.
"""

import gzip
import json
import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, TextIO
from urllib.parse import unquote

from app.models.assets import PropertyValue

GZIP_MAGIC = b"\x1f\x8b"
LOW_TRANSFER_RATE_PCT = 80.0
HIGH_PARTIAL_RATE_RATIO = 0.10
HYPHAEON_LOW_TAXA = 6
HYPHAEON_LOW_VARIABILITY = 5
HYPHAEON_P_SIG = 0.05
HYPHAEON_P_SUGGESTIVE = 0.10
HYPHAEON_Q_SIG = 0.10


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


def _require_nonneg_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PropertyExtractionError(
            f"selection-report {name} must be a non-negative integer, got {value!r}"
        )
    return value


def _require_finite_float(
    value: Any, name: str, *, min_val: float = 0.0, max_val: float | None = None
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PropertyExtractionError(
            f"selection-report {name} must be a number, got {value!r}"
        )
    num = float(value)
    if (
        not math.isfinite(num)
        or num < min_val
        or (max_val is not None and num > max_val)
    ):
        raise PropertyExtractionError(
            f"selection-report {name} is out of range: {value!r}"
        )
    return num


def hyphaeon_meme_stats(document: Mapping[str, Any]) -> Dict[str, PropertyValue]:
    """Compute scalar selection metrics from a parsed HyphAeon MEME JSON report."""
    if not isinstance(document, Mapping):
        raise PropertyExtractionError("selection-report JSON must be an object")
    taxa_count = _require_nonneg_int(document.get("taxa_count"), "taxa_count")
    codon_count = _require_nonneg_int(document.get("codon_count"), "codon_count")
    raw_sites = document.get("sites")
    if not isinstance(raw_sites, list):
        raise PropertyExtractionError("selection-report is missing a sites list")
    if len(raw_sites) != codon_count:
        raise PropertyExtractionError(
            f"selection-report codon_count is {codon_count}, but sites has "
            f"{len(raw_sites)} entries"
        )
    raw_artifacts = document.get("artifacts_masked")
    artifacts = [] if raw_artifacts is None else raw_artifacts
    if not isinstance(artifacts, list):
        raise PropertyExtractionError(
            "selection-report artifacts_masked must be a list"
        )
    raw_attributions = document.get("attributions")
    attributions = {} if raw_attributions is None else raw_attributions
    if not isinstance(attributions, Mapping):
        raise PropertyExtractionError("selection-report attributions must be an object")

    variable_sites = 0
    sites_p_lt_005 = 0
    sites_p_lt_010 = 0
    sites_q_lt_010 = 0
    max_lrt = 0.0
    min_p_value = 1.0
    min_q_value = 1.0

    for idx, entry in enumerate(raw_sites, 1):
        if not isinstance(entry, Mapping):
            raise PropertyExtractionError(
                f"selection-report sites[{idx}] must be an object"
            )
        lrt = _require_finite_float(
            entry.get("hyphaeon_lrt"), f"sites[{idx}].hyphaeon_lrt", min_val=0.0
        )
        p_val = _require_finite_float(
            entry.get("p_value"), f"sites[{idx}].p_value", min_val=0.0, max_val=1.0
        )
        q_val = _require_finite_float(
            entry.get("q_value"), f"sites[{idx}].q_value", min_val=0.0, max_val=1.0
        )
        invariable = entry.get("is_invariable")
        if not isinstance(invariable, bool):
            raise PropertyExtractionError(
                f"selection-report sites[{idx}].is_invariable must be a boolean"
            )
        if not invariable:
            variable_sites += 1
        if p_val <= HYPHAEON_P_SIG:
            sites_p_lt_005 += 1
        if p_val <= HYPHAEON_P_SUGGESTIVE:
            sites_p_lt_010 += 1
        if q_val <= HYPHAEON_Q_SIG:
            sites_q_lt_010 += 1
        if lrt > max_lrt:
            max_lrt = lrt
        if p_val < min_p_value:
            min_p_value = p_val
        if q_val < min_q_value:
            min_q_value = q_val

    flags: List[str] = []
    if len(artifacts) > 0:
        flags.append("artifacts_masked")
    if taxa_count < HYPHAEON_LOW_TAXA:
        flags.append("low_taxa")
    if variable_sites < HYPHAEON_LOW_VARIABILITY:
        flags.append("low_variability")
    flags.sort()

    if codon_count == 0 or variable_sites == 0:
        outcome = "empty"
    elif sites_p_lt_005 > 0 or sites_q_lt_010 > 0:
        outcome = "selected"
    elif sites_p_lt_010 > 0:
        outcome = "suggestive"
    else:
        outcome = "neutral"

    return {
        "outcome": outcome,
        "flags": flags,
        "taxa_count": taxa_count,
        "codon_count": codon_count,
        "variable_sites": variable_sites,
        "sites_p_lt_005": sites_p_lt_005,
        "sites_p_lt_010": sites_p_lt_010,
        "sites_q_lt_010": sites_q_lt_010,
        "attributed_sites": len(attributions),
        "artifacts_masked_count": len(artifacts),
        "max_lrt": round(max_lrt, 4),
        "min_p_value": round(min_p_value, 6),
        "min_q_value": round(min_q_value, 6),
    }


def extract_hyphaeon_meme_stats(files: Mapping[str, Path]) -> Dict[str, PropertyValue]:
    """Read HyphAeon MEME selection-report JSON and compute scalar metrics."""
    report_path = files["selection-report"]
    try:
        with _open_text(report_path) as fh:
            document = json.load(fh)
    except (OSError, UnicodeDecodeError, gzip.BadGzipFile, json.JSONDecodeError) as exc:
        raise PropertyExtractionError(
            f"couldn't read selection-report file {report_path.name}: {exc}"
        ) from exc
    return hyphaeon_meme_stats(document)


EXTRACTORS: Mapping[str, PropertyExtractor] = {
    "liftoff-stats": PropertyExtractor(
        roles=frozenset({"projected-annotations", "unmapped"}),
        extract=extract_liftoff_stats,
    ),
    "hyphaeon-meme-stats": PropertyExtractor(
        roles=frozenset({"selection-report"}),
        extract=extract_hyphaeon_meme_stats,
    ),
}
