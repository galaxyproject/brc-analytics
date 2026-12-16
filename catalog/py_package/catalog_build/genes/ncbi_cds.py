"""Read the coding DNA NCBI publishes beside a GFF3, `_cds_from_genomic.fna.gz`.

It has one FASTA record for each coding sequence: its exons' coding parts, joined
and in the direction they are read. Which is used, and what is rejected, is in
gene-reading-spec.md.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List, NamedTuple, Optional, Set

from .ncbi_gff3 import Gene

NCBI_GENE_ID = "NCBI Gene ID"
LOCUS_TAG = "locus tag"
PROTEIN_ACCESSION = "protein accession"


class GeneKey(NamedTuple):
    """What matches a coding sequence to its gene: its NCBI Gene ID, else its
    locus tag, else its protein accession (for a transcript with no gene)."""

    kind: str  # NCBI_GENE_ID, LOCUS_TAG or PROTEIN_ACCESSION
    value: str


@dataclass(frozen=True)
class CdsRecord:
    gene_key: GeneKey
    # The header's, checked against the gene's when it is matched by NCBI Gene ID.
    locus_tag: Optional[str]
    # None for a pseudogene's coding sequence.
    protein_accession: Optional[str]
    dna: str


def cds_next_to(gff3: str) -> str:
    """Where NCBI puts the coding DNA beside a GFF3: `x_genomic.gff.gz` →
    `x_cds_from_genomic.fna.gz`.

    Raises:
        ValueError: The GFF3's name doesn't end in .gff, .gff3 or either with .gz.
    """
    cds = re.sub(r"(_genomic)?\.gff3?(\.gz)?$", r"_cds_from_genomic.fna\2", gff3)
    if cds == gff3:
        raise ValueError(
            f"No coding DNA file name for {gff3}: it doesn't end in .gff, .gff3 or"
            " either with .gz"
        )
    return cds


def _header_value(header: str, key: str) -> Optional[str]:
    # `>lcl|… [locus_tag=PVP01_0415800] [protein_id=VUZ93809.1] [gbkey=CDS]`
    match = re.search(rf"\[{key}=([^\]]+)\]", header)
    return match[1] if match else None


def _ncbi_gene_id(name: str, header: str) -> Optional[str]:
    # `[db_xref=GeneID:132265040]`; the value can list other databases' IDs too.
    xrefs = (_header_value(header, "db_xref") or "").split(",")
    gene_ids = [
        xref.removeprefix("GeneID:") for xref in xrefs if xref.startswith("GeneID:")
    ]
    if len(gene_ids) > 1:
        raise ValueError(f"The coding DNA {name} has {len(gene_ids)} NCBI Gene IDs")
    return gene_ids[0] if gene_ids else None


def _gene_key(name: str, header: str) -> GeneKey:
    ncbi_gene_id = _ncbi_gene_id(name, header)
    if ncbi_gene_id is not None:
        return GeneKey(NCBI_GENE_ID, ncbi_gene_id)
    locus_tag = _header_value(header, "locus_tag")
    if locus_tag is not None:
        return GeneKey(LOCUS_TAG, locus_tag)
    protein_accession = _header_value(header, "protein_id")
    if protein_accession is not None:
        return GeneKey(PROTEIN_ACCESSION, protein_accession)
    raise ValueError(
        f"The coding DNA {name} has no NCBI Gene ID, locus tag or protein accession"
    )


def _record(header: str, sequence: List[str]) -> CdsRecord:
    name = header[1:].split(maxsplit=1)[0]
    gene_key = _gene_key(name, header)
    if not sequence:
        raise ValueError(f"The coding DNA {name} has no bases")
    return CdsRecord(
        gene_key,
        _header_value(header, "locus_tag"),
        _header_value(header, "protein_id"),
        "".join(sequence),
    )


def read_ncbi_cds(lines: Iterable[str]) -> List[CdsRecord]:
    """The records of an NCBI coding DNA file, in file order.

    Raises:
        ValueError: The file doesn't start with a record, or a record has no
            NCBI Gene ID, locus tag or protein accession, several NCBI Gene IDs,
            or no bases.
    """
    records: List[CdsRecord] = []
    header: Optional[str] = None
    sequence: List[str] = []
    for line in map(str.strip, lines):
        if line.startswith(">"):
            if header is not None:
                records.append(_record(header, sequence))
            header, sequence = line, []
        elif header is None:
            raise ValueError("The coding DNA file doesn't start with a FASTA record")
        elif line:
            sequence.append(line)
    if header is not None:
        records.append(_record(header, sequence))
    return records


def _proteins(gene: Gene) -> Set[str]:
    accessions = [t.protein_accession for t in gene.transcripts]
    accessions += [c.protein_accession for c in gene.coding_sequences]
    return {accession for accession in accessions if accession}


def longest_coding_dna(genes: List[Gene], records: List[CdsRecord]) -> Dict[str, str]:
    """Each gene's longest coding DNA, by the gene's GFF3 row ID.

    The first in the file, if several are as long. A gene with none is left out.

    Raises:
        ValueError: A record's gene key isn't exactly one gene's, its locus tag
            isn't that gene's, or a gene doesn't have the same proteins in the
            records as in the GFF3.
    """
    proteins = {gene.row_id: _proteins(gene) for gene in genes}
    by_key: Dict[GeneKey, List[Gene]] = defaultdict(list)
    for gene in genes:
        if gene.ncbi_gene_id is not None:
            by_key[GeneKey(NCBI_GENE_ID, gene.ncbi_gene_id)].append(gene)
        if gene.locus_tag is not None:
            by_key[GeneKey(LOCUS_TAG, gene.locus_tag)].append(gene)
        if not gene.has_gene_row:
            for accession in proteins[gene.row_id]:
                by_key[GeneKey(PROTEIN_ACCESSION, accession)].append(gene)
    of_gene: Dict[str, List[CdsRecord]] = defaultdict(list)
    for record in records:
        kind, value = record.gene_key
        owners = by_key.get(record.gene_key, [])
        if len(owners) != 1:
            raise ValueError(
                f"Coding DNA is for {value}, the {kind} of {len(owners)} genes"
            )
        if record.locus_tag is not None and record.locus_tag != owners[0].locus_tag:
            raise ValueError(
                f"Coding DNA for {value}, the {kind} of {owners[0].label}, gives"
                f" the locus tag {record.locus_tag}"
            )
        of_gene[owners[0].row_id].append(record)
    for gene in genes:
        stated = {r.protein_accession for r in of_gene.get(gene.row_id, [])} - {None}
        if stated != proteins[gene.row_id]:
            raise ValueError(
                f"{gene.label}'s coding DNA isn't for the proteins in the GFF3"
            )
    return {
        row_id: max(gene_records, key=lambda record: len(record.dna)).dna
        for row_id, gene_records in of_gene.items()
    }
