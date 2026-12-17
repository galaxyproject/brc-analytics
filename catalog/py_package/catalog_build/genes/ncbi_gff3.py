"""Read an NCBI GFF3 (RefSeq or GenBank) into genes, their transcripts and coding
sequences.

The rules, and the cases rejected until decided, are in gene-reading-spec.md
beside this file.
"""

import datetime
import re
import sys
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import unquote

GENE_TYPES = {"gene", "pseudogene"}

# Rows skipped when they have no parent: the types seen in catalog files that
# aren't gene, transcript, exon or CDS records. A transcript with no parent is
# read as a gene of its own; any other top-level row rejects the file, so an
# exon or CDS outside a gene can't be dropped. The type is
# compared as written: T. vaginalis's file has `terminal%2Cinverted`.
OTHER_TOP_LEVEL_TYPES = {
    "binding_site",
    "biological_region",
    "CAAT_signal",
    "cDNA_match",
    "centromere",
    "D_loop",
    "direct_repeat",
    "enhancer",
    "five_prime_UTR",
    "gap",
    "intron",
    "inverted_repeat",
    "long_terminal_repeat",
    "match",
    "microsatellite",
    "minus_10_signal",
    "minus_35_signal",
    "mobile_genetic_element",
    "operon",
    "origin_of_replication",
    "polyA_signal_sequence",
    "polyA_site",
    "primer_binding_site",
    "promoter",
    "protein_binding_site",
    "region",
    "regulatory_region",
    "repeat_region",
    "ribosome_entry_site",
    "riboswitch",
    "sequence_alteration",
    "sequence_difference",
    "sequence_feature",
    "sequence_secondary_structure",
    "sequence_uncertainty",
    "stem_loop",
    "STS",
    "tandem_repeat",
    "TATA_box",
    "telomere",
    "terminal%2Cinverted",
    "terminator",
    "three_prime_UTR",
}

# Rows read as a gene's transcripts: the types seen under genes in catalog
# files. Any other row straight under a gene, but a CDS or one of
# GENE_PART_TYPES, rejects the file (spec: "Cases we reject").
TRANSCRIPT_TYPES = {
    "RNase_MRP_RNA",
    "RNase_P_RNA",
    "SRP_RNA",
    "Y_RNA",
    "antisense_RNA",
    "guide_RNA",
    "lnc_RNA",
    "lncRNA",
    "mRNA",
    "miRNA",
    "ncRNA",
    "piRNA",
    "pseudogenic_rRNA",
    "pseudogenic_tRNA",
    "rRNA",
    "scRNA",
    "scaRNA",
    "snRNA",
    "snoRNA",
    "telomerase_RNA",
    "tRNA",
    "tmRNA",
    "transcript",
}

# Rows straight under a gene that aren't read, as NCBI's GTF has none of them;
# _check_gene_parts checks them.
GENE_PART_TYPES = {
    "exon",
    "five_prime_UTR",
    "intron",
    "polyA_signal_sequence",
    "polyA_site",
    "regulatory_region",
    "ribosome_entry_site",
    "TATA_box",
    "terminator",
    "three_prime_UTR",
}

# Rows under a CDS read as pieces of its protein, which some viruses cut from
# one long protein. Any other row under a CDS rejects the file.
PROTEIN_PIECE_TYPES = {
    "mature_protein_region_of_CDS",
    "propeptide_region_of_CDS",
    "signal_peptide_region_of_CDS",
}

# The `Note`s that say why a gene has no transcript or CDS rows, as written.
FRAMESHIFT_NOTES = {"nonfunctional due to frameshift", "frameshift"}

# `#!annotation-source Community Annotation GCF_000002765.6-RS_2026_09`
_ANNOTATION_SOURCE = re.compile(
    r"^(?P<provider>.*\S)\s+GC[AF]_\d+\.\d+-(?P<release_label>\S+)$"
)


@dataclass
class Header:
    # Every `#!` line, key to value as written, for the GTF check and the
    # release (ncbi_release.py).
    lines: Dict[str, str] = field(default_factory=dict)
    genome_build_accession: Optional[str] = None
    provider: Optional[str] = None
    release_label: Optional[str] = None
    release_date: Optional[datetime.date] = None


@dataclass
class Location:
    seq_name: str
    start: int
    end: int
    strand: str


@dataclass(frozen=True)
class ProteinPiece:
    """A protein cut from a CDS's protein: rows under the CDS that share an `ID`."""

    row_id: str
    # Its rows' `protein_id`, `product` and `Note`, as written; at least one of
    # the first two is set.
    protein_accession: Optional[str]
    product: Optional[str]
    note: Optional[str]
    # From its rows' least start to their greatest end.
    location: Location


@dataclass
class Transcript:
    # The transcript row's GFF3 `ID`, and its `transcript_id`, which tRNA and
    # other RNA rows often don't have.
    row_id: str
    transcript_id: Optional[str]
    biotype: str
    location: Location
    # The `product` of the transcript row, and of its CDS rows (naming the
    # protein, the same on each), each as written; neither stands in for the
    # other.
    transcript_product: Optional[str] = None
    protein_accession: Optional[str] = None
    protein_product: Optional[str] = None
    # The submitter's ID (`gnl|ASM:GCA_000002765|mrna.PF3D7_0100500-RA`),
    # which NCBI's GTF names a transcript after when it has no transcript_id.
    # Read for the GTF check only; not stored.
    orig_transcript_id: Optional[str] = None
    # Its CDS rows' locations, as written, which place its coding DNA.
    cds_rows: List[Location] = field(default_factory=list)
    protein_pieces: List[ProteinPiece] = field(default_factory=list)


@dataclass(frozen=True)
class CodingSequence:
    """A CDS straight under a gene, with no transcript row between them."""

    # The GFF3 `ID` its CDS rows share.
    row_id: str
    # Its rows' `protein_id` and `product`; a pseudogene's often have neither.
    protein_accession: Optional[str]
    protein_product: Optional[str]
    # Its rows' locations, as written, which place its coding DNA.
    cds_rows: Tuple[Location, ...]
    protein_pieces: List[ProteinPiece] = field(default_factory=list)


@dataclass
class Gene:
    # The gene row's GFF3 `ID`: unique in the file, and shared by the rows of
    # one gene written as several rows.
    row_id: str
    # The `locus_tag`, `Name` and `gene` attributes, as written. NCBI's `Name`
    # is the symbol when the gene has one, else the locus tag; two genes can
    # share a locus tag or a name.
    locus_tag: Optional[str]
    name: Optional[str]
    symbol: Optional[str]
    biotype: Optional[str]
    location: Location
    ncbi_gene_id: Optional[str]
    old_locus_tags: List[str]
    # A gene has transcripts, coding sequences or neither, never both.
    transcripts: List[Transcript] = field(default_factory=list)
    coding_sequences: List[CodingSequence] = field(default_factory=list)
    # False for a transcript the file gives no gene: it is read as a gene of
    # its own, with no locus tag or name, and NCBI doesn't count it as a gene.
    has_gene_row: bool = True
    # The gene row's `Note`s, as written.
    notes: List[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        """What the gene is called: its locus tag, else its name, else its
        product (for a transcript the file gives no gene)."""
        label = self.locus_tag or self.name or _product(self)
        assert label is not None
        return label

    @property
    def frameshift_note(self) -> Optional[str]:
        """The gene's only note, if it is one of FRAMESHIFT_NOTES and the gene
        has no transcripts or coding sequences."""
        if self.transcripts or self.coding_sequences or len(self.notes) != 1:
            return None
        [note] = self.notes
        return note if note in FRAMESHIFT_NOTES else None


@dataclass
class Annotation:
    header: Header
    genes: List[Gene]
    # The length of each sequence the file marks as circular. A gene over its
    # origin ends past that length.
    circular_lengths: Dict[str, int]


class GffProblem(ValueError):
    """One problem in a GFF3: its kind, without the row's specifics, and its message."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class ProblemKind:
    kind: str
    count: int
    # The message of the first problem of this kind.
    example: str


class GffProblems(ValueError):
    """The problems a GFF3 reading listed, by kind, in order of first appearance."""

    def __init__(self, problems: List[ProblemKind]) -> None:
        kinds = "kind" if len(problems) == 1 else "kinds"
        lines = [f"The GFF3 has {len(problems)} {kinds} of problem:"]
        lines += [f"- {p.kind}: {p.count} (e.g. {p.example})" for p in problems]
        super().__init__("\n".join(lines))
        self.problems = problems


class _ProblemLog:
    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()
        self._first: Dict[str, str] = {}

    def add(self, problem: GffProblem) -> None:
        self._counts[problem.kind] += 1
        if problem.kind not in self._first:
            self._first[problem.kind] = str(problem)

    def __bool__(self) -> bool:
        return bool(self._counts)

    def kinds(self) -> List[ProblemKind]:
        return [
            ProblemKind(kind, count, self._first[kind])
            for kind, count in self._counts.items()
        ]


def _parse_attributes(
    text: str,
) -> Tuple[Dict[str, List[str]], Optional[GffProblem]]:
    # The attributes that can be read, and the first problem, if any: a pair
    # without a value is left out, and so is a key given again. The rest is still
    # read, so the rows under a row with a problem can be told apart.
    # Split on the separators before decoding, so an encoded comma (%2C) in a
    # product stays part of its value.
    attributes: Dict[str, List[str]] = {}
    problem: Optional[GffProblem] = None
    for pair in text.strip().split(";"):
        if not pair:
            continue
        if "=" not in pair:
            problem = problem or GffProblem(
                "An attribute without a value", f"An attribute without a value: {pair}"
            )
            continue
        key, value = pair.split("=", 1)
        if key in attributes:
            problem = problem or GffProblem(
                "An attribute given twice in one row",
                f"An attribute given twice in one row: {key}",
            )
            continue
        attributes[key] = [unquote(v) for v in value.split(",")]
    return attributes, problem


def one_value(attributes: Dict[str, List[str]], key: str) -> Optional[str]:
    """An attribute read as one value: None if absent, an error if it has several.

    Parent, Dbxref, old_locus_tag and Note are lists, and are read as lists.
    """
    values = attributes.get(key)
    if not values:
        return None
    if len(values) > 1:
        raise GffProblem(
            "An attribute with more than one value",
            f"An attribute with more than one value: {key}={values}",
        )
    return values[0]


# A CDS row's protein_id and product.
CdsPair = Tuple[Optional[str], Optional[str]]


def _cds_pair(attributes: Dict[str, List[str]]) -> CdsPair:
    return one_value(attributes, "protein_id"), one_value(attributes, "product")


def one_cds_pair(owner: str, pairs: Set[CdsPair]) -> CdsPair:
    """The protein and product that the CDS rows of one transcript or CDS all name.

    Raises:
        ValueError: The rows don't all name the same protein, or the same product.
    """
    if len({protein for protein, _ in pairs}) > 1:
        raise GffProblem(
            "CDS rows that don't all name the same protein",
            f"{owner}'s CDS rows don't all name the same protein",
        )
    if len(pairs) > 1:
        raise GffProblem(
            "CDS rows that don't all name the same product",
            f"{owner}'s CDS rows don't all name the same product",
        )
    return next(iter(pairs))


def _is_inside(location: Location, gene: Gene) -> bool:
    return _contains(span(gene.location), span(location))


# A row's sequence, start, end and strand, to compare two rows' places.
Span = Tuple[str, int, int, str]


def span(location: Location) -> Span:
    """Where a row is, as a key: its sequence, start, end and strand."""
    return (location.seq_name, location.start, location.end, location.strand)


def _contains(outer: Span, inner: Span) -> bool:
    seq_name, start, end, strand = outer
    inner_seq_name, inner_start, inner_end, inner_strand = inner
    return (seq_name, strand) == (inner_seq_name, inner_strand) and (
        start <= inner_start and inner_end <= end
    )


def _rows_disagree(row_id: str) -> GffProblem:
    return GffProblem(
        "A protein piece's rows disagree", f"Protein piece {row_id}'s rows disagree"
    )


def _add_protein_piece(
    pieces: Dict[str, ProteinPiece],
    row_type: str,
    row_id: Optional[str],
    attributes: Dict[str, List[str]],
    location: Location,
    cds_rows: List[Span],
    unnamed: Set[str],
) -> None:
    """Add a row under a CDS to the CDS's pieces, by row ID; skip one that names
    no protein accession or product, and add its ID to unnamed.

    Raises:
        GffProblem: The row has no ID or several Notes, isn't inside a row of
            its CDS, or disagrees with an earlier row of its piece, one that
            names nothing included.
    """
    if row_id is None:
        raise GffProblem(
            f"A {row_type} row has no ID",
            f"A {row_type} row has no ID: {span(location)}",
        )
    notes = attributes.get("Note", [])
    if len(notes) > 1:
        raise GffProblem(
            f"A {row_type} row has more than one Note",
            f"{row_type} row {row_id} has more than one Note",
        )
    if not any(_contains(cds_row, span(location)) for cds_row in cds_rows):
        raise GffProblem(
            f"A {row_type} row isn't inside a row of its CDS",
            f"{row_type} row {row_id} isn't inside a row of its CDS",
        )
    accession = one_value(attributes, "protein_id")
    product = one_value(attributes, "product")
    earlier = pieces.get(row_id)
    if accession is None and product is None:
        if earlier is not None:
            raise _rows_disagree(row_id)
        unnamed.add(row_id)
        return
    if row_id in unnamed:
        raise _rows_disagree(row_id)
    piece = ProteinPiece(row_id, accession, product, next(iter(notes), None), location)
    if earlier is None:
        pieces[row_id] = piece
        return
    if (accession, product, piece.note) != (
        earlier.protein_accession,
        earlier.product,
        earlier.note,
    ):
        raise _rows_disagree(row_id)
    # Rows inside one CDS share its sequence and strand.
    whole = Location(
        location.seq_name,
        min(earlier.location.start, location.start),
        max(earlier.location.end, location.end),
        location.strand,
    )
    pieces[row_id] = replace(earlier, location=whole)


def _pieces_of(
    owner: str,
    protein: Optional[str],
    cds_ids: Iterable[str],
    pieces: Dict[str, Dict[str, ProteinPiece]],
) -> List[ProteinPiece]:
    found = [piece for cds_id in cds_ids for piece in pieces.get(cds_id, {}).values()]
    if found and protein is None:
        raise GffProblem(
            "A CDS with protein pieces names no protein",
            f"{owner}'s CDS has protein pieces but names no protein",
        )
    return found


def _check_gene_parts(
    gene: Gene,
    parts: Dict[str, List[Location]],
    exon_spans: Set[Span],
) -> None:
    """Check the rows straight under a gene that aren't read (GENE_PART_TYPES).

    Raises:
        ValueError: A row lies outside the gene; or an exon row is no exon of
            the gene's transcripts; or the gene has exon rows, no transcript,
            and isn't a pseudogene with no CDS rows.
    """
    for row_type, locations in parts.items():
        if not all(_is_inside(location, gene) for location in locations):
            raise GffProblem(
                f"A {row_type} row is outside its gene",
                f"A {row_type} row is outside its gene {gene.row_id}",
            )
    exons = parts.get("exon", [])
    if not exons:
        return
    if gene.transcripts:
        if any(span(exon) not in exon_spans for exon in exons):
            raise GffProblem(
                "A gene has an exon row straight under it that is none of its"
                " transcripts' exons",
                f"Gene {gene.row_id} has an exon row straight under it that is"
                " none of its transcripts' exons",
            )
    elif gene.biotype != "pseudogene" or gene.coding_sequences:
        raise GffProblem(
            "A gene has an exon row straight under it, no transcript, and isn't a"
            " pseudogene without CDS rows",
            f"Gene {gene.row_id} has an exon row straight under it, no transcript,"
            " and isn't a pseudogene without CDS rows",
        )


def read_header_line(line: str, header: Header) -> None:
    """Read one `#!` line, as NCBI's GFF3 and GTF both write them, into header."""
    key, _, value = line[2:].partition(" ")
    value = value.strip()
    header.lines[key] = value
    if key == "genome-build-accession":
        header.genome_build_accession = value.rpartition(":")[2] or None
    elif key == "annotation-source":
        match = _ANNOTATION_SOURCE.match(value)
        header.provider = match.group("provider") if match else value or None
        header.release_label = match.group("release_label") if match else None
    elif key == "annotation-date":
        # Some have a time after the day: `12/10/2025 09:00:47`.
        day = value.partition(" ")[0]
        try:
            header.release_date = datetime.datetime.strptime(day, "%m/%d/%Y").date()
        except ValueError as exc:
            raise ValueError(
                f"An #!annotation-date that isn't a date: {value}"
            ) from exc


def _product(gene: Gene) -> Optional[str]:
    # For a gene with no gene row, which has one transcript; an mRNA's product
    # is often only on its CDS rows.
    transcript = gene.transcripts[0]
    return transcript.transcript_product or transcript.protein_product


def _shared_id(row_id: str) -> GffProblem:
    return GffProblem(
        "A gene row and a transcript with no gene parent share an ID",
        f"A gene row and a transcript with no gene parent share the ID {row_id}",
    )


def _add_transcript(
    transcripts: Dict[str, Transcript],
    row_id: str,
    row_type: str,
    attributes: Dict[str, List[str]],
    location: Location,
) -> Transcript:
    if row_id in transcripts:
        raise GffProblem(
            "A transcript is written as several rows",
            f"Transcript {row_id} is written as several rows",
        )
    transcripts[row_id] = Transcript(
        row_id=row_id,
        transcript_id=one_value(attributes, "transcript_id"),
        biotype=row_type,
        location=location,
        transcript_product=one_value(attributes, "product"),
        orig_transcript_id=one_value(attributes, "orig_transcript_id"),
    )
    return transcripts[row_id]


def _new_gene(row_id: str, attributes: Dict[str, List[str]], location: Location):
    locus_tag = one_value(attributes, "locus_tag")
    name = one_value(attributes, "Name")
    if locus_tag is None and name is None:
        raise GffProblem(
            "A gene row has no locus_tag or Name",
            f"Gene row {row_id} has no locus_tag or Name",
        )
    ncbi_gene_id = next(
        (
            xref.partition(":")[2]
            for xref in attributes.get("Dbxref", [])
            if xref.startswith("GeneID:")
        ),
        None,
    )
    return Gene(
        row_id=row_id,
        locus_tag=locus_tag,
        name=name,
        symbol=one_value(attributes, "gene"),
        biotype=one_value(attributes, "gene_biotype"),
        location=location,
        ncbi_gene_id=ncbi_gene_id,
        # NCBI encodes the commas between old locus tags (`%2C`), so they
        # arrive as one decoded value.
        old_locus_tags=[
            tag
            for value in attributes.get("old_locus_tag", [])
            for tag in value.split(",")
        ],
        notes=attributes.get("Note", []),
    )


def _with_their_genes(
    parents: List[str],
    transcript_genes: Dict[str, str],
    cds_genes: Dict[str, Set[str]],
) -> Set[str]:
    # The parents, and the genes of those that are transcripts or CDS rows, so
    # a row is skipped when a row of its gene failed after its parent was read.
    found = set(parents)
    for parent in parents:
        if parent in transcript_genes:
            found.add(transcript_genes[parent])
        found.update(cds_genes.get(parent, ()))
    return found


def _coordinate(text: str, line: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise GffProblem(
            "A row whose start or end isn't a whole number",
            f"A row whose start or end isn't a whole number: {line}",
        ) from None


def _coding_sequence(
    row_id: str,
    pairs: Set[CdsPair],
    rows: List[Location],
    pieces: Dict[str, Dict[str, ProteinPiece]],
) -> CodingSequence:
    accession, product = one_cds_pair(f"CDS {row_id}", pairs)
    protein_pieces = _pieces_of(f"CDS {row_id}", accession, [row_id], pieces)
    return CodingSequence(row_id, accession, product, tuple(rows), protein_pieces)


def _finish_gene(
    gene: Gene,
    cds: Dict[str, Set[CdsPair]],
    cds_rows: Dict[str, List[Location]],
    by_cds: Dict[str, Set[CdsPair]],
    by_cds_rows: Dict[str, List[Location]],
    parts: Dict[str, List[Location]],
    exon_spans: Set[Span],
    transcript_cds: Dict[str, List[str]],
    pieces: Dict[str, Dict[str, ProteinPiece]],
) -> None:
    # Name each transcript's protein, make the gene's coding sequences from the
    # CDS rows straight under it, give each its protein's pieces, and check
    # its GENE_PART_TYPES rows, raising
    # at the first problem: the gene's later checks are then skipped, so one
    # problem isn't listed twice.
    for transcript in gene.transcripts:
        pairs = cds.get(transcript.row_id)
        if pairs:
            transcript.protein_accession, transcript.protein_product = one_cds_pair(
                f"Transcript {transcript.row_id}", pairs
            )
            transcript.cds_rows = cds_rows[transcript.row_id]
        transcript.protein_pieces = _pieces_of(
            f"Transcript {transcript.row_id}",
            transcript.protein_accession,
            transcript_cds.get(transcript.row_id, []),
            pieces,
        )
    if by_cds:
        if gene.transcripts:
            raise GffProblem(
                "A gene has CDS rows straight under it beside a transcript",
                f"Gene {gene.row_id} has CDS rows straight under it beside a"
                " transcript",
            )
        if not all(
            _is_inside(location, gene)
            for locations in by_cds_rows.values()
            for location in locations
        ):
            raise GffProblem(
                "A CDS row is outside its gene",
                f"A CDS row is outside its gene {gene.row_id}",
            )
        gene.coding_sequences = [
            _coding_sequence(row_id, pairs, by_cds_rows[row_id], pieces)
            for row_id, pairs in by_cds.items()
        ]
    if parts:
        _check_gene_parts(gene, parts, exon_spans)


def _gene_problems(
    gene: Gene, features: List[Tuple[str, Location]]
) -> List[GffProblem]:
    problems = []
    if not gene.has_gene_row and _product(gene) is None:
        problems.append(
            GffProblem(
                "A transcript with no gene parent has no product",
                f"Transcript {gene.row_id} has no gene parent and no product",
            )
        )
    if not (
        gene.transcripts
        or gene.coding_sequences
        or gene.frameshift_note
        or gene.biotype == "pseudogene"
        or (gene.biotype == "other" and (gene.locus_tag, gene.location) in features)
    ):
        problems.append(
            GffProblem(
                "A gene has no transcript or CDS rows",
                f"Gene {gene.row_id} has no transcript or CDS rows",
            )
        )
    for transcript in gene.transcripts:
        if not _is_inside(transcript.location, gene):
            problems.append(
                GffProblem(
                    "A transcript is outside its gene",
                    f"Transcript {transcript.row_id} is outside its gene {gene.row_id}",
                )
            )
    # NCBI's convention: the Name is the symbol, else the locus tag.
    expected = "symbol" if gene.symbol else "locus tag"
    if gene.name is not None and gene.name != (gene.symbol or gene.locus_tag):
        problems.append(
            GffProblem(
                f"A gene's Name isn't its {expected}",
                f"Gene {gene.row_id}'s Name {gene.name} isn't its {expected}",
            )
        )
    return problems


def read_ncbi_gff3(lines: Iterable[str]) -> Annotation:
    """Read an NCBI GFF3's lines into its genes, in file order.

    Raises:
        GffProblems: The file breaks rules in gene-reading-spec.md; it lists
            every kind of problem, leaving out rows under a row that failed.
        ValueError: An unreadable #!annotation-date or a row without 9 columns,
            either of which stops the reading, or no genes and no other problem.
    """
    header = Header()
    circular_lengths: Dict[str, int] = {}
    # Keyed by GFF3 row ID.
    genes: Dict[str, Gene] = {}
    transcripts: Dict[str, Transcript] = {}
    # Each transcript's gene, by row ID.
    transcript_genes: Dict[str, str] = {}
    # The type of every row ID read so far, so a row (besides a gene) before its
    # parent, or under one that isn't a gene or transcript, is caught.
    row_types: Dict[str, str] = {}
    # The attributes of each gene's first row, which its other rows must repeat.
    gene_attribute_text: Dict[str, str] = {}
    # The protein and product each transcript's CDS rows name, and where those
    # rows are.
    cds: Dict[str, Set[CdsPair]] = {}
    cds_rows: Dict[str, List[Location]] = {}
    # The same for the CDS rows straight under each gene, by their own row ID.
    gene_cds: Dict[str, Dict[str, Set[CdsPair]]] = {}
    gene_cds_rows: Dict[str, Dict[str, List[Location]]] = {}
    # Where each CDS's rows are, by its row ID; the CDS rows under each
    # transcript, by row ID, in file order; and the protein pieces under each CDS.
    cds_row_spans: Dict[str, List[Span]] = {}
    transcript_cds: Dict[str, List[str]] = {}
    pieces: Dict[str, Dict[str, ProteinPiece]] = {}
    # The IDs of rows under a CDS that name no protein, and are skipped.
    unnamed_pieces: Set[str] = set()
    # The locus tag and location of each skipped sequence_feature with a locus tag.
    features: List[Tuple[str, Location]] = []
    # Where the exon rows of each gene's transcripts are, by gene row ID, and
    # the rows of GENE_PART_TYPES straight under each gene, by type, which
    # those are checked against.
    transcript_exons: Dict[str, Set[Span]] = {}
    gene_parts: Dict[str, Dict[str, List[Location]]] = {}
    problems = _ProblemLog()
    # The gene each CDS row with an ID belongs to, since rows can be under one.
    cds_genes: Dict[str, Set[str]] = {}
    # The IDs of rows that failed, or are under one that did, and the parents
    # of those rows: the genes they lead to aren't checked further. So aren't
    # the genes a failed sequence_feature may have explained: same locus tag,
    # sequence, start and end.
    failed: Set[str] = set()
    failed_parents: Set[str] = set()
    failed_features: Set[Tuple[str, str, str, str]] = set()

    for raw in lines:
        line = raw.rstrip("\n")
        if line.startswith("#!"):
            read_header_line(line, header)
            continue
        if not line or line.startswith("#"):
            continue
        columns = line.split("\t")
        if len(columns) != 9:
            raise ValueError(f"A row without 9 columns: {line}")
        seq_name, _, row_type, start, end, _, strand, _, attribute_text = columns
        # One string per sequence name, not one per row, as spans keep them.
        seq_name = sys.intern(seq_name)
        attributes, unparsed = _parse_attributes(attribute_text)
        parents = attributes.get("Parent", [])
        ids = attributes.get("ID", [])
        row_id = next(iter(ids), None)
        if failed and not failed.isdisjoint(
            _with_their_genes(parents, transcript_genes, cds_genes)
        ):
            failed.update(ids)
            failed_parents.update(parents)
            continue
        try:
            if unparsed:
                raise unparsed
            row_id = one_value(attributes, "ID")
            if strand not in ("+", "-"):
                raise GffProblem(
                    "A row whose strand isn't + or -",
                    f"A row whose strand isn't + or -: {line}",
                )
            if row_id:
                row_types[row_id] = row_type
            location = Location(
                seq_name, _coordinate(start, line), _coordinate(end, line), strand
            )

            if row_type in GENE_TYPES:
                if row_id is None:
                    raise GffProblem(
                        f"A {row_type} row has no ID",
                        f"A {row_type} row has no ID: {line}",
                    )
                gene = genes.get(row_id)
                if gene is None:
                    genes[row_id] = _new_gene(row_id, attributes, location)
                    gene_attribute_text[row_id] = attribute_text
                elif not gene.has_gene_row:
                    raise _shared_id(row_id)
                elif (gene.location.seq_name, gene.location.strand) != (
                    location.seq_name,
                    location.strand,
                ):
                    raise GffProblem(
                        "A gene has rows on more than one sequence or strand",
                        f"Gene {row_id} has rows on more than one sequence or strand",
                    )
                elif attribute_text != gene_attribute_text[row_id]:
                    raise GffProblem(
                        "A gene's rows give different attributes",
                        f"Gene {row_id}'s rows give different attributes",
                    )
                else:
                    # One gene written as several rows, one per piece (NCBI marks
                    # it is_ordered): its location runs from the first piece to
                    # the last.
                    gene.location.start = min(gene.location.start, location.start)
                    gene.location.end = max(gene.location.end, location.end)
                continue

            if not parents:
                if row_type in TRANSCRIPT_TYPES:
                    # Read as a gene of its own, as NCBI's GTF does (spec
                    # section 2, step 8).
                    if row_id is None:
                        raise GffProblem(
                            f"A {row_type} row with no gene parent has no ID",
                            f"A {row_type} row with no gene parent has no ID: {line}",
                        )
                    if row_id in genes and genes[row_id].has_gene_row:
                        raise _shared_id(row_id)
                    transcript = _add_transcript(
                        transcripts, row_id, row_type, attributes, location
                    )
                    genes[row_id] = Gene(
                        row_id=row_id,
                        locus_tag=None,
                        name=None,
                        symbol=None,
                        biotype=None,
                        location=location,
                        ncbi_gene_id=None,
                        old_locus_tags=[],
                        transcripts=[transcript],
                        has_gene_row=False,
                    )
                    transcript_genes[row_id] = row_id
                    continue
                if row_type not in OTHER_TOP_LEVEL_TYPES:
                    raise GffProblem(
                        f"A {row_type} row has no gene parent, and {row_type} isn't"
                        " a top-level type the reader skips (spec section 2, step 8)",
                        f"A {row_type} row has no gene parent, and {row_type} isn't a"
                        " top-level type the reader skips (spec section 2, step 8):"
                        f" {line}",
                    )
                if (
                    row_type == "region"
                    and one_value(attributes, "Is_circular") == "true"
                ):
                    circular_lengths[seq_name] = location.end
                if row_type == "sequence_feature":
                    locus_tag = one_value(attributes, "locus_tag")
                    if locus_tag is not None:
                        features.append((locus_tag, location))
                continue
            for parent in parents:
                if parent not in row_types:
                    raise GffProblem(
                        f"A {row_type} row comes before its parent",
                        f"A {row_type} row comes before its parent {parent}",
                    )
            if len(parents) > 1 and any(
                parent in genes and parent not in transcripts for parent in parents
            ):
                raise GffProblem(
                    f"A {row_type} row has more than one gene parent",
                    f"A {row_type} row has more than one gene parent: {line}",
                )
            for parent in parents:
                # A transcript the file gives no gene is also a gene (step 8),
                # so a parent that is a transcript is read as one first.
                if parent in transcripts:
                    if row_type == "CDS":
                        pair = _cds_pair(attributes)
                        cds.setdefault(parent, set()).add(pair)
                        cds_rows.setdefault(parent, []).append(location)
                        if row_id:
                            cds_genes.setdefault(row_id, set()).add(
                                transcript_genes[parent]
                            )
                            cds_row_spans.setdefault(row_id, []).append(span(location))
                            of_transcript = transcript_cds.setdefault(parent, [])
                            if row_id not in of_transcript:
                                of_transcript.append(row_id)
                    elif row_type == "exon":
                        transcript_exons.setdefault(
                            transcript_genes[parent], set()
                        ).add(span(location))
                    else:
                        raise GffProblem(
                            f"A transcript has a row of type {row_type} under it",
                            f"Transcript {parent} has a row of type {row_type} under it",
                        )
                elif parent in genes:
                    gene = genes[parent]
                    if row_type in GENE_PART_TYPES:
                        gene_parts.setdefault(parent, {}).setdefault(
                            row_type, []
                        ).append(location)
                        continue
                    if row_type != "CDS" and row_type not in TRANSCRIPT_TYPES:
                        raise GffProblem(
                            f"A gene has a {row_type} row straight under it",
                            f"Gene {parent} has a {row_type} row straight under it",
                        )
                    if row_id is None:
                        raise GffProblem(
                            f"A {row_type} row under a gene has no ID",
                            f"A {row_type} row of {parent} has no ID",
                        )
                    if row_type == "CDS":
                        pair = _cds_pair(attributes)
                        gene_cds.setdefault(parent, {}).setdefault(row_id, set()).add(
                            pair
                        )
                        gene_cds_rows.setdefault(parent, {}).setdefault(
                            row_id, []
                        ).append(location)
                        cds_genes.setdefault(row_id, set()).add(parent)
                        cds_row_spans.setdefault(row_id, []).append(span(location))
                        continue
                    gene.transcripts.append(
                        _add_transcript(
                            transcripts, row_id, row_type, attributes, location
                        )
                    )
                    transcript_genes[row_id] = parent
                elif row_types[parent] == "CDS" and row_type in PROTEIN_PIECE_TYPES:
                    _add_protein_piece(
                        pieces.setdefault(parent, {}),
                        row_type,
                        row_id,
                        attributes,
                        location,
                        cds_row_spans.get(parent, []),
                        unnamed_pieces,
                    )
                else:
                    raise GffProblem(
                        f"A {row_type} row is under a {row_types[parent]}, not a gene"
                        " or transcript",
                        f"A {row_type} row is under {row_types[parent]} {parent},"
                        " not a gene or transcript",
                    )
        except GffProblem as problem:
            problems.add(problem)
            failed.update(ids)
            failed_parents.update(parents)
            if row_type == "sequence_feature":
                failed_features.update(
                    (tag, seq_name, start, end)
                    for tag in attributes.get("locus_tag", [])
                )

    if not genes and not problems:
        raise ValueError("The GFF3 has no genes")
    leads = failed | failed_parents
    marked = {row_id for row_id in leads if row_id in genes}
    marked |= {
        transcript_genes[row_id] for row_id in leads if row_id in transcript_genes
    }
    marked.update(*(cds_genes[row_id] for row_id in leads if row_id in cds_genes))
    marked |= {
        g.row_id
        for g in genes.values()
        if (
            g.locus_tag,
            g.location.seq_name,
            str(g.location.start),
            str(g.location.end),
        )
        in failed_features
    }
    for gene in genes.values():
        if gene.row_id in marked:
            continue
        try:
            _finish_gene(
                gene,
                cds,
                cds_rows,
                gene_cds.get(gene.row_id, {}),
                gene_cds_rows.get(gene.row_id, {}),
                gene_parts.get(gene.row_id, {}),
                transcript_exons.get(gene.row_id, set()),
                transcript_cds,
                pieces,
            )
        except GffProblem as problem:
            problems.add(problem)
            continue
        for gene_problem in _gene_problems(gene, features):
            problems.add(gene_problem)
    if problems:
        raise GffProblems(problems.kinds())
    return Annotation(
        header=header, genes=list(genes.values()), circular_lengths=circular_lengths
    )
