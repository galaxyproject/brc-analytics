import datetime
import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from catalog_build.genes import ncbi_release
from catalog_build.genes.ncbi_gff3 import read_ncbi_gff3
from catalog_build.genes.ncbi_release import (
    Release,
    check_md5,
    features_last_changed,
    find_release,
    submitted_annotation,
)

DATA = Path(__file__).parent / "data"
# Copied from NCBI: files of an assembly's folder, and the accession and
# annotation_info of its Datasets report.
NCBI = DATA / "ncbi_release"
P01 = "GCA_900093555.2"
P01_GFF3 = "GCA_900093555.2_GCA_900093555_genomic.gff.gz"


def ncbi_text(accession, name):
    return (NCBI / accession / name).read_text(encoding="utf-8")


def ncbi_report(accession):
    return json.loads(ncbi_text(accession, "dataset_report.json"))


def genes_of(**counts):
    return [
        SimpleNamespace(biotype=biotype)
        for biotype, count in counts.items()
        for _ in range(count)
    ]


# P01's genes by biotype.
P01_COUNTS = {
    "protein_coding": 6519,
    "pseudogene": 164,
    "tRNA": 68,
    "rRNA": 50,
    "snoRNA": 25,
    "ncRNA": 6,
    "snRNA": 4,
    "other": 2,
}


def test_p01s_provider_and_date_are_its_reports():
    assert submitted_annotation(P01, ncbi_report(P01), genes_of(**P01_COUNTS)) == (
        "WTSI",
        datetime.date(2019, 8, 1),
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"protein_coding": 6518},
        {"tRNA": 69},
        {"pseudogene": 165},
        {"other": 3},
        # The same total: a gene that lost its CDS rows.
        {"protein_coding": 6518, "other": 3},
    ],
)
def test_other_gene_counts_fail(changes):
    genes = genes_of(**{**P01_COUNTS, **changes})
    with pytest.raises(ValueError, match="gene counts for GCA_900093555.2 aren't"):
        submitted_annotation(P01, ncbi_report(P01), genes)


def test_every_kind_of_pseudogene_is_counted_as_one():
    genes = genes_of(**{**P01_COUNTS, "pseudogene": 160, "transcribed_pseudogene": 4})
    assert submitted_annotation(P01, ncbi_report(P01), genes)[0] == "WTSI"


def test_a_count_the_report_leaves_out_is_0():
    report = ncbi_report(P01)
    del report["annotation_info"]["stats"]["gene_counts"]["other"]
    genes = genes_of(**{**P01_COUNTS, "other": 0})
    assert submitted_annotation(P01, report, genes)[0] == "WTSI"


@pytest.mark.parametrize(
    "report",
    [
        {},
        {"annotation_info": {"provider": "WTSI"}},
        {"annotation_info": {"release_date": "2019-08-01"}},
    ],
)
def test_a_report_without_the_provider_or_date_fails(report):
    with pytest.raises(ValueError, match="doesn't give a provider and release date"):
        submitted_annotation(P01, report, [])


def test_an_annotation_not_named_by_its_provider_fails():
    # Aedes aegypti's (GCF_002204515.2) has a release number in its name.
    name = "NCBI Aedes aegypti Annotation Release 101"
    info = {"name": name, "provider": "NCBI RefSeq", "release_date": "2017-07-12"}
    with pytest.raises(ValueError, match=f"'{name}', not by its provider"):
        submitted_annotation("GCF_002204515.2", {"annotation_info": info}, [])


@pytest.mark.parametrize(
    "accession, day",
    [
        (P01, datetime.date(2020, 6, 17)),
        # Leishmania infantum: written 2020/02/25; its locations last changed in 2015.
        ("GCF_000002875.2", datetime.date(2020, 2, 25)),
    ],
)
def test_genes_as_of_is_when_features_last_changed(accession, day):
    hashes = ncbi_text(accession, "annotation_hashes.txt")
    assert features_last_changed(accession, hashes) == day


def test_hashes_that_are_not_the_assemblys_fail():
    others = ncbi_text("GCF_000002875.2", "annotation_hashes.txt")
    for hashes in (others, others.splitlines()[0], ""):
        with pytest.raises(ValueError, match="isn't for GCA_900093555.2"):
            features_last_changed(P01, hashes)


def test_md5s_are_checked_against_ncbis():
    checksums = ncbi_text(P01, "md5checksums.txt")
    hashes = (NCBI / P01 / "annotation_hashes.txt").read_bytes()
    check_md5(checksums, P01_GFF3, "669800b06cbf5ea177ed65d35cb6f8bd")
    check_md5(checksums, "annotation_hashes.txt", hashlib.md5(hashes).hexdigest())
    with pytest.raises(ValueError, match="isn't the file in NCBI's md5checksums.txt"):
        check_md5(checksums, P01_GFF3, "0" * 32)
    with pytest.raises(ValueError, match="other.gff.gz isn't the file"):
        check_md5(checksums, "other.gff.gz", "669800b06cbf5ea177ed65d35cb6f8bd")


@pytest.fixture
def p01(tmp_path, monkeypatch):
    """A folder like NCBI's for four of P01's genes, and NCBI's report on them."""
    gff3 = tmp_path / P01_GFF3
    shutil.copy(DATA / "ncbi_cases" / "pvivax_p01_cds_under_a_gene.gff3", gff3)
    hashes = tmp_path / "annotation_hashes.txt"
    shutil.copy(NCBI / P01 / "annotation_hashes.txt", hashes)
    md5s = {f.name: hashlib.md5(f.read_bytes()).hexdigest() for f in (gff3, hashes)}
    checksums = "".join(f"{md5}  ./{name}\n" for name, md5 in md5s.items())
    (tmp_path / "md5checksums.txt").write_text(checksums)
    report = ncbi_report(P01)
    counts = {"total": 4, "protein_coding": 2, "pseudogene": 2}
    report["annotation_info"]["stats"]["gene_counts"] = counts
    answer = {"reports": [report]}

    def post(url, json, timeout):
        assert url == "https://api.ncbi.nlm.nih.gov/datasets/v2/genome/dataset_report"
        assert json["accessions"] == [P01]
        assert json["filters"] == {"assembly_version": "all_assemblies"}
        return SimpleNamespace(
            status_code=200, raise_for_status=lambda: None, json=lambda: answer
        )

    monkeypatch.setattr(ncbi_release.requests, "post", post)
    return SimpleNamespace(gff3=gff3, md5=md5s[P01_GFF3], answer=answer)


P01_RELEASE = Release(
    "WTSI", None, datetime.date(2019, 8, 1), datetime.date(2020, 6, 17)
)


def release_of(p01, header=(), md5=None):
    lines = [*header, *p01.gff3.read_text(encoding="utf-8").splitlines()]
    return find_release(P01, str(p01.gff3), md5 or p01.md5, read_ncbi_gff3(lines))


def test_a_gff3_without_its_release_gets_ncbis(p01):
    assert release_of(p01) == P01_RELEASE


def test_a_source_without_a_label_or_date_gets_ncbis(p01):
    # As in Encephalitozoon cuniculi's GFF3 (GCF_000091225.2).
    assert release_of(p01, ["#!annotation-source INSDC submitter"]) == P01_RELEASE


@pytest.mark.parametrize(
    "header",
    [
        ["#!annotation-source Community Annotation GCF_000002765.6-RS_2026_09"],
        ["#!annotation-date 09/18/2026"],
    ],
)
def test_part_of_a_release_in_the_header_fails(p01, header):
    with pytest.raises(ValueError, match="doesn't give its release"):
        release_of(p01, header)


def test_an_accession_ncbi_has_no_report_for_fails(p01):
    # NCBI answers {} for one it doesn't know.
    p01.answer.clear()
    with pytest.raises(ValueError, match="no report for GCA_900093555.2"):
        release_of(p01)


def test_a_gff3_that_is_not_ncbis_fails(p01):
    with pytest.raises(ValueError, match=f"{P01_GFF3} isn't the file"):
        release_of(p01, md5="0" * 32)


def test_annotation_hashes_that_are_not_ncbis_fail(p01):
    hashes = p01.gff3.with_name("annotation_hashes.txt")
    hashes.write_text(hashes.read_text().replace("2020-06-17", "2020-06-18"))
    with pytest.raises(ValueError, match="annotation_hashes.txt isn't the file"):
        release_of(p01)
