"""Where a gene's protein differs between strains, from Anton's alignments."""

import zipfile

import pytest

from app.core.config import GENE_ALIGNMENTS_PIN_PATH
from app.core.dependencies import get_gene_alignments
from app.services import gene_alignments as ga
from app.services.gene_snapshot import read_pin
from tests.genes_helpers import GENE_ALIGNMENTS, alignment_pin, alignments_zip

PVS230 = "PVP01_0415800"
RIBOSOMAL = "PVP01_0105900"
MISMATCHED = "PVP01_0913800"


def loaded(path, pin=None):
    service = ga.GeneAlignmentService(lambda _stop: (path, pin or alignment_pin()))
    service._load()
    return service


@pytest.fixture(scope="module")
def alignments(gene_alignments_zip_path):
    return loaded(gene_alignments_zip_path)


@pytest.fixture
def variation_client(gene_client, alignments):
    gene_client.app.dependency_overrides[get_gene_alignments] = lambda: alignments
    return gene_client


def by_position(positions):
    return {p["position"]: p["residues"] for p in positions}


def test_pvs230_differs_at_18_positions_and_pvsy56_at_64_more(
    variation_client, gene_uid
):
    response = variation_client.get(f"/api/v1/genes/{gene_uid(PVS230)}/variation")
    assert response.status_code == 200
    body = response.json()
    strains = ["P01", "Sal-I", "PvW1", "PAM", "PvSY56", "PvT01", "PvC01", "MHC087"]
    assert body["strains"] == strains
    assert body["reference"] == "P01"
    assert body["separateStrains"] == ["PvSY56"]
    assert body["proteinLength"] == 2725
    between = by_position(body["between"])
    assert len(between) == 18
    assert len(body["separateOnly"]) == 64
    assert dict(zip(strains, between[264], strict=True)) == {
        "P01": "D",
        "Sal-I": "A",
        "PvW1": "A",
        "PAM": "A",
        "PvSY56": "A",
        "PvT01": "D",
        "PvC01": "A",
        "MHC087": "A",
    }
    assert set(between[2407]) == {"N", "K"} and between[2407][0] == "N"
    [at_264] = [p for p in body["between"] if p["position"] == 264]
    assert at_264["differs"] == [False, True, True, True, True, False, True, True]
    assert body["sourceUrl"] == alignment_pin().source_url


def test_a_gene_the_strains_dont_differ_in_has_no_positions(variation_client, gene_uid):
    response = variation_client.get(f"/api/v1/genes/{gene_uid(RIBOSOMAL)}/variation")
    assert response.status_code == 200
    body = response.json()
    assert len(body["strains"]) == 8
    assert body["between"] == [] and body["separateOnly"] == []


@pytest.mark.parametrize(
    "locus_tag",
    [
        MISMATCHED,  # its alignment's P01 DNA isn't the gene data's
        "PF3D7_1133400",  # AMA1, of another assembly
    ],
)
def test_a_gene_without_an_alignment_of_its_dna_is_not_found(
    variation_client, gene_uid, locus_tag
):
    uid = gene_uid(locus_tag)
    assert variation_client.get(f"/api/v1/genes/{uid}/variation").status_code == 404
    response = variation_client.get(
        f"/api/v1/genes/{uid}/variation/alignment", params={"sequence": "protein"}
    )
    assert response.status_code == 404


def test_a_gene_of_the_assembly_missing_from_the_zip_is_not_found(
    tmp_path, gene_client, gene_uid
):
    path = alignments_zip(tmp_path / "a.zip", leave_out=RIBOSOMAL)
    service = loaded(path)
    gene_client.app.dependency_overrides[get_gene_alignments] = lambda: service
    uid = gene_uid(RIBOSOMAL)
    assert gene_client.get(f"/api/v1/genes/{uid}/variation").status_code == 404


def test_a_gene_of_another_assembly_is_not_found(
    gene_client, gene_uid, gene_alignments_zip_path
):
    # Pvs230's alignment is in the ZIP, but the pin says the ZIP is 3D7's.
    service = loaded(
        gene_alignments_zip_path, alignment_pin(assembly_accession="GCF_000002765.6")
    )
    gene_client.app.dependency_overrides[get_gene_alignments] = lambda: service
    uid = gene_uid(PVS230)
    assert gene_client.get(f"/api/v1/genes/{uid}/variation").status_code == 404


def test_an_unknown_gene_is_not_found(variation_client):
    uid = "00000000-0000-0000-0000-000000000000"
    assert variation_client.get(f"/api/v1/genes/{uid}/variation").status_code == 404


@pytest.mark.parametrize("sequence", ["protein", "codon"])
def test_the_alignment_downloads_as_published(variation_client, gene_uid, sequence):
    response = variation_client.get(
        f"/api/v1/genes/{gene_uid(PVS230)}/variation/alignment",
        params={"sequence": sequence},
    )
    assert response.status_code == 200
    name = f"{PVS230}.{sequence}.aln.fa"
    assert response.content == (GENE_ALIGNMENTS / name).read_bytes()
    assert response.headers["content-disposition"] == f'attachment; filename="{name}"'


def test_an_alignment_of_another_kind_is_refused(variation_client, gene_uid):
    response = variation_client.get(
        f"/api/v1/genes/{gene_uid(PVS230)}/variation/alignment",
        params={"sequence": "tree"},
    )
    assert response.status_code == 422


def test_unloaded_alignments_are_unavailable(gene_client, gene_uid):
    service = ga.GeneAlignmentService(lambda _stop: (_ for _ in ()).throw(OSError()))
    service._load()
    gene_client.app.dependency_overrides[get_gene_alignments] = lambda: service
    uid = gene_uid(PVS230)
    assert gene_client.get(f"/api/v1/genes/{uid}/variation").status_code == 503
    # The gene itself is still served.
    assert gene_client.get(f"/api/v1/genes/{uid}").status_code == 200


def test_without_gene_data_the_alignments_are_unavailable(alignments, gene_uid):
    from tests.genes_helpers import make_client

    class NoSnapshot:
        snapshot = None

    client = make_client(NoSnapshot())  # type: ignore[arg-type]
    client.app.dependency_overrides[get_gene_alignments] = lambda: alignments
    uid = gene_uid(PVS230)
    assert client.get(f"/api/v1/genes/{uid}/variation").status_code == 503


# The pure functions, on small alignments.

REF = "R"


@pytest.mark.parametrize(
    "residues,counted",
    [
        ("MA", True),
        ("M-", False),  # a gap
        ("M*", False),  # a stop
        ("MX", False),  # an unknown amino acid
    ],
)
def test_only_two_amino_acids_are_a_difference(residues, counted):
    protein = {REF: residues[0], "S": residues[1]}
    between, separate = ga.differing_positions(protein, REF, frozenset())
    assert (len(between) == 1) is counted and separate == []


def test_positions_follow_the_references_own_amino_acids():
    protein = {REF: "M-KL", "S": "MAKV"}
    between, _ = ga.differing_positions(protein, REF, frozenset())
    # Column 2, where the reference has none, is skipped and not numbered.
    assert [(p.position, p.residues, p.differs) for p in between] == [
        (3, ["L", "V"], [False, True])
    ]


def test_a_difference_only_a_separate_strain_has_is_listed_apart():
    protein = {REF: "MK", "S": "MK", "Odd": "ML"}
    between, separate = ga.differing_positions(protein, REF, frozenset({"Odd"}))
    assert between == []
    assert [(p.position, p.residues) for p in separate] == [(2, ["K", "K", "L"])]


def test_a_gap_stop_or_unknown_amino_acid_doesnt_differ_from_the_reference():
    protein = {REF: "K", "S": "R", "Gap": "-", "Stop": "*", "Unknown": "X"}
    [found], _ = ga.differing_positions(protein, REF, frozenset())
    assert found.differs == [False, True, False, False, False]


def test_a_difference_between_the_others_is_not_set_apart():
    protein = {REF: "K", "S": "R", "Odd": "L"}
    between, separate = ga.differing_positions(protein, REF, frozenset({"Odd"}))
    assert len(between) == 1 and separate == []


ALIGNED = ga.dna_digest("ATG---AAA")


def test_the_coding_dna_matches_whole():
    assert ga.is_coding_dna(ALIGNED, "ATGAAA")


def test_the_coding_dna_matches_less_its_stop_codon():
    assert ga.is_coding_dna(ALIGNED, "ATGAAATAA")


@pytest.mark.parametrize("dna", ["ATGAAAGGG", "ATGAAC", "ATGAA"])
def test_other_dna_doesnt_match(dna):
    assert not ga.is_coding_dna(ALIGNED, dna)


def test_nothing_differs_from_an_unknown_reference_amino_acid():
    protein = {REF: "X", "S": "K", "T": "R"}
    [found], _ = ga.differing_positions(protein, REF, frozenset())
    assert found.differs == [False, False, False]


# The ZIP is checked whole when it loads.

PROTEIN = ">R\nMK\n>S\nML\n"
CODON = ">R\nATGAAA\n>S\nATGCTA\n"


def write_zip(path, files):
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


@pytest.mark.parametrize(
    "files",
    [
        {"G1.protein.aln.fa": PROTEIN},  # no codon file
        {"G1.protein.aln.fa": PROTEIN, "G1.codon.aln.fa": CODON, "x.txt": ""},
        {"G1.protein.aln.fa": ">S\nML\n", "G1.codon.aln.fa": ">S\nATGCTA\n"},
        {"G1.protein.aln.fa": ">R\nMK\n>R\nML\n", "G1.codon.aln.fa": CODON},
        {"G1.protein.aln.fa": ">R\nMK\n>S\nM\n", "G1.codon.aln.fa": CODON},
        {"G1.protein.aln.fa": ">R\nMK\n>S\nM1\n", "G1.codon.aln.fa": CODON},
        {"G1.protein.aln.fa": PROTEIN, "G1.codon.aln.fa": ">R\nATGAA\n>S\nATGCT\n"},
        {"G1.protein.aln.fa": PROTEIN, "G1.codon.aln.fa": ">R\nATGAAA\n>T\nATGCTA\n"},
        {"G1.protein.aln.fa": "MK\n>R\nMK\n", "G1.codon.aln.fa": CODON},
    ],
    ids=[
        "a gene without a codon file",
        "a file that isn't an alignment",
        "no reference",
        "a repeated name",
        "sequences of different lengths",
        "a character that isn't an amino acid",
        "a codon file not three times as long",
        "files that name other sequences",
        "a sequence before any name",
    ],
)
def test_a_malformed_zip_is_refused_whole(tmp_path, files):
    good = {"G0.protein.aln.fa": PROTEIN, "G0.codon.aln.fa": CODON}
    path = write_zip(tmp_path / "a.zip", {**good, **files})
    with zipfile.ZipFile(path) as zf, pytest.raises(ga.AlignmentsRejected):
        ga.check_zip(zf, REF)
    service = loaded(path, alignment_pin(reference=REF))
    assert not service.ready


def test_a_good_zip_lists_its_genes(tmp_path):
    files = {"G0.protein.aln.fa": PROTEIN, "G0.codon.aln.fa": CODON}
    with zipfile.ZipFile(write_zip(tmp_path / "a.zip", files)) as zf:
        assert ga.check_zip(zf, REF) == {"G0": ga.dna_digest("ATGAAA")}


def test_the_whole_test_zip_loads(alignments):
    assert alignments.ready


@pytest.mark.skipif(
    not GENE_ALIGNMENTS_PIN_PATH.exists(), reason="no alignments are published yet"
)
def test_the_committed_alignments_pin_is_one_this_release_reads():
    pin = read_pin(GENE_ALIGNMENTS_PIN_PATH, ga.GeneAlignmentPin)
    assert pin.url.endswith(f"/snapshots/{pin.build_id}.zip")
    assert pin.assembly_accession == alignment_pin().assembly_accession


def test_the_alignments_load_once_however_often_started(gene_alignments_zip_path):
    calls = []

    def find(_stop):
        calls.append(1)
        return gene_alignments_zip_path, alignment_pin()

    service = ga.GeneAlignmentService(find)
    service.start()
    service.start()
    service._loader.join(timeout=10)
    assert calls == [1] and service.ready
    service.close()


def test_closing_closes_the_zip(gene_alignments_zip_path):
    service = loaded(gene_alignments_zip_path)
    zf = service._loaded.zip
    service.close()
    assert zf.fp is None


def test_a_load_finishing_after_close_leaves_nothing_open(gene_alignments_zip_path):
    opened = []
    real_open = ga._open

    def spy(path, pin):
        loaded = real_open(path, pin)
        opened.append(loaded.zip)
        return loaded

    service = ga.GeneAlignmentService(
        lambda _stop: (gene_alignments_zip_path, alignment_pin())
    )
    service.close()
    ga._open, saved = spy, ga._open
    try:
        service._load()
    finally:
        ga._open = saved
    assert not service.ready
    assert opened[0].fp is None
