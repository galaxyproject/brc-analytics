from dataclasses import replace
from pathlib import Path

import pytest
from catalog_build.genes.ncbi_cds import (
    cds_next_to,
    longest_coding_dna,
    read_ncbi_cds,
)
from catalog_build.genes.ncbi_gff3 import read_ncbi_gff3

CASES = Path(__file__).parent / "data" / "ncbi_cases"


def read_case(name):
    gff3 = CASES / f"{name}.gff3"
    with open(gff3, encoding="utf-8") as fh:
        annotation = read_ncbi_gff3(fh)
    with open(cds_next_to(str(gff3)), encoding="utf-8") as fh:
        return annotation, read_ncbi_cds(fh)


def record(protein, dna="ATG", location="1..90", seq="NC_1.1", locus_tag=None):
    protein_id = f" [protein_id={protein}]" if protein else ""
    tag = f" [locus_tag={locus_tag}]" if locus_tag else ""
    [one] = read_ncbi_cds(
        [f">lcl|{seq}_cds_{protein}_1{tag}{protein_id} [location={location}]", dna]
    )
    return one


@pytest.mark.parametrize(
    "gff3, cds",
    [
        (
            "https://x/GCA_1.1_A_genomic.gff.gz",
            "https://x/GCA_1.1_A_cds_from_genomic.fna.gz",
        ),
        ("a/pvivax.gff3", "a/pvivax_cds_from_genomic.fna"),
    ],
)
def test_cds_next_to(gff3, cds):
    assert cds_next_to(gff3) == cds


def test_cds_next_to_needs_a_gff3_name():
    with pytest.raises(ValueError, match="No coding DNA file name for x.gtf.gz"):
        cds_next_to("x.gtf.gz")


def test_records_are_read_as_written():
    _, records = read_case("pvivax_p01_cds_under_a_gene")
    [pvs230] = [r for r in records if r.protein_accession == "VUZ93809.1"]
    assert pvs230.name == "lcl|LT635615.1_cds_VUZ93809.1_821"
    assert pvs230.place == (("LT635615.1", 636087, 644264, "-"),)
    assert len(pvs230.dna) == 8178
    assert pvs230.dna.startswith("ATGGGGAAGCTCGCTAAGTTG")
    assert pvs230.dna.endswith("CGCGGGGGGTGA")


@pytest.mark.parametrize(
    "location, place",
    [
        ("1..90", [(1, 90, "+")]),
        # 3D7's PF3D7_0105400.
        (
            "complement(join(226681..226871,227075..227285))",
            [(226681, 226871, "-"), (227075, 227285, "-")],
        ),
        # Partial at either end, as C. albicans' MGQ_05265 is.
        ("<251869..252615", [(251869, 252615, "+")]),
        ("complement(1..>90)", [(1, 90, "-")]),
        # One base, and pieces on both strands.
        ("join(1..10,10)", [(1, 10, "+"), (10, 10, "+")]),
        ("join(complement(5..10),20..30)", [(5, 10, "-"), (20, 30, "+")]),
    ],
)
def test_locations_are_read(location, place):
    assert record("P1.1", location=location).place == tuple(
        ("NC_1.1", *piece) for piece in place
    )


@pytest.mark.parametrize(
    "lines, reason",
    [
        (["<html>"], "doesn't start with a FASTA record"),
        ([">lcl|A_cds_1 [protein_id=P1.1]", "ATG"], "lcl.A_cds_1 doesn't give"),
        ([">A [location=1..90]", "ATG"], "A doesn't give its location"),
        (
            [">lcl|A_cds_1 [location=1..90]", ">lcl|B_cds_2 [location=1..90]", "ATG"],
            "lcl.A_cds_1 has no bases",
        ),
        ([">lcl|A_cds_1 [location=1..90]"], "lcl.A_cds_1 has no bases"),
    ],
)
def test_rejected_files(lines, reason):
    with pytest.raises(ValueError, match=reason):
        read_ncbi_cds(lines)


@pytest.mark.parametrize(
    "location",
    ["order(1..10,20..30)", "1^2", "X_1.1:1..90", "join(1..10", "90..1", "1..90)"],
)
def test_a_location_the_reader_doesnt_read_is_rejected(location):
    with pytest.raises(ValueError, match="a location the reader doesn't read"):
        record("P1.1", location=location)


def test_coding_dna_that_names_no_protein_is_matched_by_location():
    annotation, records = read_case("pvivax_p01_cds_under_a_gene")
    pseudogenes = {
        "gene-" + r.name.split("_cds_")[1].rpartition("_")[0]: r.dna
        for r in records
        if r.protein_accession is None
    }
    assert set(pseudogenes) == {"gene-PVP01_1201100", "gene-PVP01_0005470"}
    assert pseudogenes.items() <= longest_coding_dna(annotation, records).items()


def test_a_gene_with_two_proteins_gets_the_longer():
    # P. argentipes (GCF_947086385.1): two proteins, 732 and 759 bases.
    annotation, records = read_case("pargentipes_coding_dna_by_gene_id")
    [longer] = [r.dna for r in records if r.protein_accession == "XP_059612551.1"]
    assert len(longer) == 759
    assert longest_coding_dna(annotation, records) == {"gene-LOC132259030": longer}


def test_a_header_with_another_genes_locus_tag_is_matched_by_location():
    # C. albicans (GCA_000784495.1): KHC30673.1's header gives MGQ_05265, and
    # its CDS rows are in the gene that overlaps it, MGQ_05266.
    annotation, records = read_case("calbicans_wrong_locus_tag")
    assert longest_coding_dna(annotation, records) == {
        "gene-MGQ_05265": records[0].dna,
        "gene-MGQ_05266": records[1].dna,
    }


def test_a_header_with_only_a_protein_is_matched_by_location():
    # Marburg virus (GCA_031121995.1): its genes have no locus tag.
    annotation, records = read_case("marburg_coding_dna_by_protein")
    assert longest_coding_dna(annotation, records) == {"gene-VP40": records[0].dna}


def test_a_header_with_another_genes_ncbi_gene_id_is_matched_by_location():
    # Human parainfluenza virus 1 (GCF_000848705.1): the C gene lies inside the P
    # gene, and its protein NP_604436.1's header gives P's Gene ID and locus tag.
    annotation, records = read_case("parainfluenza_wrong_ncbi_gene_id")
    assert longest_coding_dna(annotation, records) == {
        "gene-Hpv1gp02": records[0].dna,
        "gene-Hpv1gp04": records[1].dna,
    }


def test_coding_dna_for_a_protein_two_genes_share_is_matched_by_location():
    # M. tuberculosis (GCF_963525475.1): two genes make WP_003404278.1, from the
    # same DNA, so one record's is changed here to tell them apart.
    annotation, [first, second] = read_case("mtuberculosis_shared_protein_accession")
    assert first.protein_accession == second.protein_accession == "WP_003404278.1"
    records = [first, replace(second, dna="ATGTAA")]
    assert longest_coding_dna(annotation, records) == {
        "gene-R2K14_RS04325": first.dna,
        "gene-R2K14_RS16700": "ATGTAA",
    }


def test_a_transcript_with_no_gene_is_matched_by_location():
    # P. ostreatus (GCF_014466165.1): a mitochondrial mRNA with no gene.
    annotation, records = read_case("pleurotus_mrna_without_gene")
    assert longest_coding_dna(annotation, records) == {
        "rna-NC_009905.1:154..3768": records[0].dna
    }


def test_a_gene_without_coding_dna_is_left_out():
    annotation, records = read_case("pfalciparum_3d7")
    dna = longest_coding_dna(annotation, records)
    assert {g.locus_tag for g in annotation.genes if g.row_id not in dna} == {
        "PF3D7_0100500",
        "PF3D7_0203500",
    }


GENE = "NC_1.1\tRefSeq\tgene\t{1}\t{2}\t.\t+\t.\tID=gene-{0};locus_tag={0}"
CDS = (
    "NC_1.1\tRefSeq\tCDS\t{2}\t{3}\t.\t+\t0\tID=cds-{1};Parent=gene-{0};protein_id={1}"
)
PSEUDO_CDS = "NC_1.1\tRefSeq\tCDS\t1\t90\t.\t+\t0\tID=cds-{0};Parent=gene-{0}"


def annotation_of(*rows):
    return read_ncbi_gff3(rows)


# Two proteins from the same place, as a RefSeq gene's transcripts that differ
# only outside their coding sequence give.
TWO_PROTEINS = annotation_of(
    GENE.format("A", 1, 90),
    CDS.format("A", "P1.1", 1, 90),
    CDS.format("A", "P2.1", 1, 90),
)


@pytest.mark.parametrize(
    "first, second, used",
    [
        ("ATGTAA", "ATG", "ATGTAA"),
        ("ATG", "ATGTAA", "ATGTAA"),
        # As long as each other: the first, though the second sorts higher.
        ("ATGTAA", "TTGTAA", "ATGTAA"),
        ("TTGTAA", "ATGTAA", "TTGTAA"),
    ],
)
def test_the_longest_is_used(first, second, used):
    records = [record("P1.1", first), record("P2.1", second)]
    assert longest_coding_dna(TWO_PROTEINS, records) == {"gene-A": used}


def test_coding_dna_with_no_ids_is_matched_by_location():
    # As GCA_013339685.2's pseudogenes' headers give: no NCBI Gene ID, locus
    # tag or protein accession.
    annotation = annotation_of(GENE.format("A", 1, 90), PSEUDO_CDS.format("A"))
    assert longest_coding_dna(annotation, [record(None)]) == {"gene-A": "ATG"}


@pytest.mark.parametrize(
    "location, protein",
    [
        # Elsewhere, on another strand, or in more pieces.
        ("1..91", "P1.1"),
        ("complement(1..90)", "P1.1"),
        ("join(1..45,46..90)", "P1.1"),
        # The right place, another protein.
        ("1..90", "P3.1"),
        ("1..90", None),
    ],
)
def test_coding_dna_at_no_cds_for_its_protein_is_rejected(location, protein):
    with pytest.raises(ValueError, match="matches no gene's CDS rows"):
        longest_coding_dna(TWO_PROTEINS, [record(protein, location=location)])


def test_coding_dna_on_another_sequence_is_rejected():
    with pytest.raises(ValueError, match="matches no gene's CDS rows"):
        longest_coding_dna(TWO_PROTEINS, [record("P1.1", seq="NC_2.1")])


def test_coding_dna_at_two_genes_cds_is_matched_by_locus_tag():
    # S. bovis (GCA_944470425.2): two pseudogenes whose mRNAs start 19 bases
    # apart have CDS rows at one place, and neither names a protein.
    annotation, records = read_case("sbovis_pseudogenes_at_one_place")
    assert [r.locus_tag for r in records] == ["SBOV1_LOCUS351", "SBOV1_LOCUS352"]
    assert records[0].place == records[1].place
    records[1] = replace(records[1], dna="ATG")
    assert longest_coding_dna(annotation, records) == {
        "gene-SBOV1_LOCUS351": records[0].dna,
        "gene-SBOV1_LOCUS352": "ATG",
    }


@pytest.mark.parametrize("locus_tag", [None, "C", "A-2"])
def test_coding_dna_at_two_genes_cds_without_their_locus_tag_is_rejected(locus_tag):
    # The locus tag only chooses among the genes at the place: C is no gene's,
    # and A-2 is a gene's elsewhere.
    annotation = annotation_of(
        GENE.format("A", 1, 90),
        CDS.format("A", "P1.1", 1, 90),
        GENE.format("B", 1, 90),
        CDS.format("B", "P1.1", 1, 90),
        GENE.format("A-2", 91, 180),
        CDS.format("A-2", "P2.1", 91, 180),
    )
    with pytest.raises(ValueError, match="matches the CDS rows of 2 genes.*0 of them"):
        longest_coding_dna(annotation, [record("P1.1", locus_tag=locus_tag)])


def test_coding_dna_without_a_locus_tag_doesnt_choose_a_gene_without_one():
    # An mRNA with no gene has no locus tag, and neither has the header.
    annotation = annotation_of(
        PARENTLESS_MRNA,
        "NC_1.1\tRefSeq\tCDS\t1\t90\t.\t+\t0\tID=cds-X;Parent=rna-X;"
        "protein_id=P1.1;product=a protein",
        GENE.format("B", 1, 90),
        CDS.format("B", "P1.1", 1, 90),
    )
    with pytest.raises(ValueError, match="2 genes.*locus tag None 0 of them"):
        longest_coding_dna(annotation, [record("P1.1")])


def test_coding_dna_at_two_genes_cds_with_one_locus_tag_is_rejected():
    annotation = annotation_of(
        "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-A;locus_tag=A",
        CDS.format("A", "P1.1", 1, 90),
        "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-A2;locus_tag=A",
        "NC_1.1\tRefSeq\tCDS\t1\t90\t.\t+\t0\tID=cds-x;Parent=gene-A2;protein_id=P1.1",
    )
    with pytest.raises(ValueError, match="2 genes.*locus tag A 2 of them"):
        longest_coding_dna(annotation, [record("P1.1", locus_tag="A")])


def test_a_protein_without_coding_dna_is_rejected():
    with pytest.raises(ValueError, match="A's coding DNA isn't for the proteins"):
        longest_coding_dna(TWO_PROTEINS, [record("P1.1")])


PARENTLESS_MRNA = "NC_1.1\tRefSeq\tmRNA\t1\t90\t.\t+\t.\tID=rna-X"


CIRCULAR = "NC_1.1\tRefSeq\tregion\t1\t100\t.\t+\t.\tID=NC_1.1:1..100;Is_circular=true"


@pytest.mark.parametrize(
    "cds_rows, location",
    [
        # The GFF3 runs a CDS over the origin past the sequence's end, where
        # the coding DNA joins its two parts.
        ([(91, 110)], "join(91..100,1..10)"),
        ([(91, 100), (101, 110)], "join(91..100,1..10)"),
        ([(81, 85), (91, 110)], "join(81..85,91..100,1..10)"),
    ],
)
def test_coding_dna_over_the_origin_is_matched(cds_rows, location):
    annotation = annotation_of(
        CIRCULAR,
        GENE.format("A", 81, 110),
        *(CDS.format("A", "P1.1", start, end) for start, end in cds_rows),
    )
    records = [record("P1.1", location=location)]
    assert longest_coding_dna(annotation, records) == {"gene-A": "ATG"}


def test_coding_dna_that_names_only_its_location_is_matched_by_it():
    # T. brucei TREU927 (GCF_000002445.2): pseudogene mRNAs with no gene, whose
    # coding DNA gives no Gene ID, locus tag or protein, one in seven pieces.
    annotation, records = read_case("tbrucei_pseudogenes_named_by_location")
    assert [(r.locus_tag, r.protein_accession) for r in records] == [(None, None)] * 2
    assert len(records[1].place) == 7
    assert longest_coding_dna(annotation, records) == {
        "rna-NC_008409.1:50428..52205": records[0].dna,
        "rna-NC_008409.1:1058269..1059325": records[1].dna,
    }


def test_coding_dna_missing_a_piece_of_its_cds_rows_is_rejected():
    annotation, records = read_case("tbrucei_pseudogenes_named_by_location")
    records[1] = replace(records[1], place=records[1].place[1:])
    with pytest.raises(ValueError, match="matches no gene's CDS rows"):
        longest_coding_dna(annotation, records)
