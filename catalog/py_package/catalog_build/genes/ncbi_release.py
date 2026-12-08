"""The release of an NCBI annotation: who provided it, its label and its dates.

They come from the GFF3's header. One without them, as from GenBank, gets them
from NCBI's Datasets API and from the files beside the GFF3, which are checked
against what was read (gene-reading-spec.md).
"""

import csv
import datetime
import hashlib
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import requests

from ..load.ncbi_api import (
    DATASET_REPORT_FILTERS,
    DATASET_REPORT_URL,
    rate_limit_handler,
)
from .check_against_ncbi_gtf import open_source
from .ncbi_gff3 import Annotation, Gene


@dataclass(frozen=True)
class Release:
    provider: Optional[str]
    label: Optional[str]
    date: datetime.date
    # The day the genes last changed; None for a release with a label.
    genes_as_of: Optional[datetime.date] = None


def _gene_kind(gene: Gene) -> str:
    # As a Datasets report's gene_counts has them.
    biotype = gene.biotype or ""
    if biotype in ("protein_coding", "other"):
        return biotype
    return "pseudogene" if "pseudogene" in biotype else "non_coding"


def submitted_annotation(
    accession: str, report: Dict[str, Any], genes: List[Gene]
) -> Tuple[str, datetime.date]:
    """The provider and release date in an assembly's Datasets report.

    Raises:
        ValueError: The report doesn't give them, names the annotation some other
            way than by its provider, or counts other genes than these.
    """
    info = report.get("annotation_info", {})
    name, provider = info.get("name"), info.get("provider")
    date = info.get("release_date")
    if not provider or not date:
        raise ValueError(
            f"NCBI doesn't give a provider and release date for {accession}'s annotation"
        )
    if name != f"Annotation submitted by {provider}":
        raise ValueError(
            f"NCBI names {accession}'s annotation {name!r}, not by its provider"
        )
    counts = info.get("stats", {}).get("gene_counts", {})
    stated = Counter({kind: n for kind, n in counts.items() if kind != "total"})
    read = Counter(_gene_kind(gene) for gene in genes)
    if stated != read:
        raise ValueError(
            f"NCBI's gene counts for {accession} aren't the GFF3's:"
            f" {dict(stated)}, not {dict(read)}"
        )
    return provider, datetime.date.fromisoformat(date)


def features_last_changed(accession: str, annotation_hashes: str) -> datetime.date:
    """The day in an annotation_hashes.txt on which any feature last changed.

    Raises:
        ValueError: The file isn't for this assembly.
    """
    rows = csv.DictReader(annotation_hashes.splitlines(), delimiter="\t")
    row = next(rows, None)
    if row is None or row["# Assembly accession"] != accession:
        raise ValueError(f"annotation_hashes.txt isn't for {accession}")
    # NCBI writes 2020-06-17 06:08:00 in some files and 2020/02/25 20:05:00 in others.
    day = row["Features last changed"].partition(" ")[0]
    return datetime.date.fromisoformat(day.replace("/", "-"))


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
        lambda: requests.post(DATASET_REPORT_URL, json=body, timeout=120)
    )
    reports: List[Dict[str, Any]] = response.json().get("reports", [])
    if not reports:
        raise ValueError(f"NCBI has no report for {accession}")
    return reports[0]


def _read_bytes(source: str) -> bytes:
    with open_source(source) as fh:
        return fh.read()


def find_release(
    accession: str, gff3: str, gff3_md5: str, annotation: Annotation
) -> Release:
    """The release of the annotation read from the GFF3 at a URL or path.

    If the GFF3 doesn't give it, the GFF3 must have NCBI's file name, and
    NCBI's md5checksums.txt and annotation_hashes.txt beside it.

    Raises:
        ValueError: The header gives only part of it, or what NCBI says
            elsewhere is missing or doesn't match the GFF3.
        OSError: A request to NCBI failed, or a file beside a local GFF3 is missing.
    """
    header = annotation.header
    if header.release_label is not None and header.release_date is not None:
        return Release(header.provider, header.release_label, header.release_date)
    if header.release_label is not None or header.release_date is not None:
        raise ValueError(
            "The GFF3 doesn't give its release (#!annotation-source, #!annotation-date)"
        )
    provider, date = submitted_annotation(
        accession, fetch_dataset_report(accession), annotation.genes
    )
    folder, slash, name = gff3.rpartition("/")
    md5checksums = _read_bytes(f"{folder}{slash}md5checksums.txt").decode("utf-8")
    annotation_hashes = _read_bytes(f"{folder}{slash}annotation_hashes.txt")
    check_md5(md5checksums, name, gff3_md5)
    check_md5(
        md5checksums,
        "annotation_hashes.txt",
        hashlib.md5(annotation_hashes).hexdigest(),
    )
    genes_as_of = features_last_changed(accession, annotation_hashes.decode("utf-8"))
    return Release(provider, None, date, genes_as_of)
