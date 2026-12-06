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
from typing import Callable, Dict, FrozenSet, List, Mapping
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


def _open_text(path: Path):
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


def _optional_float(attrs: Mapping[str, str], key: str) -> float | None:
    raw = attrs.get(key)
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise PropertyExtractionError(
            f"GFF3 attribute {key} isn't a number: {raw!r}"
        ) from exc
    if not math.isfinite(value):
        raise PropertyExtractionError(f"GFF3 attribute {key} isn't finite: {raw!r}")
    return value


def extract_liftoff_stats(files: Mapping[str, Path]) -> Dict[str, PropertyValue]:
    """Compute scalar transfer metrics from a Liftoff run's lifted GFF3
    (plain or bgzipped) and unmapped-features list.

    Only primary mappings (extra_copy_number absent or "0") count toward the
    donor-gene denominator so extra-copy paralogs never push the transfer rate
    above 100%.
    """
    annotations_path = files["annotations"]
    unmapped_path = files["unmapped"]

    genes_transferred = 0
    genes_partial = 0
    coverages: List[float] = []
    identities: List[float] = []

    try:
        with _open_text(annotations_path) as handle:
            for lineno, line in enumerate(handle, 1):
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                columns = stripped.split("\t")
                if len(columns) < 9:
                    raise PropertyExtractionError(
                        f"annotations line {lineno} has {len(columns)} columns, "
                        "expected 9"
                    )
                if columns[2] != "gene":
                    continue
                attrs = _parse_gff3_attributes(columns[8])
                extra_copy = attrs.get("extra_copy_number", "0")
                if extra_copy != "0":
                    continue
                genes_transferred += 1
                if attrs.get("partial_mapping", "").lower() == "true":
                    genes_partial += 1
                cov = _optional_float(attrs, "coverage")
                if cov is not None:
                    coverages.append(cov)
                seq_id = _optional_float(attrs, "sequence_ID")
                if seq_id is not None:
                    identities.append(seq_id)
    except (OSError, UnicodeDecodeError, gzip.BadGzipFile) as exc:
        raise PropertyExtractionError(
            f"couldn't read annotations file {annotations_path.name}: {exc}"
        ) from exc

    genes_unmapped = 0
    try:
        with unmapped_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    genes_unmapped += 1
    except (OSError, UnicodeDecodeError) as exc:
        raise PropertyExtractionError(
            f"couldn't read unmapped file {unmapped_path.name}: {exc}"
        ) from exc

    donor_genes_total = genes_transferred + genes_unmapped
    pct_genes_transferred = (
        round(100.0 * genes_transferred / donor_genes_total, 2)
        if donor_genes_total > 0
        else 0.0
    )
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
    elif "low_transfer_rate" in flags:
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


EXTRACTORS: Mapping[str, PropertyExtractor] = {
    "liftoff-stats": PropertyExtractor(
        roles=frozenset({"annotations", "unmapped"}),
        extract=extract_liftoff_stats,
    ),
}
