"""Publish Anton's P. vivax gene alignments for the gene pages' Variation tab.

    python -m catalog_build.genes.publish_gene_alignments \\
        --archive core_relaxed_archive.tar.gz --bucket <bucket>

(run from catalog/py_package, with AWS credentials that can write to the
bucket). The archive must be the one SOURCE names. Its aligned FASTA files go
into a ZIP unchanged, the ZIP to snapshots/<build_id>.zip, and the pin to the
backend, ready to commit.
"""

import argparse
import hashlib
import io
import re
import tarfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import boto3

from catalog_build.genes.publish_gene_snapshot import (
    REPO_ROOT,
    upload_to_store,
    write_pin,
)

# Temporary: this, the ZIP and its pin go when Rico's alignments replace
# Anton's.
DEFAULT_PIN = (
    REPO_ROOT / "backend" / "api" / "app" / "data" / "genes" / "alignments-pin.json"
)

SOURCE = {
    "source_url": "https://github.com/nekrut/Pv4-pangenome/blob/"
    "276fcbc93ea14fe59c1f57c025d0225abe219ace/"
    "v3/work/06_msa/core_relaxed_archive.tar.gz",
    "source_sha256": "98b115e4d08ce91f389abdbbe94c98f2d5d1cd5dbd7277421dfdda874f091207",
}
BUILD_ID = "pv4-core-relaxed-276fcbc9"

# How the backend reads these files: which assembly's genes they are named
# after, the reference sequence's name in each file and the label the page
# gives it, and the strains whose differences are shown apart from the rest.
READING = {
    "assembly_accession": "GCA_900093555.2",
    "reference": "PvP01_REF",
    "reference_label": "P01",
    "separate_strains": ["PvSY56"],
}

ALIGNMENT = re.compile(
    r"(?P<locus_tag>[A-Za-z0-9_]+)\.(?P<kind>protein|codon)\.aln\.fa"
)
SUMMARY = re.compile(r"summary_shard\d+\.tsv")

# A fixed time for every member, so the same archive always gives the same ZIP.
_ZIP_TIME = (2026, 1, 1, 0, 0, 0)


def alignments_zip(archive: bytes) -> bytes:
    """A ZIP of the archive's aligned FASTA files, each as written.

    Members are named by their file name alone, in name order. Anton's
    summary tables are left out.

    Raises:
        ValueError: a file isn't an alignment or a summary, a name appears
            twice, or a gene lacks its protein or codon file.
    """
    files: Dict[str, bytes] = {}
    kinds: Dict[str, set] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            if member.isdir():
                continue
            name = member.name.rsplit("/", 1)[-1]
            if SUMMARY.fullmatch(name):
                continue
            match = ALIGNMENT.fullmatch(name)
            if not member.isfile() or match is None:
                raise ValueError(f"{member.name} isn't a gene's alignment")
            if name in files:
                raise ValueError(f"{name} appears twice")
            extracted = tar.extractfile(member)
            assert extracted is not None  # a regular file, checked above
            files[name] = extracted.read()
            kinds.setdefault(match["locus_tag"], set()).add(match["kind"])
    for locus_tag, found in sorted(kinds.items()):
        if found != {"protein", "codon"}:
            raise ValueError(f"{locus_tag} has only its {found.pop()} alignment")

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, files[name])
    return out.getvalue()


def publish_gene_alignments(
    archive: Path, bucket: str, pin_path: Path, out_dir: Path, s3: Any
) -> Dict[str, Any]:
    """Check the archive is SOURCE's, upload its ZIP, and write the pin."""
    content = archive.read_bytes()
    sha256 = hashlib.sha256(content).hexdigest()
    if sha256 != SOURCE["source_sha256"]:
        raise ValueError(f"{archive}: its sha256 is {sha256}, not SOURCE's")
    path = out_dir / f"{BUILD_ID}.zip"
    path.write_bytes(alignments_zip(content))
    pin = {
        "build_id": BUILD_ID,
        **upload_to_store(path, bucket, f"snapshots/{BUILD_ID}.zip", s3),
        **READING,
        **SOURCE,
    }
    write_pin(pin, pin_path)
    return pin


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        description="Upload Anton's gene alignments to the gene data store and pin them."
    )
    parser.add_argument("--archive", required=True, type=Path, help="Anton's .tar.gz")
    parser.add_argument("--bucket", required=True, help="Gene data store bucket")
    parser.add_argument(
        "--pin", type=Path, default=DEFAULT_PIN, help="Pin file to write"
    )
    parser.add_argument(
        "--out-dir", type=Path, default=Path("."), help="Where to write the ZIP"
    )
    args = parser.parse_args(argv)
    pin = publish_gene_alignments(
        args.archive, args.bucket, args.pin, args.out_dir, boto3.client("s3")
    )
    print(f"Published {pin['url']}\nPinned in {args.pin}")


if __name__ == "__main__":
    main()
