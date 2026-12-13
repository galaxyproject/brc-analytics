import hashlib
import io
import json
import tarfile
import zipfile

import pytest
from catalog_build.genes import publish_gene_alignments as pga

PROTEIN = b">PvP01_REF\nMK-L\n>Sal-I\nMKAL\n"
CODON = b">PvP01_REF\nATGAAA---TTA\n>Sal-I\nATGAAAGCATTA\n"
SUMMARY = b"gene_id\tn_strains\r\nPVP01_0105900\t8\r\n"


def make_archive(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        directory = tarfile.TarInfo("core_relaxed")
        directory.type = tarfile.DIRTYPE
        tar.addfile(directory)
        for name, content in files.items():
            info = tarfile.TarInfo(f"core_relaxed/{name}")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return out.getvalue()


GOOD = {
    "PVP01_0105900.protein.aln.fa": PROTEIN,
    "PVP01_0105900.codon.aln.fa": CODON,
    "summary_shard0.tsv": SUMMARY,
}


def members(content):
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def test_the_alignments_are_copied_as_written_without_the_summaries():
    assert members(pga.alignments_zip(make_archive(GOOD))) == {
        "PVP01_0105900.codon.aln.fa": CODON,
        "PVP01_0105900.protein.aln.fa": PROTEIN,
    }


def test_the_same_archive_gives_the_same_zip():
    archive = make_archive(GOOD)
    assert pga.alignments_zip(archive) == pga.alignments_zip(archive)


@pytest.mark.parametrize("kind", ["protein", "codon"])
def test_a_gene_needs_both_alignments(kind):
    files = {k: v for k, v in GOOD.items() if f".{kind}." not in k}
    with pytest.raises(ValueError, match="PVP01_0105900 has only"):
        pga.alignments_zip(make_archive(files))


@pytest.mark.parametrize(
    "name", ["PVP01 0105900.protein.aln.fa", "notes.txt", "PVP01_0105900.tree.fa"]
)
def test_any_other_file_stops_it(name):
    with pytest.raises(ValueError, match="isn't a gene's alignment"):
        pga.alignments_zip(make_archive({**GOOD, name: b">x\nM\n"}))


def test_a_file_in_two_folders_stops_it():
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for folder in ("a", "b"):
            info = tarfile.TarInfo(f"{folder}/PVP01_0105900.protein.aln.fa")
            info.size = len(PROTEIN)
            tar.addfile(info, io.BytesIO(PROTEIN))
    with pytest.raises(ValueError, match="appears twice"):
        pga.alignments_zip(out.getvalue())


def test_publish_checks_the_archive_uploads_its_zip_and_writes_the_pin(
    tmp_path, monkeypatch
):
    archive = tmp_path / "core_relaxed_archive.tar.gz"
    archive.write_bytes(make_archive(GOOD))
    monkeypatch.setitem(
        pga.SOURCE,
        "source_sha256",
        hashlib.sha256(archive.read_bytes()).hexdigest(),
    )
    uploads = []

    def upload(path, bucket, key, s3):
        uploads.append((path.read_bytes(), bucket, key, s3))
        return {"url": "https://genes.test/z.zip", "sha256": "ab", "size": 3}

    # upload_to_store's own contract is tested with the snapshot's publisher.
    monkeypatch.setattr(pga, "upload_to_store", upload)
    pin_path = tmp_path / "alignments-pin.json"
    pga.publish_gene_alignments(archive, "genes", pin_path, tmp_path, "client")

    assert uploads == [
        (
            pga.alignments_zip(archive.read_bytes()),
            "genes",
            f"snapshots/{pga.BUILD_ID}.zip",
            "client",
        )
    ]
    assert json.loads(pin_path.read_text()) == {
        "build_id": pga.BUILD_ID,
        "url": "https://genes.test/z.zip",
        "sha256": "ab",
        "size": 3,
        "assembly_accession": "GCA_900093555.2",
        "reference": "PvP01_REF",
        "reference_label": "P01",
        "separate_strains": ["PvSY56"],
        "source_url": pga.SOURCE["source_url"],
        "source_sha256": pga.SOURCE["source_sha256"],
    }


def test_another_archive_is_not_published(tmp_path, monkeypatch):
    archive = tmp_path / "core_relaxed_archive.tar.gz"
    archive.write_bytes(make_archive(GOOD))
    monkeypatch.setattr(pga, "upload_to_store", None)  # fails if called
    pin_path = tmp_path / "alignments-pin.json"
    with pytest.raises(ValueError, match="not SOURCE's"):
        pga.publish_gene_alignments(archive, "genes", pin_path, tmp_path, "client")
    assert not pin_path.exists()
