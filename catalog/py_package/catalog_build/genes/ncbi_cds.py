"""Read the coding DNA NCBI publishes beside a GFF3, `_cds_from_genomic.fna.gz`.

It has one FASTA record for each coding sequence: its exons' coding parts, joined
and in the direction they are read. Which is used, and what is rejected, is in
gene-reading-spec.md.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Set, Tuple

from .ncbi_gff3 import Annotation, Gene, Location, Span, span

# Where a coding sequence is: its pieces, each a sequence, start, end and strand.
Place = Tuple[Span, ...]


@dataclass(frozen=True)
class CdsRecord:
    # The FASTA name: `lcl|NC_004325.2_cds_XP_001351540.1_1`.
    name: str
    # The header's `[location=…]`, on the sequence its name gives, as written.
    place: Place
    # None for a pseudogene's coding sequence.
    protein_accession: Optional[str]
    # The header's `[locus_tag=…]`, which chooses among genes with CDS rows at
    # one place; it can name the wrong gene, so it is used for nothing else.
    locus_tag: Optional[str]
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


# A range or one base, with `<` or `>` for a partial end: `<251869..252615`.
_RANGE = re.compile(r"[<>]?(\d+)(?:\.\.[<>]?(\d+))?")
_OPPOSITE = {"+": "-", "-": "+"}


def _pieces(text: str, seq_name: str, strand: str, at: int) -> Tuple[List[Span], int]:
    # The pieces of the location starting at `at`, and where it ends; raises
    # ValueError on anything but `complement(…)`, `join(…, …)` and ranges.
    for word in ("complement(", "join("):
        if text.startswith(word, at):
            inner = _OPPOSITE[strand] if word == "complement(" else strand
            pieces, at = _pieces(text, seq_name, inner, at + len(word))
            while word == "join(" and text.startswith(",", at):
                more, at = _pieces(text, seq_name, inner, at + 1)
                pieces += more
            if not text.startswith(")", at):
                raise ValueError(text)
            return pieces, at + 1
    match = _RANGE.match(text, at)
    if match is None:
        raise ValueError(text)
    start, end = int(match[1]), int(match[2] or match[1])
    if start > end:
        raise ValueError(text)
    return [(seq_name, start, end, strand)], match.end()


def _place(name: str, header: str) -> Place:
    seq_name = re.match(r"lcl\|(.+?)_cds_", name)
    location = _header_value(header, "location")
    if seq_name is None or location is None:
        raise ValueError(f"The coding DNA {name} doesn't give its location")
    unread = ValueError(
        f"The coding DNA {name} has a location the reader doesn't read: {location}"
    )
    try:
        pieces, end = _pieces(location, seq_name[1], "+", 0)
    except ValueError:
        raise unread from None
    if end != len(location):
        raise unread
    return tuple(pieces)


def _record(header: str, sequence: List[str]) -> CdsRecord:
    name = header[1:].split(maxsplit=1)[0]
    place = _place(name, header)
    if not sequence:
        raise ValueError(f"The coding DNA {name} has no bases")
    return CdsRecord(
        name,
        place,
        _header_value(header, "protein_id"),
        _header_value(header, "locus_tag"),
        "".join(sequence),
    )


def read_ncbi_cds(lines: Iterable[str]) -> List[CdsRecord]:
    """The records of an NCBI coding DNA file, in file order.

    Raises:
        ValueError: The file doesn't start with a record, or a record has no
            bases, or no location the reader reads: a `[location=…]` of
            `complement(…)`, `join(…)` and ranges, on the sequence named by
            the record's `lcl|<sequence>_cds_…` name.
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


def _key(place: Iterable[Span], circular_lengths: Mapping[str, int]) -> Place:
    # The pieces in order, with a GFF3 row's part past the end of a circular
    # sequence moved to its start, where the coding DNA's location puts it.
    pieces = []
    for seq_name, start, end, strand in place:
        length = circular_lengths.get(seq_name)
        if length is None or end <= length:
            pieces.append((seq_name, start, end, strand))
        elif start > length:
            pieces.append((seq_name, start - length, end - length, strand))
        else:
            pieces.append((seq_name, start, length, strand))
            pieces.append((seq_name, 1, end - length, strand))
    return tuple(sorted(pieces))


def _rows_place(rows: Iterable[Location]) -> Place:
    return tuple(span(row) for row in rows)


def _gff3_cds(annotation: Annotation) -> Dict[Tuple[Place, Optional[str]], Set[str]]:
    # The genes with CDS rows at each place, for each protein they name.
    genes: Dict[Tuple[Place, Optional[str]], Set[str]] = defaultdict(set)
    lengths = annotation.circular_lengths
    for gene in annotation.genes:
        for transcript in gene.transcripts:
            if transcript.cds_rows:
                place = _key(_rows_place(transcript.cds_rows), lengths)
                genes[place, transcript.protein_accession].add(gene.row_id)
        for coding in gene.coding_sequences:
            place = _key(_rows_place(coding.cds_rows), lengths)
            genes[place, coding.protein_accession].add(gene.row_id)
    return genes


def longest_coding_dna(
    annotation: Annotation, records: List[CdsRecord]
) -> Dict[str, str]:
    """Each gene's longest coding DNA, by the gene's GFF3 row ID.

    A record belongs to the gene with CDS rows at its location that name its
    protein (none, for a pseudogene's); if several genes do, to the one of
    them with its header's locus tag. The first in the file, if several are
    as long. A gene with none is left out.

    Raises:
        ValueError: A record isn't for exactly one gene, or a gene doesn't
            have the same proteins in the records as in the GFF3.
    """
    by_place = _gff3_cds(annotation)
    locus_tags = {gene.row_id: gene.locus_tag for gene in annotation.genes}
    of_gene: Dict[str, List[CdsRecord]] = defaultdict(list)
    for record in records:
        owners = by_place.get(
            (_key(record.place, annotation.circular_lengths), record.protein_accession),
            set(),
        )
        if not owners:
            raise ValueError(
                f"The coding DNA {record.name} matches no gene's CDS rows, by"
                " location and protein"
            )
        if len(owners) > 1:
            tagged = {
                o
                for o in owners
                if record.locus_tag is not None and locus_tags[o] == record.locus_tag
            }
            if len(tagged) != 1:
                raise ValueError(
                    f"The coding DNA {record.name} matches the CDS rows of"
                    f" {len(owners)} genes, by location and protein, and its"
                    f" locus tag {record.locus_tag} {len(tagged)} of them"
                )
            owners = tagged
        [owner] = owners
        of_gene[owner].append(record)
    for gene in annotation.genes:
        named = {r.protein_accession for r in of_gene.get(gene.row_id, [])} - {None}
        if named != _proteins(gene):
            raise ValueError(
                f"{gene.label}'s coding DNA isn't for the proteins in the GFF3"
            )
    return {
        row_id: max(gene_records, key=lambda record: len(record.dna)).dna
        for row_id, gene_records in of_gene.items()
    }
