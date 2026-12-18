import datetime
import re
from pathlib import Path

import pytest
from catalog_build.genes.ncbi_gff3 import (
    GENE_PART_TYPES,
    OTHER_TOP_LEVEL_TYPES,
    PROTEIN_PIECE_TYPES,
    TRANSCRIPT_TYPES,
    GffProblems,
    Location,
    ProblemKind,
    ProteinPiece,
    read_ncbi_gff3,
)

# Each case is one or more genes' rows copied verbatim from an NCBI GFF3, with
# the same genes' rows from NCBI's GTF beside it (see
# test_genes_check_against_ncbi_gtf.py, which checks the two agree).
CASES = Path(__file__).parent / "data" / "ncbi_cases"
SPEC = Path(__file__).parents[1] / "catalog_build" / "genes" / "gene-reading-spec.md"


def read_case(name):
    with open(CASES / f"{name}.gff3", encoding="utf-8") as fh:
        return read_ncbi_gff3(fh)


def read_3d7():
    # P. falciparum 3D7 (GCF_000002765.6, RefSeq RS_2026_09): AMA1, a gene with
    # two mRNAs and old locus tags, a tRNA and a pseudogene.
    annotation = read_case("pfalciparum_3d7")
    return annotation, {gene.label: gene for gene in annotation.genes}


def test_header_gives_the_release():
    annotation, _ = read_3d7()
    assert annotation.header.genome_build_accession == "GCF_000002765.6"
    assert annotation.header.provider == "Community Annotation"
    assert annotation.header.release_label == "RS_2026_09"
    assert annotation.header.release_date == datetime.date(2026, 9, 18)


def test_release_date_can_have_a_time_after_it():
    # Streptobacillus moniliformis (GCF_000024565.1).
    rows = ["#!annotation-date 12/10/2025 09:00:47", GENE_A, MRNA_A]
    release_date = read_ncbi_gff3(rows).header.release_date
    assert release_date == datetime.date(2025, 12, 10)


def test_an_annotation_date_that_is_not_a_date_fails():
    with pytest.raises(ValueError, match="isn't a date: December 2025"):
        read_ncbi_gff3(["#!annotation-date December 2025", GENE_A, MRNA_A])


def test_genes_are_read_in_file_order():
    annotation, _ = read_3d7()
    assert [gene.label for gene in annotation.genes] == [
        "PF3D7_0100500",
        "PF3D7_0105400",
        "PF3D7_0203500",
        "PF3D7_1133400",
    ]


def test_protein_coding_gene():
    _, genes = read_3d7()
    ama1 = genes["PF3D7_1133400"]
    assert ama1.row_id == "gene-PF3D7_1133400"
    assert ama1.locus_tag == "PF3D7_1133400"
    assert ama1.name == "AMA1"
    assert ama1.symbol == "AMA1"
    assert ama1.ncbi_gene_id == "810891"
    assert ama1.biotype == "protein_coding"
    assert ama1.location == Location("NC_037282.1", 1292966, 1296696, "+")
    assert ama1.old_locus_tags == []
    [transcript] = ama1.transcripts
    assert transcript.row_id == "rna-XM_001347979.2"
    assert transcript.transcript_id == "XM_001347979.2"
    assert transcript.biotype == "mRNA"
    assert transcript.transcript_product == "apical membrane antigen 1"
    assert transcript.protein_accession == "XP_001348015.1"
    assert transcript.protein_product == "apical membrane antigen 1"


def test_gene_without_a_symbol_is_named_by_its_locus_tag():
    _, genes = read_3d7()
    gene = genes["PF3D7_0105400"]
    assert (gene.locus_tag, gene.name, gene.symbol) == (
        "PF3D7_0105400",
        "PF3D7_0105400",
        None,
    )


def test_old_locus_tags_are_split_on_encoded_commas():
    _, genes = read_3d7()
    assert genes["PF3D7_0105400"].old_locus_tags == [
        "PF3D7_0105400.1",
        "PF3D7_0105400.2",
    ]


def test_each_mrna_is_a_transcript_with_its_own_protein():
    _, genes = read_3d7()
    transcripts = genes["PF3D7_0105400"].transcripts
    assert [(t.transcript_id, t.protein_accession) for t in transcripts] == [
        ("XM_001350949.2", "XP_001350985.1"),
        ("XM_024473365.1", "XP_024328984.1"),
    ]


def test_rna_row_without_a_transcript_id_is_a_transcript_with_no_id():
    _, genes = read_3d7()
    trna = genes["PF3D7_0203500"]
    assert trna.biotype == "tRNA"
    [transcript] = trna.transcripts
    assert transcript.row_id == "rna-PF3D7_0203500"
    assert transcript.transcript_id is None
    assert transcript.biotype == "tRNA"
    assert transcript.protein_accession is None


def test_pseudogene_transcript_has_a_product_and_no_protein():
    _, genes = read_3d7()
    pseudogene = genes["PF3D7_0100500"]
    assert pseudogene.biotype == "transcribed_pseudogene"
    [transcript] = pseudogene.transcripts
    assert transcript.row_id == "rna-mrna.PF3D7_0100500-RA"
    assert transcript.transcript_id is None
    assert transcript.transcript_product == (
        "erythrocyte membrane protein 1 (PfEMP1), exon 1, pseudogene"
    )
    assert (transcript.protein_accession, transcript.protein_product) == (None, None)


def test_transcript_and_protein_products_are_read_separately():
    # 3D7's PSH1 (PF3D7_0103600): its mRNA and its CDS name different products.
    [gene] = read_case("pfalciparum_3d7_products_differ").genes
    [transcript] = gene.transcripts
    assert transcript.transcript_product == "ATP-dependent DNA/RNA helicase PSH1"
    assert transcript.protein_accession == "XP_024328879.1"
    assert transcript.protein_product == "putative ATP-dependent RNA helicase"


def coding_sequences(gene):
    return [
        (c.row_id, c.protein_accession, c.protein_product)
        for c in gene.coding_sequences
    ]


def test_cds_rows_straight_under_a_gene_are_its_coding_sequences():
    # P. vivax P01 (GCA_900093555.2): a gene with three CDS rows, Pvs230, and
    # two pseudogenes, whose CDS rows name no protein.
    genes = read_case("pvivax_p01_cds_under_a_gene").genes
    assert {gene.label: coding_sequences(gene) for gene in genes} == {
        "PVP01_0100200": [("cds-VUZ93023.1", "VUZ93023.1", "PIR protein")],
        "PVP01_0415800": [
            ("cds-VUZ93809.1", "VUZ93809.1", "6-cysteine protein P230, putative")
        ],
        "PVP01_1201100": [("cds-PVP01_1201100", None, "PIR protein, pseudogene")],
        "PVP01_0005470": [("cds-PVP01_0005470", None, None)],
    }
    assert [gene.transcripts for gene in genes] == [[], [], [], []]


def test_each_cds_id_under_a_gene_is_a_coding_sequence():
    # Human metapneumovirus's M2 gene (GCF_002815375.1) makes two proteins.
    [gene] = read_case("metapneumovirus_two_proteins").genes
    assert gene.transcripts == []
    assert coding_sequences(gene) == [
        ("cds-YP_009513269.1", "YP_009513269.1", "matrix protein 2-1"),
        ("cds-YP_009513270.1", "YP_009513270.1", "matrix protein 2-2"),
    ]


def test_gene_in_several_rows():
    # P. ovale (GCA_900088545.1) writes POVWA2_000020 as six gene rows with
    # one ID, one per piece, with its CDS rows straight under the gene.
    [gene] = read_case("povale_gene_in_several_rows").genes
    assert gene.location == Location("FLRE01000001.1", 5215, 8538, "-")
    assert gene.transcripts == []
    assert coding_sequences(gene) == [
        ("cds-SBT30650.1", "SBT30650.1", "PIR Superfamily Protein")
    ]


def test_genes_sharing_a_locus_tag_stay_separate():
    # Vitrella's two Vbra_91 genes (GCA_001179505.1): one has a transcript,
    # the other a coding sequence.
    genes = read_case("vitrella_genes_sharing_a_locus_tag").genes
    assert [(g.row_id, g.locus_tag) for g in genes] == [
        ("gene-Vbra_91", "Vbra_91"),
        ("gene-Vbra_91-2", "Vbra_91"),
    ]
    assert [[t.row_id for t in g.transcripts] for g in genes] == [["rna-Vbra_91"], []]
    assert [coding_sequences(g) for g in genes] == [
        [],
        [("cds-CEL91578.1", "CEL91578.1", "CEL91578.1")],
    ]


def test_cds_rows_beside_a_transcript_fail():
    # Vitrella puts Vbra_92's CDS rows straight under the gene, beside an mRNA
    # with no CDS.
    with pytest.raises(
        ValueError, match="gene-Vbra_92 has CDS rows straight under it beside"
    ):
        read_case("vitrella_cds_beside_an_mrna")


def pieces_of(owner):
    return [(p.protein_accession, p.product) for p in owner.protein_pieces]


def test_protein_pieces_are_read_with_every_field():
    # Influenza A's HA (GCF_000865725.1) is cut into HA1 and HA2; its signal
    # peptide's row names no protein, so isn't a piece.
    [gene] = read_case("influenza_a_protein_pieces").genes
    [ha] = gene.coding_sequences
    assert ha.protein_pieces == [
        ProteinPiece(
            "id-NP_040980.1:18..344",
            "YP_163735.1",
            "HA1",
            None,
            Location("NC_002017.1", 84, 1064, "+"),
        ),
        ProteinPiece(
            "id-NP_040980.1:345..566",
            "YP_163736.1",
            "HA2",
            None,
            Location("NC_002017.1", 1065, 1730, "+"),
        ),
    ]


def test_each_protein_of_a_gene_has_its_own_pieces():
    # SARS-CoV-2's ORF1ab (GCF_009858895.2) makes two proteins, and NCBI lists
    # the pieces of each, so 10 are listed twice, with different accessions.
    [gene] = read_case("sarscov2_protein_pieces").genes
    longer, shorter = gene.coding_sequences
    assert (longer.protein_accession, len(longer.protein_pieces)) == (
        "YP_009724389.1",
        15,
    )
    assert (shorter.protein_accession, len(shorter.protein_pieces)) == (
        "YP_009725295.1",
        11,
    )
    assert pieces_of(longer)[0] == ("YP_009725297.1", "leader protein")
    assert pieces_of(shorter)[0] == ("YP_009742608.1", "leader protein")
    # The polymerase is written as two rows, where the reading frame shifts.
    [polymerase] = [p for p in longer.protein_pieces if p.row_id.endswith("4393..5324")]
    assert polymerase == ProteinPiece(
        "id-YP_009724389.1:4393..5324",
        "YP_009725307.1",
        "RNA-dependent RNA polymerase",
        "nsp12; NiRAN and RdRp; produced by pp1ab only",
        Location("NC_045512.2", 13442, 16236, "+"),
    )


def test_a_piece_with_a_product_and_no_accession_is_read():
    # Dengue virus strain 814669 (GCF_004786575.1): a propeptide row.
    [gene] = read_case("dengue_protein_pieces").genes
    [polyprotein] = gene.coding_sequences
    assert (None, "membrane proprotein prM") in pieces_of(polyprotein)


def test_the_pieces_of_a_cds_under_a_transcript_are_the_transcript_s():
    # Feline calicivirus (GCF_000853345.1): the polyprotein's CDS is under an mRNA.
    [gene, *_] = read_case("feline_calicivirus_protein_pieces").genes
    [transcript] = gene.transcripts
    assert transcript.protein_accession == "NP_783196.1"
    assert pieces_of(transcript)[:2] == [
        ("NP_783303.1", "p5.6"),
        ("NP_783304.1", "p32"),
    ]
    assert len(transcript.protein_pieces) == 8


def test_a_signal_peptide_that_names_a_protein_is_a_piece():
    # HIV-1's env (GCF_000864765.1).
    [gene] = read_case("hiv1_signal_peptide").genes
    assert pieces_of(gene.coding_sequences[0])[0] == (
        "NP_579893.2",
        "hypothetical protein",
    )


def test_the_spec_lists_the_piece_types():
    listed = types_in_spec(7, "**Rows under a CDS** of type", " are pieces")
    assert listed == PROTEIN_PIECE_TYPES


def test_vesivirus_capsid_pieces_are_read():
    # Vesivirus (GCF_000847705.1): the capsid protein precursor's two pieces.
    [gene] = read_case("vesivirus_proteins_under_a_cds").genes
    assert pieces_of(gene.coding_sequences[0]) == [
        ("NP_786888.1", "leader of the capsid (LC)"),
        ("NP_786889.1", "capsid protein"),
    ]


def test_rows_outside_genes_are_skipped():
    # Streptobacillus moniliformis: two riboswitches between three genes.
    genes = read_case("streptobacillus_rows_outside_genes").genes
    assert [g.label for g in genes] == ["SMON_RS02415", "SMON_RS02420", "SMON_RS02425"]


def test_a_transcript_with_no_gene_is_a_gene_of_its_own():
    # E. cuniculi (GCF_000091225.2) has no gene row for some of its tRNAs.
    genes = {g.row_id: g for g in read_case("ecuniculi_trnas_without_genes").genes}
    trna = genes["rna-NC_003229.1:62675..62756"]
    assert (trna.locus_tag, trna.name, trna.symbol, trna.ncbi_gene_id) == (
        None,
        None,
        None,
        None,
    )
    assert (trna.biotype, trna.old_locus_tags, trna.coding_sequences) == (None, [], [])
    assert trna.label == "tRNA-Ser"
    [transcript] = trna.transcripts
    assert (transcript.row_id, transcript.biotype) == (trna.row_id, "tRNA")
    assert transcript.location == trna.location
    assert genes["gene-ECU02_0530"].label == "ECU02_0530"


def test_an_mrna_with_no_gene_is_labelled_by_its_protein():
    # P. ostreatus (GCF_014466165.1): a mitochondrial mRNA with no gene and no
    # product; its CDS rows name the protein.
    [gene] = read_case("pleurotus_mrna_without_gene").genes
    [transcript] = gene.transcripts
    assert transcript.transcript_product is None
    assert transcript.protein_accession == "YP_001504342.1"
    assert gene.coding_sequences == []
    assert gene.label == "DNA-directed RNA polymerase"


def test_exon_rows_beside_an_mrna_are_not_read():
    # E. intestinalis's Eint_020720 repeats its mRNA's two exons as numbered
    # exon rows straight under the gene; NCBI's GTF has only the mRNA's.
    genes = {g.label: g for g in read_case("eintestinalis_exons_beside_an_mrna").genes}
    [mrna] = genes["Eint_020720"].transcripts
    assert (mrna.transcript_id, mrna.biotype) == ("XM_003072385.1", "mRNA")


def test_a_pseudogenes_exon_rows_are_not_read():
    # Cyclospora's LOC113147065 is a pseudogene with 15 exon rows straight
    # under it and no transcript; NCBI's GTF has only its gene row.
    [gene] = read_case("ccayetanensis_pseudogene_exons").genes
    assert (gene.label, gene.biotype) == ("LOC113147065", "pseudogene")
    assert gene.transcripts == [] and gene.coding_sequences == []


def test_intron_rows_under_a_gene_are_not_read():
    # Yarrowia's mitochondrial YalifMp02 has exon and intron rows beside its
    # mRNA, and the pseudogene YalifMp04 has them with no transcript.
    genes = {g.label: g for g in read_case("ylipolytica_introns_under_a_gene").genes}
    assert [t.biotype for t in genes["YalifMp02"].transcripts] == ["mRNA"]
    assert genes["YalifMp04"].transcripts == []


def blocks_of(file_name):
    # The rows under each comment line that names an NCBI file: `# GCF_…`, or
    # `# <type>: GCF_…`. Each block is one gene.
    blocks = []
    text = (CASES.parent / file_name).read_text(encoding="utf-8")
    for line in text.splitlines():
        heading = re.match(r"# (?:(\w+): )?GC", line)
        if heading:
            blocks.append((heading[1], []))
        elif not line.startswith("#"):
            blocks[-1][1].append(line)
    return blocks


def types_in_spec(step, after, before):
    # The row types that a step of the spec's section 2 lists between two phrases.
    [text] = re.findall(rf"^{step}\. .*$", SPEC.read_text(encoding="utf-8"), re.M)
    listed = text[text.index(after) :]
    # `[\w%]`: T. vaginalis writes a type as `terminal%2Cinverted`.
    return set(re.findall(r"`([\w%]+)`", listed[: listed.index(before)]))


# Keyed by the type of row it has straight under its gene.
ROWS_UNDER_GENES = dict(blocks_of("ncbi_rows_under_genes.gff3"))


def test_the_types_skipped_under_genes_are_the_specs_and_have_a_real_row():
    assert set(ROWS_UNDER_GENES) == GENE_PART_TYPES - {"exon", "intron"}
    listed = types_in_spec(7, "straight under a gene**, of type", ", aren't read")
    assert listed == GENE_PART_TYPES


@pytest.mark.parametrize("row_type", sorted(ROWS_UNDER_GENES))
def test_each_type_under_a_gene_is_skipped(row_type):
    rows = ROWS_UNDER_GENES[row_type]
    without = [row for row in rows if row.split("\t")[2] != row_type]
    assert len(without) < len(rows)
    assert read_ncbi_gff3(rows) == read_ncbi_gff3(without)


@pytest.mark.parametrize("row_type", sorted(ROWS_UNDER_GENES))
def test_each_type_under_a_gene_must_lie_inside_it(row_type):
    rows = [row.split("\t") for row in ROWS_UNDER_GENES[row_type]]
    past_the_gene = str(int(rows[0][4]) + 1)
    for row in rows:
        if row[2] == row_type:
            row[4] = past_the_gene
    with pytest.raises(ValueError, match=f"A {row_type} row is outside its gene"):
        read_ncbi_gff3(["\t".join(row) for row in rows])


def test_a_gene_with_only_a_utr_under_it_has_no_transcript():
    utr = "NC_1.1\tRefSeq\tfive_prime_UTR\t1\t9\t.\t+\t.\tID=u;Parent=gene-A"
    with pytest.raises(ValueError, match="gene-A has no transcript or CDS rows"):
        read_ncbi_gff3([GENE_A, utr])


def test_the_lengths_of_circular_sequences_are_read():
    # C. tetani's plasmid, with a gene over its origin, which is read as written.
    annotation = read_case("ctetani_gene_over_the_origin")
    assert annotation.circular_lengths == {"NC_004565.1": 74082}
    assert annotation.genes[0].location == Location("NC_004565.1", 73941, 74222, "+")


def test_a_sequence_not_marked_circular_has_no_length():
    region = "NC_1.1\tRefSeq\tregion\t1\t90\t.\t+\t.\tID=NC_1.1:1..90"
    assert read_ncbi_gff3([region, GENE_A, MRNA_A]).circular_lengths == {}


# The transcript types read before #2131, which 3D7's fixtures cover.
FIRST_TRANSCRIPT_TYPES = {
    "mRNA",
    "transcript",
    "ncRNA",
    "tRNA",
    "rRNA",
    "snRNA",
    "snoRNA",
}


# Each gene's rows, keyed by its transcript's type.
TRANSCRIPT_TYPE_GENES = {
    rows[1].split("\t")[2]: rows for _, rows in blocks_of("ncbi_transcript_types.gff3")
}


def test_each_newer_transcript_type_has_a_real_gene():
    assert set(TRANSCRIPT_TYPE_GENES) == TRANSCRIPT_TYPES - FIRST_TRANSCRIPT_TYPES


def test_the_transcript_types_are_the_specs():
    assert types_in_spec(4, "one of", ": the types") == TRANSCRIPT_TYPES


@pytest.mark.parametrize("row_type", sorted(TRANSCRIPT_TYPE_GENES))
def test_each_newer_type_is_read_as_a_transcript(row_type):
    [gene] = read_ncbi_gff3(TRANSCRIPT_TYPE_GENES[row_type]).genes
    assert [t.biotype for t in gene.transcripts] == [row_type]


@pytest.mark.parametrize(
    "name, label, biotype, frameshift_note",
    [
        # A centromere of P. vivax P01, which also has a sequence_feature row.
        ("pvivax_p01_centromere", "PVP01_CEN02", "other", None),
        # A Pseudomonas aeruginosa pseudogene, with no other row.
        ("paeruginosa_empty_pseudogene", "PA3503", "pseudogene", None),
        # Genes whose Note says they have a frameshift.
        (
            "candersoni_frameshift_gene",
            "cand_004980",
            "other",
            "nonfunctional due to frameshift",
        ),
        ("lelongisporus_frameshift_gene", "LELG_04204", "other", "frameshift"),
    ],
)
def test_an_empty_gene_the_file_explains_is_read(name, label, biotype, frameshift_note):
    [gene] = read_case(name).genes
    assert (gene.label, gene.biotype) == (label, biotype)
    assert gene.frameshift_note == frameshift_note
    assert (gene.transcripts, gene.coding_sequences) == ([], [])


def test_an_empty_gene_the_file_does_not_explain_fails():
    # Leishmania infantum: UCSC's 2024 copy of NCBI's annotation has this
    # gene's CDS rows.
    with pytest.raises(
        ValueError, match="gene-LINF_250011600 has no transcript or CDS rows"
    ):
        read_case("linfantum_empty_gene")


def test_genes_sharing_a_name_stay_separate():
    # Two of Aedes aegypti's tRNA genes (GCF_002204515.2): RefSeq's host and
    # vector files have no locus tags, and genes can share a name.
    genes = read_case("aedes_genes_sharing_a_name").genes
    assert [(g.row_id, g.locus_tag, g.label, g.ncbi_gene_id) for g in genes] == [
        ("gene-Trnaa-ggc", None, "Trnaa-ggc", "110674942"),
        ("gene-Trnaa-ggc-2", None, "Trnaa-ggc", "110674901"),
    ]
    assert [[t.row_id for t in g.transcripts] for g in genes] == [
        ["rna-Trnaa-ggc"],
        ["rna-Trnaa-ggc-2"],
    ]


def test_gene_on_two_strands_fails():
    # Giardia (GCF_000002435.2) writes a trans-spliced gene as gene rows on
    # both strands.
    with pytest.raises(ValueError, match="more than one sequence or strand"):
        read_case("giardia_gene_on_two_strands")


def test_gene_without_a_locus_tag_or_name_fails():
    # Made up: none of 262 sampled NCBI files has such a gene.
    row = "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-1;gbkey=Gene"
    with pytest.raises(ValueError, match="gene-1 has no locus_tag or Name"):
        read_ncbi_gff3([row])


def test_the_specs_fixtures_are_the_fixtures():
    # Every fixture is a case in the spec, and every fixture the spec names
    # exists: the last column of its case tables (sections 3 and 4) names them.
    spec = SPEC.read_text(encoding="utf-8")
    cases = spec[spec.index("## 3. Cases we read") : spec.index("## 5. ")]
    named = {
        name
        for row in re.findall(r"^\|.*\|$", cases, re.MULTILINE)
        for name in re.findall(r"`([a-z0-9_]+)`", row.rstrip("|").rsplit("|", 1)[1])
    }
    assert named == {path.stem for path in CASES.glob("*.gff3")}


def test_transcript_with_two_gene_parents_fails():
    # Made up: two genes and one tRNA row under both.
    rows = [
        "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-A;locus_tag=A",
        "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-B;locus_tag=B",
        "NC_1.1\tRefSeq\ttRNA\t1\t90\t.\t+\t.\tID=rna-A;Parent=gene-A,gene-B",
    ]
    with pytest.raises(ValueError, match="more than one gene parent"):
        read_ncbi_gff3(rows)


def test_row_before_its_parent_fails():
    # Made up, from AMA1's rows in the 3D7 fixture: its CDS row moved above
    # its mRNA row.
    rows = [
        line
        for line in (CASES / "pfalciparum_3d7.gff3").read_text().splitlines()
        if "PF3D7_1133400" in line and "\texon\t" not in line
    ]
    gene, mrna, cds = rows
    with pytest.raises(ValueError, match="CDS row comes before its parent rna-XM"):
        read_ncbi_gff3([gene, cds, mrna])


def test_three_transcripts_each_with_its_own_protein():
    # 3D7's PF3D7_0613000: three mRNAs sharing one product, so only their
    # protein accessions tell them apart.
    [gene] = read_case("pfalciparum_3d7_three_transcripts").genes
    assert [(t.transcript_id, t.protein_accession) for t in gene.transcripts] == [
        ("XM_961024.3", "XP_966117.2"),
        ("XM_024473108.1", "XP_024329002.1"),
        ("XM_024473109.1", "XP_024329003.1"),
    ]
    assert {t.protein_product for t in gene.transcripts} == {"uncharacterized protein"}


# Made-up rows for the rejected cases no sampled file has, or that need only
# one row to show (spec section 4).
GENE_A = "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-A;locus_tag=A"
MRNA_A = "NC_1.1\tRefSeq\tmRNA\t1\t90\t.\t+\t.\tID=rna-A;Parent=gene-A"
CDS_A = "NC_1.1\tRefSeq\tCDS\t1\t90\t.\t+\t0\tID=cds-A;Parent=rna-A"
GENE_CDS_A = CDS_A.replace("Parent=rna-A", "Parent=gene-A")
PSEUDOGENE_A = (
    "NC_1.1\tRefSeq\tpseudogene\t1\t90\t.\t+\t.\t"
    "ID=gene-A;gene_biotype=pseudogene;locus_tag=A"
)


# One verbatim row of each type that is skipped when it has no parent.
ROWS_OUTSIDE_GENES = {
    row.split("\t")[2]: row
    for row in (CASES.parent / "ncbi_rows_outside_genes.gff3")
    .read_text(encoding="utf-8")
    .splitlines()
    if not row.startswith("#")
}
OPERON = "NC_1.1\tRefSeq\toperon\t1\t90\t.\t+\t.\tID=operon-A"
EMPTY_A = GENE_A + ";gene_biotype=other"
FEATURE_A = "NC_1.1\tRefSeq\tsequence_feature\t1\t90\t.\t+\t.\tID=id-A;locus_tag=A"


def test_a_sequence_feature_explains_an_empty_gene_that_comes_after_it():
    [gene] = read_ncbi_gff3([FEATURE_A, EMPTY_A]).genes
    assert (gene.transcripts, gene.coding_sequences) == ([], [])


@pytest.mark.parametrize(
    "old, new",
    [
        ("locus_tag=A", "locus_tag=B"),
        ("NC_1.1", "NC_2.1"),
        ("\t1\t90", "\t2\t90"),
        ("\t1\t90", "\t1\t89"),
        ("\t+\t", "\t-\t"),
        ("sequence_feature", "five_prime_UTR"),
        ("sequence_feature", "region"),
    ],
)
def test_a_skipped_row_that_differs_does_not_explain_an_empty_gene(old, new):
    with pytest.raises(ValueError, match="gene-A has no transcript or CDS rows"):
        read_ncbi_gff3([EMPTY_A, FEATURE_A.replace(old, new)])


@pytest.mark.parametrize(
    "biotype",
    [
        ";gene_biotype=protein_coding",
        ";gene_biotype=transcribed_pseudogene",
        "",
    ],
)
def test_an_empty_gene_of_another_type_fails(biotype):
    with pytest.raises(ValueError, match="gene-A has no transcript or CDS rows"):
        read_ncbi_gff3([GENE_A + biotype, FEATURE_A])


@pytest.mark.parametrize(
    "note",
    [
        # Theileria equi's BEWA_029600 (GCF_000342415.1).
        "similar to 18S ribosomal RNA",
        # Spraguea lophii's SLOPH_428 (GCA_000430065.1).
        "nonfunctional due to potential frameshift",
        # Fusarium oxysporum's FOC1_h10017697 (GCA_000350345.1).
        "hypothetical protein%3B contains frameshift",
        # Made up: the wording beside a second note.
        "nonfunctional due to frameshift,a second note",
    ],
)
def test_another_note_does_not_explain_an_empty_gene(note):
    with pytest.raises(ValueError, match="gene-A has no transcript or CDS rows"):
        read_ncbi_gff3([f"{EMPTY_A};Note={note}"])


@pytest.mark.parametrize("child", [MRNA_A, GENE_CDS_A])
@pytest.mark.parametrize("note", ["frameshift", "frameshift,a second note"])
def test_a_gene_with_rows_under_it_has_no_frameshift_note(child, note):
    # Made up: the note isn't why the gene is accepted, and two are no error.
    [gene] = read_ncbi_gff3([f"{GENE_A};Note={note}", child]).genes
    assert gene.frameshift_note is None


def test_an_empty_pseudogene_keeps_its_frameshift_note():
    # As 300 pseudogenes of Cyclospora cayetanensis (GCF_000769155.1) have it.
    note = "nonfunctional due to frameshift"
    [gene] = read_ncbi_gff3([f"{PSEUDOGENE_A};Note={note}"]).genes
    assert gene.frameshift_note == note


def test_two_missing_locus_tags_do_not_match():
    rows = [
        EMPTY_A.replace("locus_tag=A", "Name=A;gene=A"),
        FEATURE_A.replace(";locus_tag=A", ""),
    ]
    with pytest.raises(ValueError, match="gene-A has no transcript or CDS rows"):
        read_ncbi_gff3(rows)


@pytest.mark.parametrize("row_type", ROWS_OUTSIDE_GENES)
def test_each_type_outside_genes_is_skipped(row_type):
    rows = [GENE_A, MRNA_A]
    with_row = [GENE_A, ROWS_OUTSIDE_GENES[row_type], MRNA_A]
    assert read_ncbi_gff3(with_row) == read_ncbi_gff3(rows)


def test_the_skipped_types_are_the_specs_and_have_a_real_row():
    skipped = OTHER_TOP_LEVEL_TYPES - {"region"}
    assert set(ROWS_OUTSIDE_GENES) == skipped
    assert types_in_spec(8, "skipped:", ". Any other") == skipped


@pytest.mark.parametrize(
    "row_type",
    ["CDS", "exon", "ribozyme", "some_new_type"],
)
def test_any_other_type_outside_a_gene_fails(row_type):
    row = f"NC_1.1\tRefSeq\t{row_type}\t1\t90\t.\t+\t.\tID=x"
    message = (
        f"A {row_type} row has no gene parent, and {row_type} isn't a top-level"
        " type the reader skips (spec section 2, step 8): "
    )
    with pytest.raises(ValueError, match=re.escape(message + row)):
        read_ncbi_gff3([GENE_A, MRNA_A, row])


@pytest.mark.parametrize(
    "rows, reason",
    [
        ([GENE_A, "NC_1.1\tRefSeq\tgene\t1\t90"], "row without 9 columns"),
        (
            ["##gff-version 3", "NC_1.1\tRefSeq\tregion\t1\t90\t.\t+\t.\tID=r"],
            "no genes",
        ),
        (
            [GENE_A, "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=e;Parent=gene-A"],
            "exon row straight under it",
        ),
        (
            [
                GENE_A,
                MRNA_A,
                "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=e1;Parent=rna-A",
                "NC_1.1\tRefSeq\texon\t1\t80\t.\t+\t.\tID=e2;Parent=gene-A",
            ],
            "exon row straight under it that is none of its transcripts' exons",
        ),
        (
            # Another gene's transcript has the exon; this gene's doesn't.
            [
                GENE_A,
                MRNA_A,
                "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=e1;Parent=rna-A",
                "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-B;locus_tag=B",
                "NC_1.1\tRefSeq\tmRNA\t1\t90\t.\t+\t.\tID=rna-B;Parent=gene-B",
                "NC_1.1\tRefSeq\texon\t1\t80\t.\t+\t.\tID=e2;Parent=rna-B",
                "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=e3;Parent=gene-B",
            ],
            "Gene gene-B has an exon row straight under it that is none of its",
        ),
        (
            # The transcript's exon has the same start and end, on another sequence.
            [
                GENE_A,
                MRNA_A,
                "NC_2.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=e1;Parent=rna-A",
                "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=e2;Parent=gene-A",
            ],
            "exon row straight under it that is none of its transcripts' exons",
        ),
        (
            [
                PSEUDOGENE_A,
                GENE_CDS_A,
                "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=e;Parent=gene-A",
            ],
            "isn't a pseudogene without CDS rows",
        ),
        (
            [
                PSEUDOGENE_A,
                "NC_1.1\tRefSeq\texon\t50\t120\t.\t+\t.\tID=e;Parent=gene-A",
            ],
            "A exon row is outside its gene gene-A",
        ),
        (
            [GENE_A, MRNA_A, "NC_1.1\tRefSeq\tintron\t50\t120\t.\t+\t.\tParent=gene-A"],
            "A intron row is outside its gene gene-A",
        ),
        (
            [
                GENE_A,
                "NC_1.1\tRefSeq\tprimary_transcript\t1\t90\t.\t+\t.\tID=p;Parent=gene-A",
            ],
            "Gene gene-A has a primary_transcript row straight under it",
        ),
        (
            [GENE_A, MRNA_A, "NC_1.1\tRefSeq\tintron\t1\t90\t.\t+\t.\tParent=rna-A"],
            "Transcript rna-A has a row of type intron under it",
        ),
        (
            [GENE_A, MRNA_A, FEATURE_A + ";Parent=rna-A"],
            "Transcript rna-A has a row of type sequence_feature under it",
        ),
        (
            [
                GENE_A,
                MRNA_A,
                MRNA_A.replace("rna-A;Parent=gene-A", "rna-B;Parent=rna-A"),
            ],
            "Transcript rna-A has a row of type mRNA under it",
        ),
        (
            [GENE_A, MRNA_A, MRNA_A.replace("\t1\t90", "\t100\t190")],
            "written as several rows",
        ),
        (["NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tlocus_tag=A"], "gene row has no ID"),
        (
            [GENE_A, "NC_1.1\tRefSeq\tmRNA\t1\t90\t.\t+\t.\tParent=gene-A"],
            "mRNA row of gene-A has no ID",
        ),
        ([GENE_A.replace("\t+\t", "\t.\t"), MRNA_A], "strand isn't"),
        ([GENE_A + ";pseudo", MRNA_A], "attribute without a value"),
        ([GENE_A + ";locus_tag=B", MRNA_A], "attribute given twice"),
        (
            [GENE_A, MRNA_A, CDS_A + ";protein_id=XP_1.1,XP_2.1"],
            "more than one value: protein_id",
        ),
        (
            [GENE_A, GENE_A.replace("locus_tag=A", "locus_tag=B"), MRNA_A],
            "rows give different attributes",
        ),
        ([GENE_A, MRNA_A.replace("\t1\t90", "\t1\t91")], "outside its gene"),
        (
            [
                GENE_A,
                MRNA_A,
                CDS_A + ";protein_id=XP_1.1",
                CDS_A + ";protein_id=XP_2.1",
            ],
            "CDS rows don't all name the same protein",
        ),
        (
            [GENE_A, MRNA_A, CDS_A + ";protein_id=XP_1.1", CDS_A],
            "CDS rows don't all name the same protein",
        ),
        (
            [GENE_A, MRNA_A, CDS_A + ";product=one", CDS_A + ";product=two"],
            "CDS rows don't all name the same product",
        ),
        ([GENE_A, MRNA_A.replace("\t+\t", "\t-\t")], "outside its gene"),
        ([GENE_A, GENE_CDS_A.replace("ID=cds-A;", "")], "CDS row of gene-A has no ID"),
        (
            [GENE_A, GENE_CDS_A, GENE_CDS_A.replace("\t1\t90", "\t1\t91")],
            "CDS row is outside its gene gene-A",
        ),
        (
            [GENE_A.replace("\t1\t90", "\t2\t90"), GENE_CDS_A],
            "CDS row is outside its gene gene-A",
        ),
        (
            [GENE_A, GENE_CDS_A.replace("\t+\t", "\t-\t")],
            "CDS row is outside its gene gene-A",
        ),
        (
            [GENE_A, GENE_CDS_A.replace("NC_1.1", "NC_2.1")],
            "CDS row is outside its gene gene-A",
        ),
        (
            [
                GENE_A,
                GENE_CDS_A + ";protein_id=XP_1.1",
                GENE_CDS_A + ";protein_id=XP_2.1",
            ],
            "CDS cds-A's CDS rows don't all name the same protein",
        ),
        (
            [GENE_A, GENE_CDS_A + ";product=one", GENE_CDS_A + ";product=two"],
            "CDS cds-A's CDS rows don't all name the same product",
        ),
        (
            [
                GENE_A,
                MRNA_A,
                "NC_1.1\tRefSeq\ttRNA\t1\t90\t.\t+\t.\tID=rna-B;Parent=gene-A,rna-A",
            ],
            "more than one gene parent",
        ),
        (
            [
                GENE_A,
                MRNA_A,
                CDS_A,
                "NC_1.1\tRefSeq\texon\t1\t30\t.\t+\t.\tParent=cds-A",
            ],
            "exon row is under CDS cds-A, not a gene or transcript",
        ),
        (
            [GENE_A, MRNA_A, OPERON + ";Parent=gene-A"],
            "Gene gene-A has a operon row straight under it",
        ),
        (
            [GENE_A, OPERON, MRNA_A.replace("Parent=gene-A", "Parent=operon-A")],
            "A mRNA row is under operon operon-A, not a gene or transcript",
        ),
        (
            [GENE_A, MRNA_A, OPERON, CDS_A.replace("Parent=rna-A", "Parent=operon-A")],
            "A CDS row is under operon operon-A, not a gene or transcript",
        ),
        ([GENE_A + ";Name=B", MRNA_A], "Name B isn't its locus tag"),
        ([GENE_A + ";Name=A;gene=sym", MRNA_A], "Name A isn't its symbol"),
    ],
)
def test_rejected_cases(rows, reason):
    with pytest.raises(ValueError, match=reason):
        read_ncbi_gff3(rows)


def test_rna_row_without_a_product_has_none():
    # Not the gene's symbol or anything else: no product is made up.
    rows = [
        GENE_A + ";Name=sym;gene=sym",
        "NC_1.1\tRefSeq\ttRNA\t1\t90\t.\t+\t.\tID=rna-A;Parent=gene-A",
    ]
    (gene,) = read_ncbi_gff3(rows).genes
    assert gene.transcripts[0].transcript_product is None


def rejection(rows):
    with pytest.raises(GffProblems) as raised:
        read_ncbi_gff3(rows)
    return raised.value


def problems_of(rows):
    return rejection(rows).problems


SEVERAL_PROBLEMS = Path(__file__).parent / "data" / "ncbi_several_problems.gff3"


def test_every_kind_of_problem_is_listed_once_with_a_count():
    # Three T. annulata tRNAs with no gene and no product, and macaque's
    # MIR7180, whose primary_transcript has two miRNAs under it. The miRNAs and
    # their exons add nothing, nor does MIR7180's having no transcript left.
    lines = SEVERAL_PROBLEMS.read_text(encoding="utf-8").splitlines()
    assert problems_of(lines) == [
        ProblemKind(
            "A gene has a primary_transcript row straight under it",
            1,
            "Gene gene-MIR7180 has a primary_transcript row straight under it",
        ),
        ProblemKind(
            "A transcript with no gene parent has no product",
            3,
            "Transcript rna-NC_011129.2:18353..18424 has no gene parent and no product",
        ),
    ]


def test_the_message_lists_each_kind():
    lines = SEVERAL_PROBLEMS.read_text(encoding="utf-8").splitlines()
    message = str(rejection(lines)).splitlines()
    assert message[0] == "The GFF3 has 2 kinds of problem:"
    assert message[1] == (
        "- A gene has a primary_transcript row straight under it: 1 (e.g. Gene"
        " gene-MIR7180 has a primary_transcript row straight under it)"
    )


def test_a_failed_gene_row_hides_the_rows_under_its_gene():
    # Giardia's second gene row is on the other strand, and its mRNA's strand is
    # ?; the mRNA, exons and CDS rows add nothing.
    with pytest.raises(GffProblems) as raised:
        read_case("giardia_gene_on_two_strands")
    problems = raised.value.problems
    assert [(p.kind, p.count) for p in problems] == [
        ("A gene has rows on more than one sequence or strand", 1)
    ]


def test_a_failed_check_after_reading_hides_the_genes_later_checks():
    # Made up: a CDS straight under gene A, outside it; A isn't also empty.
    cds = "NC_1.1\tRefSeq\tCDS\t50\t120\t.\t+\t0\tID=cds-A;Parent=gene-A"
    assert [p.kind for p in problems_of([GENE_A, cds])] == [
        "A CDS row is outside its gene"
    ]


def test_a_row_whose_attributes_cant_be_read_hides_the_rows_under_it():
    # Made up: an mRNA with an attribute given twice, and its exon.
    mrna = MRNA_A + ";product=x;product=y"
    exon = "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=exon-A;Parent=rna-A"
    assert [(p.kind, p.count) for p in problems_of([GENE_A, mrna, exon])] == [
        ("An attribute given twice in one row", 1)
    ]


def test_a_file_whose_genes_all_fail_lists_them():
    # Made up: the only gene row has neither a locus_tag nor a Name.
    row = "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-1;gbkey=Gene"
    assert [p.kind for p in problems_of([row])] == [
        "A gene row has no locus_tag or Name"
    ]


def test_a_row_without_9_columns_stops_the_reading():
    # Made up: the later strandless row isn't reached.
    strandless = GENE_A.replace("\t+\t", "\t?\t")
    with pytest.raises(ValueError, match="A row without 9 columns") as raised:
        read_ncbi_gff3(["NC_1.1\tRefSeq\tgene", strandless])
    assert not isinstance(raised.value, GffProblems)


def test_a_failed_feature_row_hides_the_gene_it_explains():
    # Made up: the sequence_feature that explains empty gene A has an attribute
    # given twice; A isn't also reported as having no transcript or CDS rows.
    rows = [FEATURE_A + ";x=1;x=2", EMPTY_A]
    assert [p.kind for p in problems_of(rows)] == [
        "An attribute given twice in one row"
    ]


def test_a_row_under_a_failed_parent_hides_its_other_parents_gene():
    # Made up: an exon under transcripts of genes A and B, where A's transcript
    # fails. B's gene-level exon, which matches that exon, isn't reported.
    gene_b = "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-B;locus_tag=B"
    bad_mrna = "NC_1.1\tRefSeq\tmRNA\t1\t90\t.\t+\t.\tID=rna-X;Parent=gene-A;x=1;x=2"
    mrna_b = "NC_1.1\tRefSeq\tmRNA\t1\t90\t.\t+\t.\tID=rna-B;Parent=gene-B"
    exon = "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=exon-1;Parent=rna-B,rna-X"
    gene_exon = "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=exon-B;Parent=gene-B"
    rows = [GENE_A, gene_b, bad_mrna, mrna_b, exon, gene_exon]
    assert [p.kind for p in problems_of(rows)] == [
        "An attribute given twice in one row"
    ]


def test_a_row_whose_start_isnt_a_whole_number_is_listed_and_reading_goes_on():
    # Made up: A's mRNA has a start that isn't a number; a later exon with no
    # parent is still read and listed.
    bad_mrna = "NC_1.1\tRefSeq\tmRNA\tx\t90\t.\t+\t.\tID=rna-A;Parent=gene-A"
    exon = "NC_1.1\tRefSeq\texon\t100\t170\t.\t+\t.\tID=exon-T"
    kinds = [p.kind for p in problems_of([GENE_A, bad_mrna, exon])]
    assert kinds[0] == "A row whose start or end isn't a whole number"
    assert kinds[1].startswith("A exon row has no gene parent")
    assert len(kinds) == 2


def test_a_failed_row_under_a_cds_hides_the_cds_genes_later_checks():
    # Made up: a row under a CDS fails, and the CDS is also outside its
    # gene, which isn't listed, since a row of the gene failed.
    cds = (
        "NC_1.1\tRefSeq\tCDS\t1\t120\t.\t+\t0\tID=cds-P1;Parent=gene-A;"
        "protein_id=P1;product=a protein"
    )
    exon = "NC_1.1\tRefSeq\texon\t1\t60\t.\t+\t.\tID=exon-P1;Parent=cds-P1"
    kinds = [p.kind for p in problems_of([GENE_A, cds, exon])]
    assert kinds == ["A exon row is under a CDS, not a gene or transcript"]


def test_a_failed_feature_elsewhere_doesnt_hide_a_gene_with_its_locus_tag():
    # Made up: a feature tagged A on another stretch fails; empty gene A,
    # which that feature can't explain, is still listed.
    feature = (
        "NC_1.1\tRefSeq\tsequence_feature\t200\t290\t.\t+\t.\t"
        "ID=id-A;locus_tag=A;x=1;x=2"
    )
    assert [p.kind for p in problems_of([feature, EMPTY_A])] == [
        "An attribute given twice in one row",
        "A gene has no transcript or CDS rows",
    ]


def test_a_gene_can_list_more_than_one_of_the_final_checks():
    # Made up: gene A is empty and its Name isn't its locus tag; both are listed.
    assert [p.kind for p in problems_of([EMPTY_A + ";Name=B"])] == [
        "A gene has no transcript or CDS rows",
        "A gene's Name isn't its locus tag",
    ]


def test_a_failed_row_under_a_cds_of_two_genes_hides_both_genes():
    # Made up: one CDS under transcripts of genes A and B, both with a wrong
    # Name; a failed row under the CDS hides both Name problems.
    rows = [
        GENE_A + ";Name=X",
        "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=gene-B;locus_tag=B;Name=Y",
        MRNA_A,
        "NC_1.1\tRefSeq\tmRNA\t1\t90\t.\t+\t.\tID=rna-B;Parent=gene-B",
        "NC_1.1\tRefSeq\tCDS\t1\t90\t.\t+\t0\tID=cds-P1;Parent=rna-A,rna-B;"
        "protein_id=P1;product=a protein",
        "NC_1.1\tRefSeq\texon\t1\t30\t.\t+\t.\tID=exon-P1;Parent=cds-P1",
    ]
    assert [p.kind for p in problems_of(rows)] == [
        "A exon row is under a CDS, not a gene or transcript"
    ]


def test_a_row_with_two_ids_that_fails_hides_rows_under_either():
    # Made up: a transcript with two IDs fails; an exon under its second ID
    # isn't also listed as coming before its parent.
    rows = [
        GENE_A,
        "NC_1.1\tRefSeq\tmRNA\t1\t90\t.\t+\t.\tID=rna-A,rna-A2;Parent=gene-A",
        "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=exon-1;Parent=rna-A2",
    ]
    assert len(problems_of(rows)) == 1


def test_a_start_with_spaces_is_read_as_before():
    # int() reads " 1" as 1, as the reader always has.
    rows = [GENE_A, MRNA_A.replace("\t1\t90\t", "\t 1\t90\t")]
    assert len(read_ncbi_gff3(rows).genes) == 1


def test_a_row_under_a_transcript_of_a_gene_that_failed_later_is_skipped():
    # Made up, after Giardia's gene written on two strands: A's second gene
    # row fails after its mRNA was read; the strandless exon under that mRNA
    # isn't also listed.
    second_piece = GENE_A.replace("\t+\t", "\t-\t")
    exon = "NC_1.1\tRefSeq\texon\t1\t90\t.\t.\t.\tID=exon-1;Parent=rna-A"
    assert [p.kind for p in problems_of([GENE_A, MRNA_A, second_piece, exon])] == [
        "A gene has rows on more than one sequence or strand"
    ]


@pytest.mark.parametrize("row_type", sorted(TRANSCRIPT_TYPES))
def test_a_transcript_with_no_gene_and_no_product_fails(row_type):
    row = f"NC_1.1\tRefSeq\t{row_type}\t1\t90\t.\t+\t.\tID=x"
    assert [p.kind for p in problems_of([GENE_A, MRNA_A, row])] == [
        "A transcript with no gene parent has no product"
    ]


def test_a_transcript_with_no_gene_and_no_id_fails():
    row = "NC_1.1\tRefSeq\ttRNA\t1\t90\t.\t+\t.\tproduct=tRNA-Ser"
    assert [p.kind for p in problems_of([row])] == [
        "A tRNA row with no gene parent has no ID"
    ]


def test_a_row_under_a_missing_parent_fails():
    row = "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=exon-1;Parent=rna-missing"
    assert [p.kind for p in problems_of([GENE_A, MRNA_A, row])] == [
        "A exon row comes before its parent"
    ]


def test_a_transcript_with_no_gene_reads_its_exons_and_cds_as_its_own():
    # Made up: were they read as the gene's own rows, the exon would be a
    # gene-level exon and the CDS one beside a transcript, each a problem.
    rows = [
        "NC_1.1\tRefSeq\tmRNA\t1\t90\t.\t+\t.\tID=rna-X",
        "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=exon-X;Parent=rna-X",
        "NC_1.1\tRefSeq\tCDS\t1\t90\t.\t+\t0\tID=cds-P;Parent=rna-X;"
        "protein_id=P.1;product=a protein",
    ]
    [gene] = read_ncbi_gff3(rows).genes
    assert gene.transcripts[0].protein_accession == "P.1"
    assert gene.coding_sequences == []
    assert gene.label == "a protein"


def test_a_row_under_two_transcripts_with_no_gene_is_read_under_both():
    # Made up: each transcript is also a gene (spec section 2, step 8), but
    # the exon has transcript parents, not two gene parents.
    rows = [
        "NC_1.1\tRefSeq\ttRNA\t1\t90\t.\t+\t.\tID=rna-X;product=tRNA-Ser",
        "NC_1.1\tRefSeq\ttRNA\t1\t90\t.\t+\t.\tID=rna-Y;product=tRNA-Leu",
        "NC_1.1\tRefSeq\texon\t1\t90\t.\t+\t.\tID=exon-1;Parent=rna-X,rna-Y",
    ]
    assert [gene.label for gene in read_ncbi_gff3(rows).genes] == [
        "tRNA-Ser",
        "tRNA-Leu",
    ]


@pytest.mark.parametrize("gene_first", [True, False])
def test_a_gene_row_and_a_transcript_with_no_gene_sharing_an_id_fail(gene_first):
    gene = "NC_1.1\tRefSeq\tgene\t1\t90\t.\t+\t.\tID=X;locus_tag=A"
    trna = "NC_1.1\tRefSeq\ttRNA\t1\t90\t.\t+\t.\tID=X;product=tRNA-Ser"
    rows = [gene, trna] if gene_first else [trna, gene]
    assert [p.kind for p in problems_of(rows)] == [
        "A gene row and a transcript with no gene parent share an ID"
    ]


def test_a_transcript_with_no_gene_written_twice_fails():
    trna = "NC_1.1\tRefSeq\ttRNA\t1\t90\t.\t+\t.\tID=X;product=tRNA-Ser"
    assert [p.kind for p in problems_of([trna, trna])] == [
        "A transcript is written as several rows"
    ]


# Made up, after the protein pieces of real viruses (the cases above): a CDS
# whose protein is cut into pieces, and a piece of it.
POLYPROTEIN = CDS_A + ";protein_id=P1.1;product=polyprotein"


def piece(start=1, end=30, strand="+", seq="NC_1.1", attributes="product=piece"):
    return (
        f"{seq}\tRefSeq\tmature_protein_region_of_CDS\t{start}\t{end}\t.\t{strand}"
        f"\t.\tID=id-P1.1:1..10;Parent=cds-A;{attributes}"
    )


def test_a_piece_with_an_accession_and_no_product_is_read():
    [gene] = read_ncbi_gff3(
        [GENE_A, MRNA_A, POLYPROTEIN, piece(attributes="protein_id=P2.1")]
    ).genes
    assert [
        (p.protein_accession, p.product) for p in gene.transcripts[0].protein_pieces
    ] == [("P2.1", None)]


def test_the_pieces_of_a_cds_under_two_transcripts_are_on_both():
    rows = [
        GENE_A,
        MRNA_A,
        MRNA_A.replace("ID=rna-A", "ID=rna-A2"),
        POLYPROTEIN.replace("Parent=rna-A", "Parent=rna-A,rna-A2"),
        piece(),
    ]
    [gene] = read_ncbi_gff3(rows).genes
    assert [[p.row_id for p in t.protein_pieces] for t in gene.transcripts] == [
        ["id-P1.1:1..10"],
        ["id-P1.1:1..10"],
    ]


# The CDS in two rows, with a gap between them.
SPLIT_POLYPROTEIN = [
    POLYPROTEIN.replace("\t90\t", "\t30\t"),
    POLYPROTEIN.replace("\t1\t90\t", "\t61\t90\t"),
]


def test_a_cds_in_several_rows_gives_its_transcript_each_piece_once():
    rows = [GENE_A, MRNA_A, *SPLIT_POLYPROTEIN, piece()]
    [gene] = read_ncbi_gff3(rows).genes
    assert [p.row_id for p in gene.transcripts[0].protein_pieces] == ["id-P1.1:1..10"]


@pytest.mark.parametrize(
    "rows, reason",
    [
        (
            [POLYPROTEIN, piece().replace("ID=id-P1.1:1..10;", "")],
            "A mature_protein_region_of_CDS row has no ID",
        ),
        (
            [POLYPROTEIN, piece(attributes="product=piece;Note=a,b")],
            "has more than one Note",
        ),
        ([POLYPROTEIN, piece(80, 100)], "isn't inside a row of its CDS"),
        ([*SPLIT_POLYPROTEIN, piece(40, 50)], "isn't inside a row of its CDS"),
        ([POLYPROTEIN, piece(strand="-")], "isn't inside a row of its CDS"),
        ([POLYPROTEIN, piece(seq="NC_2.1")], "isn't inside a row of its CDS"),
        # A row that names nothing is skipped, but only where it belongs.
        ([POLYPROTEIN, piece(80, 100, attributes="gbkey=Prot")], "isn't inside"),
        (
            [CDS_A, piece()],
            "Transcript rna-A's CDS has protein pieces but names no protein",
        ),
        (
            [GENE_CDS_A, piece()],
            "CDS cds-A's CDS has protein pieces but names no protein",
        ),
    ]
    + [
        (
            [
                POLYPROTEIN,
                piece(1, 30, attributes=first),
                piece(31, 60, attributes=second),
            ],
            "Protein piece id-P1.1:1..10's rows disagree",
        )
        for first, second in [
            ("protein_id=P2.1", "protein_id=P3.1"),
            ("product=piece", "product=other"),
            ("product=piece;Note=a", "product=piece"),
            # A row that names nothing, after a row of the piece or before one.
            ("product=piece", "gbkey=Prot"),
            ("gbkey=Prot", "product=piece"),
        ]
    ],
)
def test_rejected_protein_pieces(rows, reason):
    if rows[0] != GENE_CDS_A:
        rows = [GENE_A, MRNA_A, *rows]
    else:
        rows = [GENE_A, *rows]
    with pytest.raises(ValueError, match=reason):
        read_ncbi_gff3(rows)


def test_a_piece_s_rows_make_one_piece_from_the_least_start_to_the_greatest_end():
    # In either order: the whole piece runs from the least start to the
    # greatest end.
    rows = [GENE_A, MRNA_A, POLYPROTEIN, piece(30, 60), piece(1, 30)]
    [gene] = read_ncbi_gff3(rows).genes
    [whole] = gene.transcripts[0].protein_pieces
    assert whole.location == Location("NC_1.1", 1, 60, "+")
