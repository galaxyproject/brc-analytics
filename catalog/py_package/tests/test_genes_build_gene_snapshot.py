import datetime
import gzip
import hashlib
import json
import re
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path

import duckdb
import pydantic
import pytest
import yaml
from catalog_build.genes import build_gene_snapshot as bgs
from catalog_build.genes.ncbi_release import Release, find_release
from catalog_build.genes.publish_gene_snapshot import BUILD_ID

EXCERPT = Path(__file__).parent / "data" / "ncbi_cases" / "pfalciparum_3d7.gff3"
EXCERPT_CDS = EXCERPT.with_name("pfalciparum_3d7_cds_from_genomic.fna")

AMA1_UID = bgs.gene_uid("GCF_000002765.6", "gene-PF3D7_1133400")

P01_RELEASE = Release("WTSI", None, datetime.date(2019, 8, 1))

CATALOG = [
    {
        "accession": "GCF_000002765.6",
        "isRef": "Yes",
        "ncbiTaxonomyId": "36329",
        "speciesTaxonomyId": "5833",
        "taxonomicLevelIsolate": "Plasmodium falciparum 3D7",
        "taxonomicLevelSpecies": "Plasmodium falciparum",
        "taxonomicLevelStrain": None,
        "ucscBrowserUrl": "https://genome.ucsc.edu/h/GCF_000002765.6",
    },
    {
        "accession": "GCA_900093555.2",
        "isRef": "No",
        "ncbiTaxonomyId": "5855",
        "speciesTaxonomyId": "5855",
        "taxonomicLevelIsolate": None,
        "taxonomicLevelSpecies": "Plasmodium vivax",
        "taxonomicLevelStrain": None,
        "ucscBrowserUrl": "https://genome.ucsc.edu/h/GCA_900093555.2",
    },
    {
        "accession": "GCF_001865355.1",
        "isRef": "Yes",
        "ncbiTaxonomyId": "117008",
        "speciesTaxonomyId": "117008",
        "taxonomicLevelIsolate": None,
        "taxonomicLevelSpecies": "Cryptosporidium andersoni",
        "taxonomicLevelStrain": None,
        "ucscBrowserUrl": "https://genome.ucsc.edu/h/GCF_001865355.1",
    },
    {
        "accession": "GCF_002815375.1",
        "isRef": "Yes",
        "ncbiTaxonomyId": "162145",
        "speciesTaxonomyId": "162145",
        "taxonomicLevelIsolate": None,
        "taxonomicLevelSpecies": "Human metapneumovirus",
        "taxonomicLevelStrain": None,
        "ucscBrowserUrl": None,
    },
    {
        "accession": "GCF_009858895.2",
        "isRef": "No",
        "ncbiTaxonomyId": "2697049",
        "speciesTaxonomyId": "3418604",
        "taxonomicLevelIsolate": None,
        "taxonomicLevelSpecies": "Betacoronavirus pandemicum",
        "taxonomicLevelStrain": None,
        "ucscBrowserUrl": None,
    },
    {
        "accession": "GCF_000853345.1",
        "isRef": "No",
        "ncbiTaxonomyId": "11978",
        "speciesTaxonomyId": "3433199",
        "taxonomicLevelIsolate": None,
        "taxonomicLevelSpecies": "Vesivirus felis",
        "taxonomicLevelStrain": "Vesivirus felis strain Urbana",
        "ucscBrowserUrl": None,
    },
]


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "assemblies.json"
    path.write_text(json.dumps(CATALOG))
    return path


def build(accession, gff3, out, catalog):
    """A snapshot of one assembly."""
    source = bgs.GeneSource(accession=accession, gff3=str(gff3))
    return bgs.build_gene_snapshot([source], out, catalog)


def excerpt_rows(tmp_path, catalog, gff3=EXCERPT, accession="GCF_000002765.6"):
    with open(gff3, encoding="utf-8") as fh:
        annotation = bgs.read_ncbi_gff3(fh)
    added = bgs.annotation_rows(
        annotation,
        P01_RELEASE,
        accession,
        bgs.fetch_file(str(gff3), tmp_path),
        bgs.assembly_row(catalog, accession),
    )
    return {"snapshot": [bgs.snapshot_row()], **added}


@contextmanager
def written_case(tmp_path, catalog, name, accession):
    """A case's snapshot, built through annotation_rows because build_gene_snapshot
    needs a release, which these cases' GFF3s don't give."""
    out = tmp_path / "genes.duckdb"
    gff3 = EXCERPT.with_name(f"{name}.gff3")
    bgs.write_snapshot(excerpt_rows(tmp_path, catalog, gff3, accession), out)
    with duckdb.connect(str(out), read_only=True) as con:
        yield con


@pytest.fixture
def snapshot(tmp_path, catalog):
    out = tmp_path / "genes.duckdb"
    counts = build("GCF_000002765.6", EXCERPT, out, catalog)
    con = duckdb.connect(str(out), read_only=True)
    yield con, counts
    con.close()


@pytest.fixture
def old_file(tmp_path):
    """A file that a failed build must leave as it was."""
    out = tmp_path / "genes.duckdb"
    out.write_bytes(b"the old file")
    yield out
    assert out.read_bytes() == b"the old file"


def test_gene_uids_are_stable():
    # The Genes page's examples link to these.
    assert AMA1_UID == uuid.UUID("d9049485-ed74-5455-98c2-5dc13eef544a")
    pvs230 = bgs.gene_uid("GCA_900093555.2", "gene-PVP01_0415800")
    assert pvs230 == uuid.UUID("aa81e668-721e-5480-89ab-ee319c445b75")
    frameshift = bgs.gene_uid("GCF_001865355.1", "gene-cand_004980")
    assert frameshift == uuid.UUID("b46fcf9b-f9f1-50f1-ab2e-b59f912b098b")


def test_build_id_is_the_time_and_one_a_pin_can_name():
    build_id = bgs.snapshot_row()["build_id"]
    assert re.fullmatch(r"temp-\d{4}-\d\d-\d\dT\d{6}Z", build_id)
    assert BUILD_ID.fullmatch(build_id)


def test_counts(snapshot):
    _, counts = snapshot
    assert counts == {
        "snapshot": 1,
        "assembly": 1,
        "annotation_set_version": 1,
        "annotation_file_version": 2,
        "gene": 4,
        "transcript": 5,
        "coding_sequence": 0,
        "protein_piece": 0,
        "alt_id": 21,
        "search_term": 40,
        "coding_dna": 2,
    }


def test_assembly_row_comes_from_the_catalog(snapshot):
    con, _ = snapshot
    assert con.execute("SELECT * FROM assembly").fetchall() == [
        (
            "GCF_000002765.6",
            "Plasmodium falciparum 3D7",
            "36329",
            "5833",
            True,
            "https://genome.ucsc.edu/h/GCF_000002765.6",
        )
    ]


def test_annotation_set_version_is_named_from_the_file(snapshot):
    con, _ = snapshot
    asv_id, publisher, provider, label, date, genes_as_of, sha256 = con.execute(
        "SELECT asv_id, publisher, provider, release_label, release_date,"
        " genes_as_of, publisher_file_sha256 FROM annotation_set_version"
    ).fetchone()
    assert asv_id == f"ncbi-refseq-GCF_000002765.6-{sha256[:8]}"
    assert (publisher, provider, label) == (
        "NCBI RefSeq",
        "Community Annotation",
        "RS_2026_09",
    )
    assert (date, genes_as_of) == (datetime.date(2026, 9, 18), None)
    file_sha256, url = con.execute(
        "SELECT sha256, url FROM annotation_file_version"
        " JOIN annotation_set_version ON sha256 = publisher_file_sha256"
    ).fetchone()
    assert file_sha256 == sha256
    assert url == str(EXCERPT)


def test_the_gff3_and_the_coding_dna_are_recorded(snapshot):
    con, _ = snapshot
    recorded = con.execute(
        "SELECT url, sha256 FROM annotation_file_version JOIN annotation_set_version"
        " USING (asv_id) ORDER BY url"
    ).fetchall()
    assert recorded == [
        (str(path), hashlib.sha256(path.read_bytes()).hexdigest())
        for path in (EXCERPT, EXCERPT_CDS)
    ]


def stored_dna(con):
    return {
        locus_tag: (bases, dna)
        for locus_tag, bases, dna in con.execute(
            "SELECT locus_tag, bases, dna FROM coding_dna JOIN gene"
            " USING (gene_uid, asv_id)"
        ).fetchall()
    }


def test_coding_dna_is_stored_for_the_genes_that_have_it(snapshot):
    con, _ = snapshot
    stored = stored_dna(con)
    # The tRNA gene and the pseudogene have none. PF3D7_0105400 has two coding
    # sequences, of 402 and 423 bases.
    assert {tag: (bases, len(dna)) for tag, (bases, dna) in stored.items()} == {
        "PF3D7_0105400": (423, 423),
        "PF3D7_1133400": (1869, 1869),
    }
    assert stored["PF3D7_1133400"][1].startswith("ATGAGAAAATTATACTGCGTATTA")


def test_coding_dna_is_stored_compressed(snapshot):
    con, _ = snapshot
    assert con.execute(
        "SELECT DISTINCT compression FROM pragma_storage_info('coding_dna')"
        " WHERE column_name = 'dna' AND segment_type = 'VARCHAR'"
    ).fetchall() == [("ZSTD",)]


def test_aliases(snapshot):
    con, _ = snapshot
    rows = con.execute(
        "SELECT value, type, value_lower, value_unversioned FROM alt_id"
        " WHERE gene_uid = ? ORDER BY type, value",
        [AMA1_UID],
    ).fetchall()
    assert rows == [
        ("PF3D7_1133400", "locus_tag", "pf3d7_1133400", "pf3d7_1133400"),
        ("AMA1", "name", "ama1", "ama1"),
        ("810891", "ncbi_gene_id", "810891", "810891"),
        ("XP_001348015.1", "protein_accession", "xp_001348015.1", "xp_001348015"),
        ("AMA1", "symbol", "ama1", "ama1"),
        ("XM_001347979.2", "transcript_id", "xm_001347979.2", "xm_001347979"),
    ]


def test_old_locus_tags_keep_their_versions(snapshot):
    # Only accessions lose their version: PF3D7_0105400.1 is a former locus
    # tag of its own, not a version of PF3D7_0105400.
    con, _ = snapshot
    assert con.execute(
        "SELECT value_unversioned FROM alt_id WHERE type = 'old_locus_tag'"
        " ORDER BY value"
    ).fetchall() == [("pf3d7_0105400.1",), ("pf3d7_0105400.2",)]


def test_a_frameshift_note_is_stored(tmp_path, catalog):
    with written_case(
        tmp_path, catalog, "candersoni_frameshift_gene", "GCF_001865355.1"
    ) as con:
        assert con.execute(
            "SELECT locus_tag, frameshift_note FROM gene"
        ).fetchall() == [("cand_004980", "nonfunctional due to frameshift")]


def test_gene_and_transcript_rows_are_stored_as_read(snapshot):
    con, _ = snapshot
    assert con.execute(
        'SELECT locus_tag, name, symbol, biotype, seq_name, start, "end", strand,'
        " present, latest, frameshift_note FROM gene WHERE gene_uid = ?",
        [AMA1_UID],
    ).fetchone() == (
        "PF3D7_1133400",
        "AMA1",
        "AMA1",
        "protein_coding",
        "NC_037282.1",
        1292966,
        1296696,
        "+",
        True,
        True,
        None,
    )
    # A gene with no symbol: its Name is its locus tag.
    assert con.execute(
        "SELECT name, symbol FROM gene WHERE locus_tag = 'PF3D7_0105400'"
    ).fetchone() == ("PF3D7_0105400", None)
    # PF3D7_0105400's shorter transcript, whose span isn't the gene's.
    assert con.execute(
        "SELECT transcript_id, transcript_product, protein_accession,"
        ' protein_product, biotype, seq_name, start, "end", strand, latest'
        " FROM transcript WHERE gff3_row_id = 'rna-XM_024473365.1'"
    ).fetchone() == (
        "XM_024473365.1",
        "uncharacterized protein",
        "XP_024328984.1",
        "uncharacterized protein",
        "mRNA",
        "NC_004325.2",
        226681,
        227285,
        "-",
        True,
    )


def test_transcript_and_protein_products_are_stored_apart(tmp_path, catalog):
    out = tmp_path / "genes.duckdb"
    gff3 = EXCERPT.with_name("pfalciparum_3d7_products_differ.gff3")
    build("GCF_000002765.6", gff3, out, catalog)
    con = duckdb.connect(str(out), read_only=True)
    try:
        assert con.execute(
            "SELECT transcript_product, protein_product FROM transcript"
        ).fetchall() == [
            (
                "ATP-dependent DNA/RNA helicase PSH1",
                "putative ATP-dependent RNA helicase",
            )
        ]
    finally:
        con.close()


def test_coding_sequences_are_stored_as_read(tmp_path, catalog):
    with written_case(
        tmp_path, catalog, "pvivax_p01_cds_under_a_gene", "GCA_900093555.2"
    ) as con:
        assert con.execute(
            "SELECT g.locus_tag, c.gff3_row_id, c.protein_accession,"
            " c.protein_product, c.latest, c.asv_id = g.asv_id"
            " FROM coding_sequence c JOIN gene g USING (gene_uid)"
            " ORDER BY g.locus_tag"
        ).fetchall() == [
            ("PVP01_0005470", "cds-PVP01_0005470", None, None, True, True),
            (
                "PVP01_0100200",
                "cds-VUZ93023.1",
                "VUZ93023.1",
                "PIR protein",
                True,
                True,
            ),
            (
                "PVP01_0415800",
                "cds-VUZ93809.1",
                "VUZ93809.1",
                "6-cysteine protein P230, putative",
                True,
                True,
            ),
            (
                "PVP01_1201100",
                "cds-PVP01_1201100",
                None,
                "PIR protein, pseudogene",
                True,
                True,
            ),
        ]
        assert con.execute("SELECT count(*) FROM transcript").fetchone() == (0,)


def test_a_coding_sequence_s_protein_and_product_find_its_gene(tmp_path, catalog):
    with written_case(
        tmp_path, catalog, "pvivax_p01_cds_under_a_gene", "GCA_900093555.2"
    ) as con:
        # The pseudogenes have no protein, so no alias.
        assert con.execute(
            "SELECT value, value_unversioned FROM alt_id"
            " WHERE type = 'protein_accession' ORDER BY value"
        ).fetchall() == [("VUZ93023.1", "vuz93023"), ("VUZ93809.1", "vuz93809")]
        assert con.execute(
            "SELECT s.term, s.type, s.display FROM search_term s"
            " JOIN gene g USING (gene_uid) WHERE g.locus_tag = 'PVP01_0415800'"
            " AND s.type IN ('protein_accession', 'protein_product') ORDER BY s.term"
        ).fetchall() == [
            ("6-cysteine", "protein_product", "6-cysteine protein P230, putative"),
            ("cysteine", "protein_product", "6-cysteine protein P230, putative"),
            ("p230", "protein_product", "6-cysteine protein P230, putative"),
            ("vuz93809", "protein_accession", "VUZ93809.1"),
            ("vuz93809.1", "protein_accession", "VUZ93809.1"),
        ]


PIECE_COLUMNS = (
    "cut_from_row_id, gff3_row_id, protein_accession, product, note, seq_name,"
    ' start, "end", strand, latest'
)


def test_protein_pieces_are_stored_with_the_protein_they_are_cut_from(
    tmp_path, catalog
):
    with written_case(
        tmp_path, catalog, "sarscov2_protein_pieces", "GCF_009858895.2"
    ) as con:
        assert con.execute(
            "SELECT cut_from_row_id, count(*) FROM protein_piece"
            " GROUP BY ALL ORDER BY ALL"
        ).fetchall() == [("cds-YP_009724389.1", 15), ("cds-YP_009725295.1", 11)]
        assert con.execute(
            f"SELECT {PIECE_COLUMNS} FROM protein_piece"
            " WHERE protein_accession = 'YP_009725307.1'"
        ).fetchall() == [
            (
                "cds-YP_009724389.1",
                "id-YP_009724389.1:4393..5324",
                "YP_009725307.1",
                "RNA-dependent RNA polymerase",
                "nsp12; NiRAN and RdRp; produced by pp1ab only",
                "NC_045512.2",
                13442,
                16236,
                "+",
                True,
            )
        ]
        # A piece finds its gene by its accession and the words of its
        # product, but not by its note.
        terms = con.execute(
            "SELECT term, type, display FROM search_term"
            " WHERE term IN ('yp_009725307', 'polymerase', 'nsp12')"
            " ORDER BY term"
        ).fetchall()
        assert terms == [
            ("polymerase", "protein_product", "RNA-dependent RNA polymerase"),
            ("yp_009725307", "protein_accession", "YP_009725307.1"),
        ]


def test_the_pieces_of_a_transcript_s_protein_are_the_transcript_s(tmp_path, catalog):
    with written_case(
        tmp_path, catalog, "feline_calicivirus_protein_pieces", "GCF_000853345.1"
    ) as con:
        assert con.execute(
            "SELECT cut_from_row_id, count(*) FROM protein_piece GROUP BY ALL"
        ).fetchall() == [("rna-FCVgp1", 8)]
        # A transcript's pieces find the gene too: p5.6 is NP_783303.1.
        assert con.execute(
            "SELECT term, type FROM search_term"
            " WHERE term IN ('np_783303', 'p5.6') ORDER BY term"
        ).fetchall() == [
            ("np_783303", "protein_accession"),
            ("p5.6", "protein_product"),
        ]


def test_every_protein_of_a_gene_is_stored_and_finds_it(tmp_path, catalog):
    with written_case(
        tmp_path, catalog, "metapneumovirus_two_proteins", "GCF_002815375.1"
    ) as con:
        assert con.execute(
            "SELECT protein_accession, protein_product FROM coding_sequence"
            " ORDER BY protein_accession"
        ).fetchall() == [
            ("YP_009513269.1", "matrix protein 2-1"),
            ("YP_009513270.1", "matrix protein 2-2"),
        ]
        assert con.execute(
            "SELECT value FROM alt_id WHERE type = 'protein_accession' ORDER BY value"
        ).fetchall() == [("YP_009513269.1",), ("YP_009513270.1",)]


def test_an_empty_gene_is_stored_and_found_by_its_locus_tag(tmp_path, catalog):
    with written_case(
        tmp_path, catalog, "pvivax_p01_centromere", "GCA_900093555.2"
    ) as con:
        assert con.execute("SELECT locus_tag, biotype FROM gene").fetchall() == [
            ("PVP01_CEN02", "other")
        ]
        assert con.execute("SELECT count(*) FROM transcript").fetchone() == (0,)
        assert con.execute("SELECT count(*) FROM coding_sequence").fetchone() == (0,)
        assert con.execute(
            "SELECT value FROM alt_id WHERE type = 'locus_tag'"
        ).fetchall() == [("PVP01_CEN02",)]
        assert con.execute(
            "SELECT term FROM search_term WHERE type = 'locus_tag'"
        ).fetchall() == [("pvp01_cen02",)]


def test_transcripts_without_an_id_have_no_alias(snapshot):
    con, _ = snapshot
    assert con.execute(
        "SELECT gff3_row_id FROM transcript WHERE transcript_id IS NULL"
        " ORDER BY gff3_row_id"
    ).fetchall() == [("rna-PF3D7_0203500",), ("rna-mrna.PF3D7_0100500-RA",)]
    assert con.execute(
        "SELECT count(*) FROM alt_id WHERE type = 'transcript_id'"
    ).fetchone() == (3,)


def test_tables_declare_their_keys(snapshot):
    con, _ = snapshot
    constraints = con.execute(
        "SELECT table_name, constraint_type FROM duckdb_constraints()"
        " WHERE constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY')"
    ).fetchall()
    primary = {table for table, kind in constraints if kind == "PRIMARY KEY"}
    foreign = {table for table, kind in constraints if kind == "FOREIGN KEY"}
    assert primary == {
        "snapshot",
        "assembly",
        "annotation_set_version",
        "annotation_file_version",
        "gene",
        "transcript",
        "coding_sequence",
        "protein_piece",
        "coding_dna",
        "alt_id",
    }
    assert foreign == {
        "annotation_set_version",
        "annotation_file_version",
        "gene",
        "transcript",
        "coding_sequence",
        "protein_piece",
        "coding_dna",
        "alt_id",
        "search_term",
    }


def test_the_snapshot_records_how_product_words_were_made(snapshot):
    con, _ = snapshot
    assert con.execute(
        "SELECT search_stop_words, search_min_word_length FROM snapshot"
    ).fetchone() == (
        ["and", "domain", "family", "like", "of", "protein", "putative", "the"],
        3,
    )


def test_search_terms(snapshot):
    con, _ = snapshot
    rows = con.execute(
        "SELECT term, type, display, assembly_accession, species_taxonomy_id,"
        " type_rank FROM search_term WHERE gene_uid = ? ORDER BY term, type",
        [AMA1_UID],
    ).fetchall()
    product = "apical membrane antigen 1"
    assert [row[3:5] for row in rows] == [("GCF_000002765.6", "5833")] * len(rows)
    assert [
        (term, type_, display, rank) for term, type_, display, *_, rank in rows
    ] == [
        ("810891", "ncbi_gene_id", "810891", 1),
        ("ama1", "name", "AMA1", 0),
        ("ama1", "symbol", "AMA1", 1),
        ("antigen", "protein_product", product, 4),
        ("antigen", "transcript_product", product, 4),
        ("apical", "protein_product", product, 4),
        ("apical", "transcript_product", product, 4),
        ("membrane", "protein_product", product, 4),
        ("membrane", "transcript_product", product, 4),
        ("pf3d7_1133400", "locus_tag", "PF3D7_1133400", 0),
        # Accessions with and without their version.
        ("xm_001347979", "transcript_id", "XM_001347979.2", 1),
        ("xm_001347979.2", "transcript_id", "XM_001347979.2", 1),
        ("xp_001348015", "protein_accession", "XP_001348015.1", 1),
        ("xp_001348015.1", "protein_accession", "XP_001348015.1", 1),
    ]


def test_search_terms_are_stored_in_term_order(snapshot):
    # So a prefix of a term is a range of rows, which DuckDB reads by
    # skipping the row groups outside it.
    con, _ = snapshot
    terms = [term for (term,) in con.execute("SELECT term FROM search_term").fetchall()]
    assert terms == sorted(terms)


def test_search_terms_are_each_stored_once(snapshot):
    # search_term has no primary key to enforce it.
    con, _ = snapshot
    assert (
        con.execute(
            "SELECT term, type, gene_uid FROM search_term"
            " GROUP BY ALL HAVING count(*) > 1"
        ).fetchall()
        == []
    )


def test_a_product_word_two_transcripts_share_is_one_term(snapshot):
    # PF3D7_0105400's two transcripts are both "uncharacterized protein".
    con, _ = snapshot
    assert con.execute(
        "SELECT term, type FROM search_term s JOIN gene g USING (gene_uid)"
        " WHERE g.locus_tag = 'PF3D7_0105400' AND type_rank = 4 ORDER BY type"
    ).fetchall() == [
        ("uncharacterized", "protein_product"),
        ("uncharacterized", "transcript_product"),
    ]


def test_transcript_and_protein_products_give_their_own_words(tmp_path, catalog):
    out = tmp_path / "genes.duckdb"
    gff3 = EXCERPT.with_name("pfalciparum_3d7_products_differ.gff3")
    build("GCF_000002765.6", gff3, out, catalog)
    con = duckdb.connect(str(out), read_only=True)
    try:
        rows = con.execute(
            "SELECT type, list(term ORDER BY term) FROM search_term"
            " WHERE type_rank = 4 GROUP BY type ORDER BY type"
        ).fetchall()
    finally:
        con.close()
    assert rows == [
        ("protein_product", ["atp", "atp-dependent", "dependent", "helicase", "rna"]),
        (
            "transcript_product",
            [
                "atp",
                "atp-dependent",
                "dependent",
                "dna",
                "dna/rna",
                "helicase",
                "psh1",
                "rna",
            ],
        ),
    ]


@pytest.mark.parametrize(
    "product, words",
    [
        ("apical membrane antigen 1", ["apical", "membrane", "antigen"]),
        # Stop words and words of 1 or 2 characters are left out.
        (
            "putative protein of the DnaJ family, like domain and an ORF",
            ["dnaj", "orf"],
        ),
        # Punctuation around a word is trimmed.
        (
            "erythrocyte membrane protein 1 (PfEMP1), exon 1",
            ["erythrocyte", "membrane", "pfemp1", "exon"],
        ),
        # Hyphenated and slashed words are kept whole and as their parts.
        (
            "ATP-dependent DNA/RNA helicase",
            ["atp-dependent", "atp", "dependent", "dna/rna", "dna", "rna", "helicase"],
        ),
        # Each word once.
        (
            "tRNA ligase, tRNA-binding",
            ["trna", "ligase", "trna-binding", "binding"],
        ),
        ("", []),
    ],
)
def test_product_words(product, words):
    assert bgs.product_words(product) == words


def test_duplicate_key_fails_and_keeps_the_old_file(tmp_path, catalog, old_file):
    rows = excerpt_rows(tmp_path, catalog)
    rows["gene"].append(rows["gene"][0])
    with pytest.raises(duckdb.ConstraintException):
        bgs.write_snapshot(rows, old_file)
    assert not (tmp_path / "genes.duckdb.partial").exists()


def copy_with_gtf(gff3, folder, old, new):
    """A copy of a GFF3 in `folder`, with its GTF beside it, changed."""
    gtf = gff3.with_suffix(".gtf").read_text()
    assert old in gtf
    (folder / gff3.name).with_suffix(".gtf").write_text(gtf.replace(old, new))
    return shutil.copy(gff3, folder)


def test_gff3_and_gtf_disagreeing_rejects_the_assembly(tmp_path, catalog):
    out = tmp_path / "genes.duckdb"
    gff3 = copy_with_gtf(EXCERPT, tmp_path, 'gene "AMA1"', 'gene "AMA-1"')
    with pytest.raises(
        ValueError, match="rejected(.|\n)*symbol: 1 .e.g. PF3D7_1133400"
    ):
        build("GCF_000002765.6", gff3, out, catalog)


def test_coding_dna_for_other_proteins_rejects_the_assembly(
    tmp_path, catalog, old_file
):
    gff3 = copy_with_gtf(EXCERPT, tmp_path, "AMA1", "AMA1")
    cds = EXCERPT_CDS.read_text()
    assert "protein_id=XP_001348015.1" in cds
    (tmp_path / EXCERPT_CDS.name).write_text(
        cds.replace("protein_id=XP_001348015.1", "protein_id=XP_001348015.2")
    )
    with pytest.raises(
        ValueError, match="XP_001348015.1_3191 matches no gene.s CDS rows"
    ):
        build("GCF_000002765.6", gff3, old_file, catalog)


def test_missing_coding_dna_stops_the_build(tmp_path, catalog, old_file):
    gff3 = copy_with_gtf(EXCERPT, tmp_path, "AMA1", "AMA1")
    with pytest.raises(FileNotFoundError, match=EXCERPT_CDS.name):
        build("GCF_000002765.6", gff3, old_file, catalog)


def test_reference_that_does_not_resolve_fails(tmp_path, catalog):
    rows = excerpt_rows(tmp_path, catalog)
    rows["transcript"][0]["gene_uid"] = str(uuid.uuid4())
    with pytest.raises(duckdb.ConstraintException):
        bgs.write_snapshot(rows, tmp_path / "genes.duckdb")


def test_assembly_missing_from_the_catalog_fails(tmp_path, catalog):
    with pytest.raises(ValueError, match="not in the catalog"):
        build("GCF_999999999.1", EXCERPT, tmp_path / "genes.duckdb", catalog)


def test_gff3_for_another_assembly_fails(tmp_path):
    catalog = tmp_path / "assemblies.json"
    catalog.write_text(json.dumps([{**CATALOG[0], "accession": "GCF_999999999.1"}]))
    with pytest.raises(ValueError, match="is for GCF_000002765.6"):
        build("GCF_999999999.1", EXCERPT, tmp_path / "genes.duckdb", catalog)


def test_gff3_for_another_version_of_the_assembly_fails(tmp_path):
    catalog = tmp_path / "assemblies.json"
    catalog.write_text(json.dumps([{**CATALOG[0], "accession": "GCF_000002765.5"}]))
    with pytest.raises(ValueError, match="is for GCF_000002765.6"):
        build("GCF_000002765.5", EXCERPT, tmp_path / "genes.duckdb", catalog)


@pytest.mark.parametrize(
    "header_line, changed",
    [
        (
            "#!genome-build-accession NCBI_Assembly:GCF_000002765.6",
            "#!genome-build-accession NCBI_Assembly:GCF_000002765.5",
        ),
        ("#!annotation-date 09/18/2026", ""),
    ],
)
def test_gtf_of_another_release_rejects_the_assembly(
    tmp_path, catalog, header_line, changed
):
    gff3 = copy_with_gtf(EXCERPT, tmp_path, header_line, changed)
    with pytest.raises(ValueError, match="rejected(.|\n)*header"):
        build("GCF_000002765.6", gff3, tmp_path / "genes.duckdb", catalog)


def test_gff3_that_does_not_name_its_assembly_fails(tmp_path, catalog):
    gff3 = tmp_path / "x_genomic.gff3"
    gff3.write_text(
        "".join(
            line
            for line in EXCERPT.read_text().splitlines(keepends=True)
            if not line.startswith("#!genome-build-accession")
        )
    )
    with pytest.raises(ValueError, match="doesn't name its assembly"):
        build("GCF_000002765.6", gff3, tmp_path / "genes.duckdb", catalog)


P01_GFF3 = EXCERPT.with_name("pvivax_p01_cds_under_a_gene.gff3")
P01_CDS = P01_GFF3.with_name(f"{P01_GFF3.stem}_cds_from_genomic.fna")
P01_CENTROMERE_GFF3 = EXCERPT.with_name("pvivax_p01_centromere.gff3")


def test_the_release_found_for_the_gff3_is_stored(tmp_path, catalog, monkeypatch):
    # Compressed, as NCBI's are: its md5 is the compressed file's.
    path = tmp_path / "p01_genomic.gff.gz"
    for source, name in (
        (P01_GFF3, path.name),
        (P01_GFF3.with_suffix(".gtf"), "p01_genomic.gtf.gz"),
        (P01_CDS, "p01_cds_from_genomic.fna.gz"),
    ):
        (tmp_path / name).write_bytes(gzip.compress(source.read_bytes()))

    def find_release(accession, gff3, gff3_md5, annotation):
        assert (accession, gff3) == ("GCA_900093555.2", str(path))
        assert gff3_md5 == hashlib.md5(path.read_bytes()).hexdigest()
        assert len(annotation.genes) == 4
        return P01_RELEASE

    monkeypatch.setattr(bgs, "find_release", find_release)
    out = tmp_path / "genes.duckdb"
    build("GCA_900093555.2", path, out, catalog)
    with duckdb.connect(str(out), read_only=True) as con:
        assert con.execute(
            "SELECT publisher, provider, release_label, release_date"
            " FROM annotation_set_version"
        ).fetchall() == [("NCBI GenBank", "WTSI", None, datetime.date(2019, 8, 1))]
        assert stored_dna(con)["PVP01_0415800"][0] == 8178


def test_gff3_that_gives_only_part_of_its_release_fails(tmp_path, catalog):
    gff3 = tmp_path / "x_genomic.gff3"
    gff3.write_text(
        EXCERPT.read_text().replace(
            "#!annotation-source Community Annotation GCF_000002765.6-RS_2026_09",
            "#!annotation-source Community Annotation",
        )
    )
    out = tmp_path / "genes.duckdb"
    with pytest.raises(ValueError, match="only part of its release"):
        build("GCF_000002765.6", gff3, out, catalog)
    assert not out.exists()


@pytest.fixture
def p01_release(monkeypatch):
    """Gives P01's excerpts, which don't give their release, P01's."""

    def release(accession, gff3, gff3_md5, annotation):
        if accession == "GCA_900093555.2":
            return P01_RELEASE
        return find_release(accession, gff3, gff3_md5, annotation)

    monkeypatch.setattr(bgs, "find_release", release)


def both(p01_gff3=P01_GFF3):
    return [
        bgs.GeneSource(accession="GCF_000002765.6", gff3=str(EXCERPT)),
        bgs.GeneSource(accession="GCA_900093555.2", gff3=str(p01_gff3)),
    ]


def tables(path):
    """Each table's rows but the snapshot table's, without the times of the build."""
    with duckdb.connect(str(path), read_only=True) as con:
        names = [
            n
            for (n,) in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()
        ]
        times = "COLUMNS(c -> c NOT IN ('retrieved_at', 'first_seen'))"
        return {
            name: con.execute(f"SELECT {times} FROM {name}").fetchall()
            for name in names
            if name != "snapshot"
        }


def test_two_assemblies_are_stored_as_when_built_alone(tmp_path, catalog, p01_release):
    out = tmp_path / "both.duckdb"
    bgs.build_gene_snapshot(both(), out, catalog)
    alone = []
    for source in both():
        path = tmp_path / f"{source.accession}.duckdb"
        bgs.build_gene_snapshot([source], path, catalog)
        alone.append(tables(path))
    assert [len(rows["gene"]) for rows in alone] == [4, 4]
    assert {name: sorted(rows, key=repr) for name, rows in tables(out).items()} == {
        name: sorted(alone[0][name] + alone[1][name], key=repr) for name in alone[0]
    }


def test_one_rejected_assembly_stops_the_build(
    tmp_path, catalog, p01_release, old_file
):
    gff3 = copy_with_gtf(P01_GFF3, tmp_path, "PVP01_", "PVP02_")
    with pytest.raises(ValueError, match="GCA_900093555.2 rejected: its GFF3 and"):
        bgs.build_gene_snapshot(both(gff3), old_file, catalog)


def test_any_error_names_its_assembly(tmp_path, catalog, old_file):
    with pytest.raises(FileNotFoundError) as exc_info:
        bgs.build_gene_snapshot(both(tmp_path / "no.gff3"), old_file, catalog)
    assert exc_info.value.__notes__ == [
        "Nothing was written: GCA_900093555.2 can't be built"
    ]


def test_an_assembly_listed_twice_fails(catalog, old_file):
    source = both()[0]
    with pytest.raises(duckdb.ConstraintException, match='key "GCF_000002765.6"'):
        bgs.build_gene_snapshot([source, source], old_file, catalog)


def write_sources(path, sources):
    listed = [source.model_dump() for source in sources]
    path.write_text(yaml.safe_dump({"gene_sources": listed}))
    return str(path)


def test_the_command_builds_the_list_and_reports_each_assembly(
    tmp_path, catalog, p01_release, capsys
):
    sources = write_sources(tmp_path / "sources.yml", both(P01_CENTROMERE_GFF3))
    out = tmp_path / "genes.duckdb"
    bgs.main(["--sources", sources, "--out", str(out), "--catalog", str(catalog)])
    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == [
        "GCF_000002765.6: 4 genes",
        "GCA_900093555.2: 1 genes",
        "In all:",
    ]
    assert {"assembly: 2", "gene: 5", "transcript: 5"} <= set(lines[3:])
    assert out.exists()


def test_an_empty_list_fails(tmp_path, catalog, old_file):
    sources = write_sources(tmp_path / "sources.yml", [])
    with pytest.raises(pydantic.ValidationError, match="at least 1 item"):
        bgs.main(
            ["--sources", sources, "--out", str(old_file), "--catalog", str(catalog)]
        )


def test_the_command_builds_the_repos_list_by_default(tmp_path, monkeypatch):
    built = []

    def build_gene_snapshot(sources, out, catalog):
        built.extend(source.accession for source in sources)
        return {}

    monkeypatch.setattr(bgs, "build_gene_snapshot", build_gene_snapshot)
    bgs.main(["--out", str(tmp_path / "genes.duckdb")])
    assert {"GCF_000002765.6", "GCA_900093555.2"} <= set(built)
