import copy
import dataclasses
import gzip
import io
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import urllib3
from catalog_build.genes import check_against_ncbi_gtf as check
from catalog_build.genes.check_against_ncbi_gtf import (
    compare,
    compare_files,
    main,
    read_ncbi_gtf,
)
from catalog_build.genes.ncbi_gff3 import Location, Transcript, read_ncbi_gff3

CASES = Path(__file__).parent / "data" / "ncbi_cases"


# The fixtures the reader reads (spec section 3); the rest it rejects.
READABLE_CASES = [
    "pfalciparum_3d7",
    "pfalciparum_3d7_products_differ",
    "pfalciparum_3d7_three_transcripts",
    "pfalciparum_3d7_transcripts_differ",
    "aedes_genes_sharing_a_name",
    "calbicans_wrong_locus_tag",
    "candersoni_frameshift_gene",
    "ccayetanensis_pseudogene_exons",
    "cdeuterogattii_rnas",
    "dengue_protein_pieces",
    "feline_calicivirus_protein_pieces",
    "hiv1_signal_peptide",
    "influenza_a_protein_pieces",
    "coprinopsis_gnl_transcript_id",
    "ctetani_gene_over_the_origin",
    "culex_mitochondrion_rnas",
    "ecuniculi_trnas_without_genes",
    "eintestinalis_exons_beside_an_mrna",
    "fgraminearum_utrs_under_a_gene",
    "lelongisporus_frameshift_gene",
    "marburg_coding_dna_by_protein",
    "metapneumovirus_two_proteins",
    "mtuberculosis_shared_protein_accession",
    "papillomavirus_signals_under_a_gene",
    "parainfluenza_wrong_ncbi_gene_id",
    "pargentipes_coding_dna_by_gene_id",
    "paeruginosa_empty_pseudogene",
    "pleurotus_mrna_without_gene",
    "povale_gene_in_several_rows",
    "pvivax_p01_cds_under_a_gene",
    "pvivax_p01_centromere",
    "raustralis_gene_over_the_origin",
    "sarscov2_protein_pieces",
    "scerevisiae_small_rnas",
    "streptobacillus_rows_outside_genes",
    "tbrucei_pseudogenes_named_by_location",
    "vesivirus_proteins_under_a_cds",
    "vitrella_genes_sharing_a_locus_tag",
    "ylipolytica_introns_under_a_gene",
]


def read_files(name):
    with open(CASES / f"{name}.gff3", encoding="utf-8") as fh:
        annotation = read_ncbi_gff3(fh)
    with open(CASES / f"{name}.gtf", encoding="utf-8") as fh:
        return annotation, read_ncbi_gtf(fh)


def read_pair(name):
    annotation, gtf = read_files(name)
    return annotation.genes, gtf.genes


@pytest.mark.parametrize("name", READABLE_CASES)
def test_reader_agrees_with_ncbi_gtf(name):
    annotation, gtf = read_files(name)
    assert len(annotation.genes) == len(gtf.genes)
    assert compare_files(annotation, gtf) == {}


# C. tetani's CTC_RS14370 runs from 73941, over the origin of a plasmid of 74082
# bases, to 140. The GFF3 ends it at 74222; the GTF gives it two rows.
OVER_THE_ORIGIN = CASES / "ctetani_gene_over_the_origin.gff3"


def _over_the_origin_differences(gff3_change=("", ""), gtf_change=("", "")):
    gff3 = OVER_THE_ORIGIN.read_text(encoding="utf-8")
    gtf = OVER_THE_ORIGIN.with_suffix(".gtf").read_text(encoding="utf-8")
    assert gff3_change[0] in gff3 and gtf_change[0] in gtf
    return compare_files(
        read_ncbi_gff3(gff3.replace(*gff3_change).splitlines()),
        read_ncbi_gtf(gtf.replace(*gtf_change).splitlines()),
    )


NOT_PAIRED = {
    "only in the GFF3": ["CTC_RS14370"],
    "only in the GTF": ["CTC_RS14370"],
}


def test_a_gene_past_the_end_of_a_sequence_not_marked_circular_is_a_difference():
    assert _over_the_origin_differences() == {}
    change = ("Is_circular=true;", "")
    assert _over_the_origin_differences(gff3_change=change) == NOT_PAIRED


@pytest.mark.parametrize(
    "change",
    [
        # The first row stops a base before the end of the sequence.
        ("gene\t73941\t74082", "gene\t73941\t74081"),
        # The second starts a base after the origin.
        ("gene\t1\t140", "gene\t2\t140"),
    ],
)
def test_gtf_rows_that_do_not_meet_at_the_origin_are_a_difference(change):
    assert _over_the_origin_differences(gtf_change=change) == NOT_PAIRED


def test_a_gene_both_files_write_in_two_pieces_agrees_on_a_circular_sequence():
    # Made up: the pieces are at the sequence's two ends, and the GFF3's gene
    # runs from the first to the last, not over the origin.
    gff3 = [
        "NC_1.1\tRefSeq\tregion\t1\t90\t.\t+\t.\tID=NC_1.1:1..90;Is_circular=true",
        "NC_1.1\tRefSeq\tgene\t1\t20\t.\t+\t.\tID=gene-A;locus_tag=A",
        "NC_1.1\tRefSeq\tgene\t61\t90\t.\t+\t.\tID=gene-A;locus_tag=A",
        "NC_1.1\tRefSeq\tCDS\t1\t20\t.\t+\t0\tID=cds-P;Parent=gene-A;protein_id=P.1",
    ]
    gtf = [
        'NC_1.1\tRefSeq\tgene\t1\t20\t.\t+\t.\tgene_id "A"; locus_tag "A";',
        'NC_1.1\tRefSeq\tgene\t61\t90\t.\t+\t.\tgene_id "A"; locus_tag "A";',
        'NC_1.1\tRefSeq\tCDS\t1\t20\t.\t+\t0\tgene_id "A";'
        ' transcript_id "unassigned_transcript_1"; protein_id "P.1";',
    ]
    annotation = read_ncbi_gff3(gff3)
    assert annotation.circular_lengths == {"NC_1.1": 90}
    assert compare_files(annotation, read_ncbi_gtf(gtf)) == {}


def test_differences_are_reported():
    genes, gtf_genes = read_pair("pfalciparum_3d7")
    genes[3].symbol = "AMA-1"
    genes[1].transcripts.pop()
    genes[0].location.end += 1
    assert compare(genes, gtf_genes) == {
        "transcripts": ["PF3D7_0105400"],
        "symbol": ["PF3D7_1133400"],
        "only in the GFF3": ["PF3D7_0100500"],
        "only in the GTF": ["PF3D7_0100500"],
    }


def test_proteins_swapped_between_transcripts_are_a_difference():
    # PF3D7_0105400's two mRNAs, each given the other's protein.
    genes, gtf_genes = read_pair("pfalciparum_3d7")
    first, second = genes[1].transcripts
    first.protein_accession, second.protein_accession = (
        second.protein_accession,
        first.protein_accession,
    )
    assert compare(genes, gtf_genes) == {"transcripts": ["PF3D7_0105400"]}


def test_a_coding_sequence_that_differs_is_reported():
    genes, gtf_genes = read_pair("pvivax_p01_cds_under_a_gene")
    _change_coding_sequence(genes[1], protein_accession="VUZ_WRONG.1")
    assert compare(genes, gtf_genes) == {"coding sequences": ["PVP01_0415800"]}


def test_a_coding_sequence_needs_cds_rows_in_the_gtf():
    # PVP01_0005470's CDS names no protein or product. Without its CDS row, its
    # start and stop codon rows are left.
    genes, _ = read_pair("pvivax_p01_cds_under_a_gene")
    lines = (CASES / "pvivax_p01_cds_under_a_gene.gtf").read_text().splitlines()
    kept = [x for x in lines if not ("\tCDS\t" in x and "PVP01_0005470" in x)]
    assert len(kept) == len(lines) - 1
    differences = compare(genes, read_ncbi_gtf(kept).genes)
    assert differences == {"coding sequences": ["PVP01_0005470"]}


def test_an_empty_gene_with_a_transcript_in_the_gtf_is_a_difference():
    genes, gtf_genes = read_pair("pvivax_p01_centromere")
    _, other_gtf_genes = read_pair("pvivax_p01_cds_under_a_gene")
    gtf_genes[0].transcripts = other_gtf_genes[0].transcripts
    assert compare(genes, gtf_genes) == {"transcripts": ["PVP01_CEN02"]}


def test_a_gtf_transcript_with_an_id_is_not_a_coding_sequence():
    # Made up: the GTF names the transcript the GFF3 doesn't have.
    genes, gtf_genes = read_pair("metapneumovirus_two_proteins")
    transcripts = gtf_genes[0].transcripts
    transcripts["XM_1.1"] = transcripts.pop("unassigned_transcript_5")
    assert compare(genes, gtf_genes) == {"coding sequences": ["D1Y22_gp5"]}


def test_products_swapped_between_transcripts_without_ids_are_a_difference():
    # The Aedes tRNAs have no transcript IDs, so they're matched as a set.
    genes, gtf_genes = read_pair("aedes_genes_sharing_a_name")
    genes[0].transcripts[0].transcript_product = "tRNA-Xyz"
    assert compare(genes, gtf_genes) == {"transcripts": ["Trnaa-ggc"]}


@pytest.mark.parametrize(
    "transcript_id, orig_transcript_id, gtf_names",
    [
        ("XM_001347979.2", None, ("XM_001347979.2",)),
        (
            None,
            "gnl|ASM:GCA_000002765|mrna.PF3D7_0100500-RA",
            ("gnl|ASM:GCA_000002765|mrna.PF3D7_0100500-RA", "mrna.PF3D7_0100500-RA"),
        ),
        ("gnl|WGS:ABCD|mrna.X-RA", None, ("gnl|WGS:ABCD|mrna.X-RA", "mrna.X-RA")),
        (None, "mrna|X-RA", ("mrna|X-RA",)),
        (None, None, ()),
    ],
)
def test_gtf_names_give_a_gnl_id_with_and_without_its_prefix(
    transcript_id, orig_transcript_id, gtf_names
):
    # NCBI's GTF writer drops the prefix (gtf_write_data.cpp), but some of
    # NCBI's GTFs keep it (Coprinopsis cinerea GCF_000182895.1).
    transcript = Transcript(
        row_id="rna-1",
        transcript_id=transcript_id,
        biotype="mRNA",
        location=Location("NC_004325.2", 1, 2, "+"),
        orig_transcript_id=orig_transcript_id,
    )
    assert check._gtf_names(transcript) == gtf_names


# 3D7's GTF drops the gnl| prefix of this pseudogene's transcript ID.
DROPPED = 'transcript_id "mrna.PF3D7_0100500-RA"'
KEPT = 'transcript_id "gnl|ASM:GCA_000002765|mrna.PF3D7_0100500-RA"'


def _3d7_gtf_lines():
    return (CASES / "pfalciparum_3d7.gtf").read_text(encoding="utf-8").splitlines(True)


def _3d7_differences(gtf_lines):
    with open(CASES / "pfalciparum_3d7.gff3", encoding="utf-8") as fh:
        annotation = read_ncbi_gff3(fh)
    return compare_files(annotation, read_ncbi_gtf(gtf_lines))


def test_a_gtf_with_a_gnl_id_both_with_and_without_its_prefix_is_a_difference():
    lines = _3d7_gtf_lines()
    lines += [line.replace(DROPPED, KEPT) for line in lines if DROPPED in line]
    assert _3d7_differences(lines) == {"transcripts": ["PF3D7_0100500"]}


def test_a_gnl_id_under_neither_form_is_a_difference():
    other = 'transcript_id "mrna.OTHER-RA"'
    lines = [line.replace(DROPPED, other) for line in _3d7_gtf_lines()]
    assert _3d7_differences(lines) == {"transcripts": ["PF3D7_0100500"]}


def test_headers_naming_another_release_are_a_difference():
    annotation, gtf = read_files("pfalciparum_3d7")
    assert compare_files(annotation, gtf) == {}
    gtf.header.lines["annotation-date"] = "09/19/2026"
    assert compare_files(annotation, gtf) == {"header": ["annotation-date"]}


def test_gtf_cds_rows_naming_different_proteins_fail():
    gtf = (CASES / "pfalciparum_3d7.gtf").read_text(encoding="utf-8")
    first_cds = next(line for line in gtf.splitlines() if "\tCDS\t" in line)
    changed = first_cds.replace('protein_id "', 'protein_id "WRONG')
    with pytest.raises(
        ValueError, match="GTF transcript .*CDS rows don't all name the same protein"
    ):
        read_ncbi_gtf([*gtf.splitlines(keepends=True), changed + "\n"])


def test_gtf_attribute_given_twice_fails():
    gtf = (CASES / "pfalciparum_3d7.gtf").read_text(encoding="utf-8")
    first_cds = next(line for line in gtf.splitlines() if "\tCDS\t" in line)
    changed = first_cds + ' protein_id "XP_WRONG.1";'
    with pytest.raises(ValueError, match="more than one value: protein_id"):
        read_ncbi_gtf([*gtf.splitlines(keepends=True), changed + "\n"])


def test_a_gtf_row_before_its_gene_row_fails():
    row = 'NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tgene_id "A"; transcript_id "T.1";\n'
    with pytest.raises(ValueError, match="GTF row for A comes before its gene row"):
        read_ncbi_gtf([row])


def test_an_unassigned_gene_spans_all_its_rows():
    # Made up, as in a GTF with no transcript rows: no row spans the gene.
    ids = 'gene_id "unassigned_gene_1"; transcript_id "unassigned_transcript_1";'
    rows = [
        f"NC_1.1\tRefSeq\texon\t20\t30\t.\t+\t.\t{ids}\n",
        f"NC_1.1\tRefSeq\texon\t1\t10\t.\t+\t.\t{ids}\n",
    ]
    [gene] = read_ncbi_gtf(rows).genes
    assert (gene.location.start, gene.location.end) == (1, 30)


def test_widening_an_unassigned_gene_leaves_its_transcript_as_written():
    # Made up: a row wider than the transcript row before it.
    ids = 'gene_id "unassigned_gene_1"; transcript_id "unassigned_transcript_1";'
    rows = [
        f"NC_1.1\tRefSeq\ttranscript\t10\t50\t.\t+\t.\t{ids}\n",
        f"NC_1.1\tRefSeq\texon\t1\t60\t.\t+\t.\t{ids}\n",
    ]
    [gene] = read_ncbi_gtf(rows).genes
    transcript = gene.transcripts["unassigned_transcript_1"].location
    assert (gene.location.start, gene.location.end) == (1, 60)
    assert (transcript.start, transcript.end) == (10, 50)


def test_main_reports_a_gff3_the_reader_refuses(capsys):
    name = CASES / "giardia_gene_on_two_strands"
    assert main([f"{name}.gff3", "--gtf", f"{name}.gtf"]) == 2
    assert "reader refused the GFF3" in capsys.readouterr().out


def test_main_exits_1_when_the_files_differ(capsys):
    gff3 = CASES / "pfalciparum_3d7.gff3"
    gtf = CASES / "pfalciparum_3d7_products_differ.gtf"
    assert main([str(gff3), "--gtf", str(gtf)]) == 1
    assert "only in the GFF3" in capsys.readouterr().out


def test_main_finds_the_gtf_next_to_the_gff3(capsys):
    assert main([str(CASES / "aedes_genes_sharing_a_name.gff3")]) == 0
    assert capsys.readouterr().out == "2 genes in the GFF3, 2 in the GTF\n"


@pytest.mark.parametrize("gzipped", [False, True])
def test_text_lines_reads_a_url_gzipped_or_not(monkeypatch, gzipped):
    # A urllib3 response, as requests streams it: it closes at its last byte.
    path = CASES / "aedes_genes_sharing_a_name.gtf"
    data = path.read_bytes()
    body = gzip.compress(data) if gzipped else data

    @contextmanager
    def get(url, **_):
        yield SimpleNamespace(
            raise_for_status=lambda: None,
            raw=urllib3.HTTPResponse(io.BytesIO(body), preload_content=False),
        )

    monkeypatch.setattr(check.requests, "get", get)
    lines = list(check.text_lines("https://example.org/x_genomic.gtf.gz"))
    assert "".join(lines) == data.decode("utf-8")


def test_gtf_next_to_needs_a_gff3_name():
    assert check.gtf_next_to("x_genomic.gff.gz") == "x_genomic.gtf.gz"
    with pytest.raises(ValueError, match="No GTF name"):
        check.gtf_next_to("x_genomic.gff.gz?download=1")


# Planted bugs: each breaks one gene's reading in one way, as a reader bug
# would. Each returns False when it can't apply to the gene.
def _swap(transcripts, field):
    pair = [t for t in transcripts if getattr(t, field)]
    if len(pair) < 2 or getattr(pair[0], field) == getattr(pair[1], field):
        return False
    a, b = getattr(pair[0], field), getattr(pair[1], field)
    setattr(pair[0], field, b)
    setattr(pair[1], field, a)
    return True


def _set(obj, field, value):
    if getattr(obj, field) == value:
        return False
    setattr(obj, field, value)
    return True


def _change_coding_sequence(gene, **changes):
    first, *rest = gene.coding_sequences
    changed = dataclasses.replace(first, **changes)
    gene.coding_sequences = [changed, *rest]
    return changed != first


def _swap_coding_sequence_proteins(gene):
    if len(gene.coding_sequences) < 2:
        return False
    a, b = gene.coding_sequences
    gene.coding_sequences = [
        dataclasses.replace(a, protein_accession=b.protein_accession),
        dataclasses.replace(b, protein_accession=a.protein_accession),
    ]
    return True


def _coding_sequence_to_transcript(gene):
    gene.transcripts = [
        Transcript(
            row_id=c.row_id,
            transcript_id=None,
            biotype="mRNA",
            location=gene.location,
            protein_accession=c.protein_accession,
            protein_product=c.protein_product,
        )
        for c in gene.coding_sequences
    ]
    gene.coding_sequences = []
    return True


def _swap_products(transcripts):
    for t in transcripts:
        if t.transcript_product != t.protein_product:
            t.transcript_product, t.protein_product = (
                t.protein_product,
                t.transcript_product,
            )
            return True
    return False


GENE_BUGS = {
    "locus tag changed": lambda g: _set(g, "locus_tag", "WRONG_1"),
    "symbol changed": lambda g: _set(g, "symbol", "WRONG"),
    "biotype changed": lambda g: _set(g, "biotype", "misc_RNA"),
    "NCBI Gene ID changed": lambda g: _set(g, "ncbi_gene_id", "1"),
    "old locus tag added": lambda g: g.old_locus_tags.append("WRONG.1") or True,
    "location shifted": lambda g: _set(g.location, "end", g.location.end + 1),
    "symbol dropped": lambda g: bool(g.symbol) and _set(g, "symbol", None),
    "locus tag dropped": lambda g: bool(g.locus_tag and g.name)
    and _set(g, "locus_tag", None),
    "NCBI Gene ID dropped": lambda g: bool(g.ncbi_gene_id)
    and _set(g, "ncbi_gene_id", None),
}

# Planted only in genes with transcripts.
TRANSCRIPT_BUGS = {
    "transcript dropped": lambda g: bool(g.transcripts.pop()),
    "transcript duplicated": lambda g: g.transcripts.append(
        copy.deepcopy(g.transcripts[0])
    )
    or True,
    "proteins swapped": lambda g: _swap(g.transcripts, "protein_accession"),
    "transcript products swapped": lambda g: _swap(g.transcripts, "transcript_product"),
    "protein products swapped": lambda g: _swap(g.transcripts, "protein_product"),
    "a transcript's two products swapped": lambda g: _swap_products(g.transcripts),
    "protein changed": lambda g: _set(
        g.transcripts[0], "protein_accession", "XP_WRONG.1"
    ),
    "transcript product changed": lambda g: _set(
        g.transcripts[0], "transcript_product", "wrong"
    ),
    "transcript ID changed": lambda g: g.transcripts[0].transcript_id is not None
    and _set(g.transcripts[0], "transcript_id", "XM_WRONG.1"),
    "transcript ID dropped": lambda g: g.transcripts[0].transcript_id is not None
    and _set(g.transcripts[0], "transcript_id", None),
    "transcript invented": lambda g: g.transcripts.append(
        dataclasses.replace(
            g.transcripts[0], row_id="rna-NEW", transcript_id="XM_NEW.1"
        )
    )
    or True,
    "transcript loses both its IDs": lambda g: g.transcripts[0].transcript_id
    is not None
    and _set(g.transcripts[0], "transcript_id", None)
    and _set(g.transcripts[0], "orig_transcript_id", None),
    "transcript biotype changed": lambda g: _set(
        g.transcripts[0], "biotype", "misc_RNA"
    ),
    "transcript location shifted": lambda g: _set(
        g.transcripts[0].location, "start", g.transcripts[0].location.start + 1
    ),
}

# Planted only in genes with coding sequences.
CODING_SEQUENCE_BUGS = {
    "coding sequence dropped": lambda g: bool(g.coding_sequences.pop()),
    "coding sequence duplicated": lambda g: g.coding_sequences.append(
        g.coding_sequences[0]
    )
    or True,
    "coding sequence's protein changed": lambda g: _change_coding_sequence(
        g, protein_accession="XP_WRONG.1"
    ),
    "coding sequence's protein dropped": lambda g: _change_coding_sequence(
        g, protein_accession=None
    ),
    "coding sequence's product changed": lambda g: _change_coding_sequence(
        g, protein_product="wrong"
    ),
    "coding sequences' proteins swapped": _swap_coding_sequence_proteins,
    "coding sequence read as a transcript": _coding_sequence_to_transcript,
}

PLANTED_BUGS = {**GENE_BUGS, **TRANSCRIPT_BUGS, **CODING_SEQUENCE_BUGS}


def _plant(bug, gene):
    if bug in TRANSCRIPT_BUGS and not gene.transcripts:
        return False
    # A gene the GFF3 gives no gene row is its one transcript; the reader never
    # makes one without it.
    if bug == "transcript dropped" and not gene.has_gene_row:
        return False
    if bug in CODING_SEQUENCE_BUGS and not gene.coding_sequences:
        return False
    return PLANTED_BUGS[bug](gene)


@pytest.mark.parametrize("bug", PLANTED_BUGS)
def test_check_catches_each_planted_bug_in_every_gene(bug):
    # Every gene of every readable fixture, where the bug can apply.
    planted, missed = 0, []
    for name in READABLE_CASES:
        count = len(read_files(name)[0].genes)
        for i in range(count):
            annotation, gtf = read_files(name)
            gene = annotation.genes[i]
            if not _plant(bug, gene):
                continue
            planted += 1
            if not compare_files(annotation, gtf):
                missed.append(f"{name}: {gene.label}")
    assert planted > 0
    assert missed == []
