"""The release of an NCBI annotation: who provided it, its label and its date.

They come from the GFF3's header. One without them, as from GenBank, gets them
from NCBI's Datasets API, checked against the GFF3 (gene-reading-spec.md).
"""

import datetime
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import requests

from ..load.ncbi_api import (
    DATASET_REPORT_FILTERS,
    DATASET_REPORT_URL,
    SERVER_BUSY,
    rate_limit_handler,
)
from .check_against_ncbi_gtf import open_source
from .ncbi_gff3 import Annotation, Gene


@dataclass(frozen=True)
class Release:
    provider: Optional[str]
    label: Optional[str]
    date: datetime.date


def _gene_kind(gene: Gene) -> str:
    # As a Datasets report's gene_counts has them.
    biotype = gene.biotype or ""
    if biotype in ("protein_coding", "other"):
        return biotype
    return "pseudogene" if "pseudogene" in biotype else "non_coding"


def _label(
    accession: str, name: Optional[str], provider: str, annotation_source: Optional[str]
) -> Optional[str]:
    if name == f"Annotation submitted by {provider}":
        return None
    if annotation_source is not None and name in (
        annotation_source,
        re.sub(r"^NCBI RefSeq ", "NCBI ", annotation_source),
    ):
        return annotation_source
    raise ValueError(
        f"NCBI names {accession}'s annotation {name!r}, neither by its provider"
        f" nor as the GFF3's #!annotation-source {annotation_source!r}"
    )


def report_release(
    accession: str,
    report: Dict[str, Any],
    annotation_source: Optional[str],
    genes: List[Gene],
) -> Release:
    """The release in an assembly's Datasets report, for a GFF3 that doesn't give it.

    The report's name is "Annotation submitted by <provider>", which gives no
    label, or the GFF3's `#!annotation-source` line, which is the label; NCBI's
    name can leave out the line's "RefSeq" after "NCBI".

    Raises:
        ValueError: The report doesn't give a provider and release date, names the
            annotation some other way, or counts other genes than these, leaving
            out transcripts that have no gene row.
    """
    info = report.get("annotation_info", {})
    name, provider = info.get("name"), info.get("provider")
    date = info.get("release_date")
    if not provider or not date:
        raise ValueError(
            f"NCBI doesn't give a provider and release date for {accession}'s annotation"
        )
    label = _label(accession, name, provider, annotation_source)
    counts = info.get("stats", {}).get("gene_counts", {})
    stated = Counter({kind: n for kind, n in counts.items() if kind != "total"})
    read = Counter(_gene_kind(gene) for gene in genes if gene.has_gene_row)
    if stated != read:
        raise ValueError(
            f"NCBI's gene counts for {accession} aren't the GFF3's:"
            f" {dict(stated)}, not {dict(read)}"
        )
    return Release(provider, label, datetime.date.fromisoformat(date))


def md5checksums_next_to(gff3: str) -> str:
    """Where NCBI lists the md5 of each file in a GFF3's folder."""
    folder, slash, _ = gff3.rpartition("/")
    return f"{folder}{slash}md5checksums.txt"


def check_md5(md5checksums: str, name: str, md5: str) -> None:
    """Check that an NCBI folder's md5checksums.txt lists a file with this md5.

    Raises:
        ValueError: It doesn't.
    """
    if f"{md5}  ./{name}" not in md5checksums.splitlines():
        raise ValueError(f"{name} isn't the file in NCBI's md5checksums.txt")


def fetch_dataset_report(accession: str) -> Dict[str, Any]:
    """An assembly's report from NCBI's Datasets API.

    Raises:
        ValueError: NCBI has no report for the accession.
        requests.RequestException: The request failed.
    """
    body = {"accessions": [accession], "filters": DATASET_REPORT_FILTERS}
    response = rate_limit_handler(
        lambda: requests.post(DATASET_REPORT_URL, json=body, timeout=120),
        retry_statuses=SERVER_BUSY,
    )
    reports: List[Dict[str, Any]] = response.json().get("reports", [])
    if not reports:
        raise ValueError(f"NCBI has no report for {accession}")
    return reports[0]


def find_release(
    accession: str, gff3: str, gff3_md5: str, annotation: Annotation
) -> Release:
    """The release of the annotation read from the GFF3 at a URL or path.

    If the GFF3 doesn't give it, the GFF3 must have NCBI's file name, and
    NCBI's md5checksums.txt beside it.

    Raises:
        ValueError: The header gives only part of it, or what NCBI says
            elsewhere is missing or doesn't match the GFF3.
        OSError: A request to NCBI failed, or a local GFF3 has no md5checksums.txt.
    """
    header = annotation.header
    if header.release_label is not None and header.release_date is not None:
        return Release(header.provider, header.release_label, header.release_date)
    if header.release_label is not None or header.release_date is not None:
        raise ValueError(
            "The GFF3 gives only part of its release"
            " (#!annotation-source, #!annotation-date)"
        )
    release = report_release(
        accession,
        fetch_dataset_report(accession),
        header.lines.get("annotation-source"),
        annotation.genes,
    )
    with open_source(md5checksums_next_to(gff3)) as fh:
        check_md5(fh.read().decode("utf-8"), gff3.rpartition("/")[2], gff3_md5)
    return release
