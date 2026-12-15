"""Read an NCBI GFF3 (RefSeq or GenBank) into genes, their transcripts and coding
sequences.

The rules, and the cases rejected until decided, are in gene-reading-spec.md
beside this file.
"""

import datetime
import re
import sys
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import unquote

GENE_TYPES = {"gene", "pseudogene"}

# Rows skipped when they have no parent: the types seen in catalog files that
# aren't gene, transcript, exon or CDS records. Any other top-level row rejects
# the file, so a transcript or CDS outside a gene can't be dropped. The type is
# compared as written: T. vaginalis's file has `terminal%2Cinverted`.
OTHER_TOP_LEVEL_TYPES = {
    "binding_site",
    "biological_region",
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
    "transcript",
}

# Rows straight under a gene that aren't read, as NCBI's GTF has none of them;
# _check_gene_parts checks them.
GENE_PART_TYPES = {"exon", "intron"}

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


@dataclass(frozen=True)
class CodingSequence:
    """A CDS straight under a gene, with no transcript row between them."""

    # The GFF3 `ID` its CDS rows share.
    row_id: str
    # Its rows' `protein_id` and `product`; a pseudogene's often have neither.
    protein_accession: Optional[str]
    protein_product: Optional[str]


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

    @property
    def label(self) -> str:
        """What the gene is called: its locus tag, else its name."""
        label = self.locus_tag or self.name
        assert label is not None  # _new_gene requires one of them
        return label


@dataclass
class Annotation:
    header: Header
    genes: List[Gene]


def _parse_attributes(text: str) -> Dict[str, List[str]]:
    # Split on the separators before decoding, so an encoded comma (%2C) in a
    # product stays part of its value.
    attributes: Dict[str, List[str]] = {}
    for pair in text.strip().split(";"):
        if not pair:
            continue
        if "=" not in pair:
            raise ValueError(f"An attribute without a value: {pair}")
        key, value = pair.split("=", 1)
        if key in attributes:
            raise ValueError(f"An attribute given twice in one row: {key}")
        attributes[key] = [unquote(v) for v in value.split(",")]
    return attributes


def one_value(attributes: Dict[str, List[str]], key: str) -> Optional[str]:
    """An attribute read as one value: None if absent, an error if it has several.

    Parent, Dbxref and old_locus_tag are lists, and are read as lists.
    """
    values = attributes.get(key)
    if not values:
        return None
    if len(values) > 1:
        raise ValueError(f"An attribute with more than one value: {key}={values}")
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
        raise ValueError(f"{owner}'s CDS rows don't all name the same protein")
    if len(pairs) > 1:
        raise ValueError(f"{owner}'s CDS rows don't all name the same product")
    return next(iter(pairs))


def _is_inside(location: Location, gene: Gene) -> bool:
    return (
        location.seq_name == gene.location.seq_name
        and location.strand == gene.location.strand
        and gene.location.start <= location.start
        and location.end <= gene.location.end
    )


# A row's sequence, start, end and strand, to compare two rows' places.
Span = Tuple[str, int, int, str]


def span(location: Location) -> Span:
    """Where a row is, as a key: its sequence, start, end and strand."""
    return (location.seq_name, location.start, location.end, location.strand)


def _check_gene_parts(
    gene: Gene,
    parts: Dict[str, List[Location]],
    exon_spans: Set[Span],
) -> None:
    """Check the exon and intron rows straight under a gene (GENE_PART_TYPES).

    Raises:
        ValueError: A row lies outside the gene; or an exon row is no exon of
            the gene's transcripts; or the gene has exon rows, no transcript,
            and isn't a pseudogene with no CDS rows.
    """
    for row_type, locations in parts.items():
        if not all(_is_inside(location, gene) for location in locations):
            raise ValueError(f"A {row_type} row is outside its gene {gene.row_id}")
    exons = parts.get("exon", [])
    if not exons:
        return
    if gene.transcripts:
        if any(span(exon) not in exon_spans for exon in exons):
            raise ValueError(
                f"Gene {gene.row_id} has an exon row straight under it that is"
                " none of its transcripts' exons"
            )
    elif gene.biotype != "pseudogene" or gene.coding_sequences:
        raise ValueError(
            f"Gene {gene.row_id} has an exon row straight under it, no transcript,"
            " and isn't a pseudogene without CDS rows"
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


def _new_gene(row_id: str, attributes: Dict[str, List[str]], location: Location):
    locus_tag = one_value(attributes, "locus_tag")
    name = one_value(attributes, "Name")
    if locus_tag is None and name is None:
        raise ValueError(f"Gene row {row_id} has no locus_tag or Name")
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
    )


def read_ncbi_gff3(lines: Iterable[str]) -> Annotation:
    """Read an NCBI GFF3's lines into its genes, in file order.

    Raises:
        ValueError: The file breaks a rule in gene-reading-spec.md.
    """
    header = Header()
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
    # The protein and product each transcript's CDS rows name.
    cds: Dict[str, Set[CdsPair]] = {}
    # The same for the CDS rows straight under each gene, by their own row ID,
    # and where those rows are.
    gene_cds: Dict[str, Dict[str, Set[CdsPair]]] = {}
    gene_cds_locations: Dict[str, List[Location]] = {}
    # The locus tag and location of each skipped sequence_feature with a locus tag.
    features: List[Tuple[str, Location]] = []
    # Where the exon rows of each gene's transcripts are, by gene row ID, and
    # the rows of GENE_PART_TYPES straight under each gene, by type, which
    # those are checked against.
    transcript_exons: Dict[str, Set[Span]] = {}
    gene_parts: Dict[str, Dict[str, List[Location]]] = {}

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
        if strand not in ("+", "-"):
            raise ValueError(f"A row whose strand isn't + or -: {line}")
        attributes = _parse_attributes(attribute_text)
        row_id = one_value(attributes, "ID")
        if row_id:
            row_types[row_id] = row_type
        location = Location(seq_name, int(start), int(end), strand)

        if row_type in GENE_TYPES:
            if row_id is None:
                raise ValueError(f"A {row_type} row has no ID: {line}")
            gene = genes.get(row_id)
            if gene is None:
                genes[row_id] = _new_gene(row_id, attributes, location)
                gene_attribute_text[row_id] = attribute_text
            elif (gene.location.seq_name, gene.location.strand) != (
                location.seq_name,
                location.strand,
            ):
                raise ValueError(
                    f"Gene {row_id} has rows on more than one sequence or strand"
                )
            elif attribute_text != gene_attribute_text[row_id]:
                raise ValueError(f"Gene {row_id}'s rows give different attributes")
            else:
                # One gene written as several rows, one per piece (NCBI marks
                # it is_ordered): its location runs from the first piece to
                # the last.
                gene.location.start = min(gene.location.start, location.start)
                gene.location.end = max(gene.location.end, location.end)
            continue

        parents = attributes.get("Parent", [])
        if not parents:
            if row_type not in OTHER_TOP_LEVEL_TYPES:
                raise ValueError(
                    f"A {row_type} row has no gene parent, and {row_type} isn't a"
                    f" top-level type the reader skips (spec section 2, step 8): {line}"
                )
            if row_type == "sequence_feature":
                locus_tag = one_value(attributes, "locus_tag")
                if locus_tag is not None:
                    features.append((locus_tag, location))
            continue
        for parent in parents:
            if parent not in row_types:
                raise ValueError(f"A {row_type} row comes before its parent {parent}")
        if len(parents) > 1 and any(parent in genes for parent in parents):
            raise ValueError(f"A {row_type} row has more than one gene parent: {line}")
        for parent in parents:
            if parent in genes:
                gene = genes[parent]
                if row_type in GENE_PART_TYPES:
                    gene_parts.setdefault(parent, {}).setdefault(row_type, []).append(
                        location
                    )
                    continue
                if row_type != "CDS" and row_type not in TRANSCRIPT_TYPES:
                    raise ValueError(
                        f"Gene {parent} has a {row_type} row straight under it"
                    )
                if row_id is None:
                    raise ValueError(f"A {row_type} row of {parent} has no ID")
                if row_type == "CDS":
                    gene_cds.setdefault(parent, {}).setdefault(row_id, set()).add(
                        _cds_pair(attributes)
                    )
                    gene_cds_locations.setdefault(parent, []).append(location)
                    continue
                if row_id in transcripts:
                    raise ValueError(f"Transcript {row_id} is written as several rows")
                transcripts[row_id] = Transcript(
                    row_id=row_id,
                    transcript_id=one_value(attributes, "transcript_id"),
                    biotype=row_type,
                    location=location,
                    transcript_product=one_value(attributes, "product"),
                    orig_transcript_id=one_value(attributes, "orig_transcript_id"),
                )
                gene.transcripts.append(transcripts[row_id])
                transcript_genes[row_id] = parent
            elif parent not in transcripts:
                raise ValueError(
                    f"A {row_type} row is under {row_types[parent]} {parent},"
                    " not a gene or transcript"
                )
            elif row_type == "CDS":
                cds.setdefault(parent, set()).add(_cds_pair(attributes))
            elif row_type == "exon":
                transcript_exons.setdefault(transcript_genes[parent], set()).add(
                    span(location)
                )
            else:
                raise ValueError(
                    f"Transcript {parent} has a row of type {row_type} under it"
                )

    if not genes:
        raise ValueError("The GFF3 has no genes")
    for row_id, pairs in cds.items():
        transcript = transcripts[row_id]
        transcript.protein_accession, transcript.protein_product = one_cds_pair(
            f"Transcript {row_id}", pairs
        )
    for gene_row_id, by_cds in gene_cds.items():
        gene = genes[gene_row_id]
        if gene.transcripts:
            raise ValueError(
                f"Gene {gene_row_id} has CDS rows straight under it beside a transcript"
            )
        if not all(_is_inside(loc, gene) for loc in gene_cds_locations[gene_row_id]):
            raise ValueError(f"A CDS row is outside its gene {gene_row_id}")
        gene.coding_sequences = [
            CodingSequence(row_id, *one_cds_pair(f"CDS {row_id}", pairs))
            for row_id, pairs in by_cds.items()
        ]
    for gene_row_id, parts in gene_parts.items():
        _check_gene_parts(
            genes[gene_row_id], parts, transcript_exons.get(gene_row_id, set())
        )
    for gene in genes.values():
        if not (
            gene.transcripts
            or gene.coding_sequences
            or gene.biotype == "pseudogene"
            or (gene.biotype == "other" and (gene.locus_tag, gene.location) in features)
        ):
            raise ValueError(f"Gene {gene.row_id} has no transcript or CDS rows")
        for transcript in gene.transcripts:
            if not _is_inside(transcript.location, gene):
                raise ValueError(
                    f"Transcript {transcript.row_id} is outside its gene {gene.row_id}"
                )
        # NCBI's convention: the Name is the symbol, else the locus tag.
        expected = "symbol" if gene.symbol else "locus tag"
        if gene.name is not None and gene.name != (gene.symbol or gene.locus_tag):
            raise ValueError(
                f"Gene {gene.row_id}'s Name {gene.name} isn't its {expected}"
            )

    return Annotation(header=header, genes=list(genes.values()))
