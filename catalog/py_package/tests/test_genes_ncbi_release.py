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
    find_release,
    report_release,
)
from catalog_build.load import ncbi_api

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
        SimpleNamespace(biotype=biotype, has_gene_row=True)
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
    genes = genes_of(**P01_COUNTS)
    assert report_release(P01, ncbi_report(P01), None, genes) == Release(
        "WTSI", None, datetime.date(2019, 8, 1)
    )


AEDES = "GCF_002204515.2"
AEDES_SOURCE = "NCBI Aedes aegypti Annotation Release 101"
AEDES_COUNTS = {"protein_coding": 14626, "ncRNA": 4615, "pseudogene": 382}


# Assemblies whose Datasets report names the annotation as its GFF3's
# #!annotation-source line does, each with that line and its genes' counts.
@pytest.mark.parametrize(
    "accession, source, counts, provider, date",
    [
        # NCBI's own.
        (AEDES, AEDES_SOURCE, AEDES_COUNTS, "NCBI RefSeq", datetime.date(2017, 7, 12)),
        # NCBI's own; the report leaves out the line's "RefSeq".
        (
            "GCF_943734845.2",
            "NCBI RefSeq Anopheles funestus Annotation Release 100",
            {"protein_coding": 12092, "ncRNA": 2280, "pseudogene": 447},
            "NCBI RefSeq",
            datetime.date(2022, 7, 14),
        ),
        # S. cerevisiae's, submitted by SGD.
        (
            "GCF_000146045.2",
            "SGD R64-5-1",
            {"protein_coding": 6021, "ncRNA": 438, "pseudogene": 18},
            "SGD",
            datetime.date(2026, 7, 10),
        ),
    ],
)
def test_an_annotation_named_as_its_gff3_has_that_label(
    accession, source, counts, provider, date
):
    release = report_release(
        accession, ncbi_report(accession), source, genes_of(**counts)
    )
    assert release == Release(provider, source, date)


@pytest.mark.parametrize(
    "source",
    [
        "NCBI Aedes aegypti Annotation Release 102",
        None,
        # "RefSeq" anywhere but after the leading "NCBI".
        "NCBI Aedes aegypti RefSeq Annotation Release 101",
        "RefSeq NCBI Aedes aegypti Annotation Release 101",
    ],
)
def test_an_annotation_named_otherwise_fails(source):
    with pytest.raises(ValueError, match=f"'{AEDES_SOURCE}', neither by its provider"):
        report_release(AEDES, ncbi_report(AEDES), source, genes_of(**AEDES_COUNTS))


def test_refseq_is_dropped_only_after_a_leading_ncbi():
    # Made up: "NCBI RefSeq" inside the line, and the report's name without
    # that "RefSeq".
    report = ncbi_report(AEDES)
    report["annotation_info"]["name"] = "X NCBI Aedes aegypti Annotation Release 101"
    source = "X NCBI RefSeq Aedes aegypti Annotation Release 101"
    with pytest.raises(ValueError, match="neither by its provider"):
        report_release(AEDES, report, source, genes_of(**AEDES_COUNTS))


def test_a_name_that_is_the_whole_refseq_line_is_also_that_label():
    # Made up: A. funestus's report, naming it with the line's "RefSeq".
    source = "NCBI RefSeq Anopheles funestus Annotation Release 100"
    report = ncbi_report("GCF_943734845.2")
    report["annotation_info"]["name"] = source
    counts = {"protein_coding": 12092, "ncRNA": 2280, "pseudogene": 447}
    release = report_release("GCF_943734845.2", report, source, genes_of(**counts))
    assert release.label == source


def test_an_ncbi_named_annotation_with_other_gene_counts_fails():
    genes = genes_of(**{**AEDES_COUNTS, "pseudogene": 381})
    with pytest.raises(ValueError, match=f"gene counts for {AEDES} aren't"):
        report_release(AEDES, ncbi_report(AEDES), AEDES_SOURCE, genes)


def test_an_ncbi_named_annotation_without_a_date_fails():
    report = ncbi_report(AEDES)
    del report["annotation_info"]["release_date"]
    with pytest.raises(ValueError, match="doesn't give a provider and release date"):
        report_release(AEDES, report, AEDES_SOURCE, genes_of(**AEDES_COUNTS))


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
        report_release(P01, ncbi_report(P01), None, genes)


def test_every_kind_of_pseudogene_is_counted_as_one():
    genes = genes_of(**{**P01_COUNTS, "pseudogene": 160, "transcribed_pseudogene": 4})
    assert report_release(P01, ncbi_report(P01), None, genes).provider == "WTSI"


def test_a_transcript_with_no_gene_row_isnt_counted():
    transcript = SimpleNamespace(biotype=None, has_gene_row=False)
    genes = [*genes_of(**P01_COUNTS), transcript]
    assert report_release(P01, ncbi_report(P01), None, genes).provider == "WTSI"


def test_a_count_the_report_leaves_out_is_0():
    report = ncbi_report(P01)
    del report["annotation_info"]["stats"]["gene_counts"]["other"]
    genes = genes_of(**{**P01_COUNTS, "other": 0})
    assert report_release(P01, report, None, genes).provider == "WTSI"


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
        report_release(P01, report, None, [])


def test_md5s_are_checked_against_ncbis():
    checksums = ncbi_text(P01, "md5checksums.txt")
    check_md5(checksums, P01_GFF3, "669800b06cbf5ea177ed65d35cb6f8bd")
    with pytest.raises(ValueError, match="isn't the file in NCBI's md5checksums.txt"):
        check_md5(checksums, P01_GFF3, "0" * 32)
    with pytest.raises(ValueError, match="other.gff.gz isn't the file"):
        check_md5(checksums, "other.gff.gz", "669800b06cbf5ea177ed65d35cb6f8bd")


def ncbi_folder(tmp_path, monkeypatch, accession, gff3_name, case, counts):
    """A folder like NCBI's for a fixture's genes, and NCBI's report on them."""
    gff3 = tmp_path / gff3_name
    shutil.copy(DATA / "ncbi_cases" / f"{case}.gff3", gff3)
    md5 = hashlib.md5(gff3.read_bytes()).hexdigest()
    (tmp_path / "md5checksums.txt").write_text(f"{md5}  ./{gff3_name}\n")
    report = ncbi_report(accession)
    report["annotation_info"]["stats"]["gene_counts"] = counts
    answer = {"reports": [report]}

    def post(url, json, timeout):
        assert url == "https://api.ncbi.nlm.nih.gov/datasets/v2/genome/dataset_report"
        assert json["accessions"] == [accession]
        assert json["filters"] == {"assembly_version": "all_assemblies"}
        return SimpleNamespace(
            status_code=200, raise_for_status=lambda: None, json=lambda: answer
        )

    monkeypatch.setattr(ncbi_release.requests, "post", post)
    return SimpleNamespace(accession=accession, gff3=gff3, md5=md5, answer=answer)


@pytest.fixture
def p01(tmp_path, monkeypatch):
    counts = {"total": 4, "protein_coding": 2, "pseudogene": 2}
    return ncbi_folder(
        tmp_path, monkeypatch, P01, P01_GFF3, "pvivax_p01_cds_under_a_gene", counts
    )


P01_RELEASE = Release("WTSI", None, datetime.date(2019, 8, 1))


def release_of(folder, header=(), md5=None):
    lines = [*header, *folder.gff3.read_text(encoding="utf-8").splitlines()]
    annotation = read_ncbi_gff3(lines)
    return find_release(
        folder.accession, str(folder.gff3), md5 or folder.md5, annotation
    )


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
    with pytest.raises(ValueError, match="only part of its release"):
        release_of(p01, header)


def test_an_accession_ncbi_has_no_report_for_fails(p01):
    # NCBI answers {} for one it doesn't know.
    p01.answer.clear()
    with pytest.raises(ValueError, match="no report for GCA_900093555.2"):
        release_of(p01)


def test_a_busy_ncbi_is_asked_again_for_its_report(p01, monkeypatch):
    answers = iter(
        [
            SimpleNamespace(status_code=502, headers={}),
            SimpleNamespace(
                status_code=200, raise_for_status=lambda: None, json=lambda: p01.answer
            ),
        ]
    )
    monkeypatch.setattr(ncbi_release.requests, "post", lambda *a, **k: next(answers))
    monkeypatch.setattr(ncbi_api.time, "sleep", lambda seconds: None)
    assert release_of(p01) == P01_RELEASE


def test_a_gff3_that_is_not_ncbis_fails(p01):
    with pytest.raises(ValueError, match=f"{P01_GFF3} isn't the file"):
        release_of(p01, md5="0" * 32)


def test_an_ncbi_named_gff3_gets_its_release_from_ncbi(tmp_path, monkeypatch):
    # Two of Aedes' genes, with its header, which gives no #!annotation-date.
    aedes = ncbi_folder(
        tmp_path,
        monkeypatch,
        AEDES,
        "GCF_002204515.2_AaegL5.0_genomic.gff.gz",
        "aedes_genes_sharing_a_name",
        {"total": 2, "non_coding": 2},
    )
    assert release_of(aedes) == Release(
        "NCBI RefSeq", AEDES_SOURCE, datetime.date(2017, 7, 12)
    )
