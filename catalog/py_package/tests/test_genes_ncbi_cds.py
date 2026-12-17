from pathlib import Path

import pytest
from catalog_build.genes.ncbi_cds import (
    LOCUS_TAG,
    NCBI_GENE_ID,
    PROTEIN_ACCESSION,
    CdsRecord,
    GeneKey,
    cds_next_to,
    longest_coding_dna,
    read_ncbi_cds,
)
from catalog_build.genes.ncbi_gff3 import read_ncbi_gff3

CASES = Path(__file__).parent / "data" / "ncbi_cases"


def tag(locus_tag):
    return GeneKey(LOCUS_TAG, locus_tag)


def read_case(name):
    gff3 = CASES / f"{name}.gff3"
    with open(gff3, encoding="utf-8") as fh:
        genes = read_ncbi_gff3(fh).genes
    with open(cds_next_to(str(gff3)), encoding="utf-8") as fh:
        return genes, read_ncbi_cds(fh)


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
    [pvs230] = [r for r in records if r.gene_key == tag("PVP01_0415800")]
    assert pvs230.protein_accession == "VUZ93809.1"
    assert len(pvs230.dna) == 8178
    assert pvs230.dna.startswith("ATGGGGAAGCTCGCTAAGTTG")
    assert pvs230.dna.endswith("CGCGGGGGGTGA")


def test_coding_dna_that_names_no_protein_is_kept():
    genes, records = read_case("pvivax_p01_cds_under_a_gene")
    pseudogenes = {
        f"gene-{r.gene_key.value}": r.dna
        for r in records
        if r.protein_accession is None
    }
    assert set(pseudogenes) == {"gene-PVP01_1201100", "gene-PVP01_0005470"}
    assert pseudogenes.items() <= longest_coding_dna(genes, records).items()


def test_ncbis_own_annotation_is_matched_by_ncbi_gene_id():
    # P. argentipes (GCF_947086385.1): no locus tags; two proteins, 732 and
    # 759 bases.
    genes, records = read_case("pargentipes_coding_dna_by_gene_id")
    assert {r.gene_key for r in records} == {GeneKey(NCBI_GENE_ID, "132259030")}
    [longer] = [r.dna for r in records if r.protein_accession == "XP_059612551.1"]
    assert len(longer) == 759
    assert longest_coding_dna(genes, records) == {"gene-LOC132259030": longer}


def test_a_gene_without_coding_dna_is_left_out():
    genes, records = read_case("pfalciparum_3d7")
    dna = longest_coding_dna(genes, records)
    assert {g.locus_tag for g in genes if g.row_id not in dna} == {
        "PF3D7_0100500",
        "PF3D7_0203500",
    }


@pytest.mark.parametrize(
    "lines, reason",
    [
        (["<html>"], "doesn't start with a FASTA record"),
        (
            [">lcl|A [protein=a protein]", "ATG"],
            "lcl.A has no NCBI Gene ID, locus tag or protein accession",
        ),
        (
            [">lcl|A [db_xref=GeneID:1,GeneID:2]", "ATG"],
            "lcl.A has 2 NCBI Gene IDs",
        ),
        ([">lcl|A [locus_tag=A]", ">lcl|B [locus_tag=B]", "ATG"], "lcl.A has no bases"),
        ([">lcl|A [locus_tag=A]"], "lcl.A has no bases"),
    ],
)
def test_rejected_files(lines, reason):
    with pytest.raises(ValueError, match=reason):
        read_ncbi_cds(lines)


GENE = "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-{0};locus_tag={1}"
GENE_WITH_ID = GENE + ";Dbxref=GeneID:{2}"
CDS = "NC_1.1\tRefSeq\tCDS\t1\t90\t.\t+\t0\tID=cds-{1};Parent=gene-{0};protein_id={1}"


def genes_with(*rows):
    return read_ncbi_gff3(rows).genes


TWO_PROTEINS = genes_with(
    GENE.format("A", "A"), CDS.format("A", "P1.1"), CDS.format("A", "P2.1")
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
    records = [
        CdsRecord(tag("A"), "A", "P1.1", first),
        CdsRecord(tag("A"), "A", "P2.1", second),
    ]
    assert longest_coding_dna(TWO_PROTEINS, records) == {"gene-A": used}


def test_coding_dna_for_an_unknown_gene_is_rejected():
    records = [CdsRecord(tag("B"), "B", "P1.1", "ATG")]
    with pytest.raises(ValueError, match="for B, the locus tag of 0 genes"):
        longest_coding_dna(TWO_PROTEINS, records)


def test_coding_dna_for_a_locus_tag_two_genes_share_is_rejected():
    genes = genes_with(
        GENE.format("A", "A"),
        CDS.format("A", "P1.1"),
        GENE.format("A-2", "A"),
        CDS.format("A-2", "P2.1"),
    )
    records = [
        CdsRecord(tag("A"), "A", "P1.1", "ATG"),
        CdsRecord(tag("A"), "A", "P2.1", "ATG"),
    ]
    with pytest.raises(ValueError, match="for A, the locus tag of 2 genes"):
        longest_coding_dna(genes, records)


@pytest.mark.parametrize(
    "proteins", [["P1.1"], ["P1.1", "P2.2"], ["P1.1", "P2.1", "P3.1"], []]
)
def test_coding_dna_for_other_proteins_is_rejected(proteins):
    records = [CdsRecord(tag("A"), "A", protein, "ATG") for protein in proteins]
    with pytest.raises(ValueError, match="A's coding DNA isn't for the proteins"):
        longest_coding_dna(TWO_PROTEINS, records)


def test_the_ncbi_gene_id_is_found_among_other_references():
    [record] = read_ncbi_cds([">lcl|A [db_xref=CCDS:CCDS1.1,GeneID:79501]", "ATG"])
    assert record.gene_key == GeneKey(NCBI_GENE_ID, "79501")


def test_a_record_with_both_ids_is_matched_by_its_ncbi_gene_id():
    # As 3D7's are: `[locus_tag=PF3D7_0100100] [db_xref=GeneID:813139]`.
    [record] = read_ncbi_cds([">lcl|A [locus_tag=A] [db_xref=GeneID:1]", "ATG"])
    assert record.gene_key == GeneKey(NCBI_GENE_ID, "1")
    assert record.locus_tag == "A"


def test_a_record_whose_ids_name_two_genes_is_rejected():
    # Made up: NCBI Gene ID 1 is gene A's, and the header gives locus tag B.
    genes = genes_with(
        GENE_WITH_ID.format("A", "A", "1"),
        CDS.format("A", "P1.1"),
        GENE_WITH_ID.format("B", "B", "2"),
        CDS.format("B", "P2.1"),
    )
    records = [CdsRecord(GeneKey(NCBI_GENE_ID, "1"), "B", "P1.1", "ATG")]
    with pytest.raises(
        ValueError, match="for 1, the NCBI Gene ID of A, gives the locus tag B"
    ):
        longest_coding_dna(genes, records)


@pytest.mark.parametrize(
    "rows, reason",
    [
        (
            [GENE_WITH_ID.format("A", "A", "2"), CDS.format("A", "P1.1")],
            "for 1, the NCBI Gene ID of 0 genes",
        ),
        (
            [
                GENE_WITH_ID.format("A", "A", "1"),
                CDS.format("A", "P1.1"),
                GENE_WITH_ID.format("B", "B", "1"),
                CDS.format("B", "P2.1"),
            ],
            "for 1, the NCBI Gene ID of 2 genes",
        ),
    ],
)
def test_coding_dna_for_an_ncbi_gene_id_not_one_genes_is_rejected(rows, reason):
    records = [CdsRecord(GeneKey(NCBI_GENE_ID, "1"), None, "P1.1", "ATG")]
    with pytest.raises(ValueError, match=reason):
        longest_coding_dna(genes_with(*rows), records)


def test_a_transcript_with_no_gene_is_matched_by_its_protein():
    # P. ostreatus (GCF_014466165.1): a mitochondrial mRNA with no gene; its
    # coding DNA gives only `[protein_id=YP_001504342.1]`.
    genes, records = read_case("pleurotus_mrna_without_gene")
    assert [r.gene_key for r in records] == [
        GeneKey(PROTEIN_ACCESSION, "YP_001504342.1")
    ]
    assert longest_coding_dna(genes, records) == {
        "rna-NC_009905.1:154..3768": records[0].dna
    }


PARENTLESS_MRNA = "NC_1.1\tRefSeq\tmRNA\t1\t90\t.\t+\t.\tID=rna-{0}"
PARENTLESS_CDS = (
    "NC_1.1\tRefSeq\tCDS\t1\t90\t.\t+\t0\tID=cds-{1};Parent=rna-{0};"
    "protein_id={1};product=a protein"
)


@pytest.mark.parametrize(
    "rows, reason",
    [
        (
            [PARENTLESS_MRNA.format("X"), PARENTLESS_CDS.format("X", "P2.1")],
            "for P1.1, the protein accession of 0 genes",
        ),
        (
            [
                PARENTLESS_MRNA.format("X"),
                PARENTLESS_CDS.format("X", "P1.1"),
                PARENTLESS_MRNA.format("Y"),
                PARENTLESS_CDS.format("Y", "P1.1"),
            ],
            "for P1.1, the protein accession of 2 genes",
        ),
        # A gene with a gene row is matched only by its Gene ID or locus tag.
        (
            [GENE.format("A", "LT_A"), CDS.format("A", "P1.1")],
            "for P1.1, the protein accession of 0 genes",
        ),
    ],
)
def test_coding_dna_by_protein_must_name_one_genes_protein(rows, reason):
    records = [CdsRecord(GeneKey(PROTEIN_ACCESSION, "P1.1"), None, "P1.1", "ATG")]
    with pytest.raises(ValueError, match=reason):
        longest_coding_dna(genes_with(*rows), records)
