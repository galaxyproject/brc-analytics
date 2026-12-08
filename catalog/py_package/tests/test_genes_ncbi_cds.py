from pathlib import Path

import pytest
from catalog_build.genes.ncbi_cds import (
    CdsRecord,
    cds_next_to,
    longest_coding_dna,
    read_ncbi_cds,
)
from catalog_build.genes.ncbi_gff3 import read_ncbi_gff3

CASES = Path(__file__).parent / "data" / "ncbi_cases"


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
    [pvs230] = [r for r in records if r.locus_tag == "PVP01_0415800"]
    assert pvs230.protein_accession == "VUZ93809.1"
    assert len(pvs230.dna) == 8178
    assert pvs230.dna.startswith("ATGGGGAAGCTCGCTAAGTTG")
    assert pvs230.dna.endswith("CGCGGGGGGTGA")


def test_coding_dna_that_names_no_protein_is_kept():
    genes, records = read_case("pvivax_p01_cds_under_a_gene")
    pseudogenes = {
        f"gene-{r.locus_tag}": r.dna for r in records if r.protein_accession is None
    }
    assert set(pseudogenes) == {"gene-PVP01_1201100", "gene-PVP01_0005470"}
    assert pseudogenes.items() <= longest_coding_dna(genes, records).items()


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
        ([">lcl|A [protein_id=P.1]", "ATG"], "lcl.A has no locus tag"),
        ([">lcl|A [locus_tag=A]", ">lcl|B [locus_tag=B]", "ATG"], "lcl.A has no bases"),
        ([">lcl|A [locus_tag=A]"], "lcl.A has no bases"),
    ],
)
def test_rejected_files(lines, reason):
    with pytest.raises(ValueError, match=reason):
        read_ncbi_cds(lines)


GENE = "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-{0};locus_tag={1}"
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
    records = [CdsRecord("A", "P1.1", first), CdsRecord("A", "P2.1", second)]
    assert longest_coding_dna(TWO_PROTEINS, records) == {"gene-A": used}


def test_coding_dna_for_an_unknown_gene_is_rejected():
    records = [CdsRecord("B", "P1.1", "ATG")]
    with pytest.raises(ValueError, match="for B, the locus tag of 0 genes"):
        longest_coding_dna(TWO_PROTEINS, records)


def test_coding_dna_for_a_locus_tag_two_genes_share_is_rejected():
    genes = genes_with(
        GENE.format("A", "A"),
        CDS.format("A", "P1.1"),
        GENE.format("A-2", "A"),
        CDS.format("A-2", "P2.1"),
    )
    records = [CdsRecord("A", "P1.1", "ATG"), CdsRecord("A", "P2.1", "ATG")]
    with pytest.raises(ValueError, match="for A, the locus tag of 2 genes"):
        longest_coding_dna(genes, records)


@pytest.mark.parametrize(
    "proteins", [["P1.1"], ["P1.1", "P2.2"], ["P1.1", "P2.1", "P3.1"], []]
)
def test_coding_dna_for_other_proteins_is_rejected(proteins):
    records = [CdsRecord("A", protein, "ATG") for protein in proteins]
    with pytest.raises(ValueError, match="A's coding DNA isn't for the proteins"):
        longest_coding_dna(TWO_PROTEINS, records)
