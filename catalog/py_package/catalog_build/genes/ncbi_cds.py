"""Read the coding DNA NCBI publishes beside a GFF3, `_cds_from_genomic.fna.gz`.

It has one FASTA record for each coding sequence: its exons' coding parts, joined
and in the direction they are read. Which is used, and what is rejected, is in
gene-reading-spec.md.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set

from .ncbi_gff3 import Gene


@dataclass(frozen=True)
class CdsRecord:
    locus_tag: str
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


def _record(header: str, sequence: List[str]) -> CdsRecord:
    name = header[1:].split(maxsplit=1)[0]
    locus_tag = _header_value(header, "locus_tag")
    if locus_tag is None:
        raise ValueError(f"The coding DNA {name} has no locus tag")
    if not sequence:
        raise ValueError(f"The coding DNA {name} has no bases")
    return CdsRecord(locus_tag, _header_value(header, "protein_id"), "".join(sequence))


def read_ncbi_cds(lines: Iterable[str]) -> List[CdsRecord]:
    """The records of an NCBI coding DNA file, in file order.

    Raises:
        ValueError: The file doesn't start with a record, or a record has no
            locus tag or no bases.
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
        ValueError: A record's locus tag isn't exactly one gene's, or a gene
            doesn't have the same proteins in the records as in the GFF3.
    """
    by_locus_tag: Dict[Optional[str], List[Gene]] = defaultdict(list)
    for gene in genes:
        by_locus_tag[gene.locus_tag].append(gene)
    of_gene: Dict[str, List[CdsRecord]] = defaultdict(list)
    for record in records:
        owners = by_locus_tag.get(record.locus_tag, [])
        if len(owners) != 1:
            raise ValueError(
                f"Coding DNA is for {record.locus_tag}, the locus tag of"
                f" {len(owners)} genes"
            )
        of_gene[owners[0].row_id].append(record)
    for gene in genes:
        stated = {r.protein_accession for r in of_gene.get(gene.row_id, [])} - {None}
        if stated != _proteins(gene):
            raise ValueError(
                f"{gene.label}'s coding DNA isn't for the proteins in the GFF3"
            )
    return {
        row_id: max(gene_records, key=lambda record: len(record.dna)).dna
        for row_id, gene_records in of_gene.items()
    }
