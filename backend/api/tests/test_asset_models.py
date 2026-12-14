"""Tests for the asset catalog's records: producer entries, bundle manifests,
and the recipe hash and bundle id they're keyed on."""

import copy

import pytest
from pydantic import ValidationError

from app.models.assets import (
    AssemblyAssetsResponse,
    BundleManifest,
    Producer,
    RecipeInput,
    bundle_id,
    recipe_hash,
    run_hash,
)

ACCESSION = "GCF_009858895.2"
GENOME_SHA = "a" * 64
READS_SHA = "b" * 64
# recipe_hash of PRODUCER v1 on the two inputs below. Bundle ids embed it, so
# this must never change.
GOLDEN_RECIPE_HASH = "5a07d3177a78b412f82a6022260e502b0e964fe56180bfcf33113966ea1e5ebc"
INPUTS = {
    "genome": {
        "sha256": GENOME_SHA,
        "size": 30515,
        "source": "https://example.org/genomes/GCF_009858895.2.fa.gz",
    },
    "reads": {"sha256": READS_SHA, "size": 1000, "source": "sars2_reads.fastqsanger"},
}
GALAXY = "https://usegalaxy.org"
INVOCATION_ID = "f" * 16
# run_hash of GALAXY and INVOCATION_ID; like the recipe hash, never changes.
GOLDEN_RUN_HASH = "ca96297f4955bda66efb74285811ceeb60d8c9ba76921dfcd39bf74323f1c66d"
GOLDEN_BUNDLE_ID = (
    f"read-coverage-v1-{ACCESSION}-{GOLDEN_RECIPE_HASH[:12]}-{GOLDEN_RUN_HASH[:8]}"
)
DATASET_IDS = [f"{n:016x}" for n in range(1, 6)]


def producer_entry():
    return {
        "id": "read-coverage",
        "version": 1,
        "title": "Read coverage",
        "workflow": {"file": "workflows/read-coverage.gxwf.yml"},
        "inputs": [
            {"label": "genome", "datatype": "fasta"},
            {"label": "reads", "datatype": "fastqsanger"},
        ],
        "outputs": [
            {
                "label": "alignments",
                "role": "alignments",
                "filename": "alignments.bam",
                "datatype": "bam",
                "index": {
                    "metadata_file": "bam_index",
                    "filename": "alignments.bam.bai",
                },
            },
            {
                "label": "coverage",
                "role": "coverage",
                "filename": "coverage.bw",
                "datatype": "bigwig",
            },
            {
                "label": "mapping_stats",
                "role": "mapping-stats",
                "filename": "mapping-stats.txt",
                "datatype": "txt",
            },
        ],
    }


def file_entry(role, filename, datatype, dataset_id, index=None):
    entry = {
        "role": role,
        "filename": filename,
        "datatype": datatype,
        "dataset_id": dataset_id,
        "url": f"{GALAXY}/api/datasets/{dataset_id}/display?to_ext={datatype}",
        "size": 1234,
        "sha256": "c" * 64,
    }
    if index:
        entry["index"] = index
    return entry


def manifest_entry():
    """A manifest for producer_entry() that passes every check."""
    return {
        "schema_version": 1,
        "bundle_id": GOLDEN_BUNDLE_ID,
        "published_at": "2026-11-23T12:00:00Z",
        "producer": {"id": "read-coverage", "version": 1},
        "subject": {"assembly": ACCESSION},
        "recipe": {"inputs": copy.deepcopy(INPUTS), "recipe_hash": GOLDEN_RECIPE_HASH},
        "galaxy": {
            "base_url": GALAXY,
            "invocation_id": INVOCATION_ID,
            "history_id": "e" * 16,
            "workflow_id": "d" * 32,
        },
        "files": [
            file_entry(
                "alignments",
                "alignments.bam",
                "bam",
                DATASET_IDS[0],
                index={
                    "filename": "alignments.bam.bai",
                    "url": f"{GALAXY}/api/datasets/{DATASET_IDS[0]}"
                    "/metadata_file?metadata_file=bam_index",
                    "size": 96,
                    "sha256": "d" * 64,
                },
            ),
            file_entry("coverage", "coverage.bw", "bigwig", DATASET_IDS[1]),
            file_entry("mapping-stats", "mapping-stats.txt", "txt", DATASET_IDS[2]),
        ],
        "ro_crate": file_entry("ro-crate", "ro-crate.zip", "zip", DATASET_IDS[3]),
    }


def digests(inputs):
    return {label: RecipeInput(**digest) for label, digest in inputs.items()}


def comparison_producer_entry():
    """A producer that compares the assembly with another: its two inputs
    are the two genomes."""
    entry = producer_entry()
    entry["id"] = "synteny"
    entry["inputs"] = [
        {"label": "genome", "datatype": "fasta", "source": "assembly_fasta"},
        {"label": "query", "datatype": "fasta", "source": "compared_assembly_fasta"},
    ]
    return entry


# Recipe hash and bundle id


def test_recipe_hash_is_pinned():
    assert recipe_hash("read-coverage", 1, digests(INPUTS)) == GOLDEN_RECIPE_HASH


def test_recipe_hash_ignores_input_sources():
    # Only the digests name a recipe; where an input came from is recorded
    # beside them, and the hash's canonical form never changes.
    moved = {
        label: {**digest, "source": f"https://elsewhere.example/{label}"}
        for label, digest in INPUTS.items()
    }
    assert recipe_hash("read-coverage", 1, digests(moved)) == GOLDEN_RECIPE_HASH


def test_recipe_hash_ignores_input_order():
    reordered = {"reads": INPUTS["reads"], "genome": INPUTS["genome"]}
    assert recipe_hash("read-coverage", 1, digests(reordered)) == GOLDEN_RECIPE_HASH


@pytest.mark.parametrize(
    "producer_id, version, inputs",
    [
        ("read-coverage", 2, INPUTS),
        ("other", 1, INPUTS),
        (
            "read-coverage",
            1,
            {**INPUTS, "reads": {**INPUTS["reads"], "sha256": "0" * 64}},
        ),
        ("read-coverage", 1, {**INPUTS, "reads": {**INPUTS["reads"], "size": 1001}}),
        ("read-coverage", 1, {"genome": INPUTS["genome"], "reads2": INPUTS["reads"]}),
    ],
)
def test_recipe_hash_changes_with_any_part(producer_id, version, inputs):
    assert recipe_hash(producer_id, version, digests(inputs)) != GOLDEN_RECIPE_HASH


def test_bundle_id():
    assert (
        bundle_id("read-coverage", 1, ACCESSION, GOLDEN_RECIPE_HASH, GOLDEN_RUN_HASH)
        == "read-coverage-v1-GCF_009858895.2-5a07d3177a78-ca96297f"
    )


def test_run_hash_is_pinned():
    assert run_hash(GALAXY, INVOCATION_ID) == GOLDEN_RUN_HASH


@pytest.mark.parametrize(
    "base_url, invocation_id",
    [
        ("https://usegalaxy.eu", INVOCATION_ID),
        (GALAXY + "/", INVOCATION_ID),
        (GALAXY, "e" * 16),
    ],
)
def test_run_hash_changes_with_either_part(base_url, invocation_id):
    assert run_hash(base_url, invocation_id) != GOLDEN_RUN_HASH


# Producer entries


def test_producer_valid():
    producer = Producer.model_validate(producer_entry())
    assert producer.outputs[0].index.metadata_file == "bam_index"
    assert producer.outputs[1].index is None


def test_producer_input_from_the_compared_assembly():
    producer = Producer.model_validate(comparison_producer_entry())
    assert [i.source for i in producer.inputs] == [
        "assembly_fasta",
        "compared_assembly_fasta",
    ]
    assert producer.compares


def test_a_producer_without_a_compared_input_compares_nothing():
    entry = producer_entry()
    entry["inputs"][0]["source"] = "assembly_fasta"
    assert not Producer.model_validate(entry).compares


@pytest.mark.parametrize("datatype", ["fasta.gz", "fastqsanger", "txt"])
def test_compared_assembly_input_must_be_fasta(datatype):
    entry = comparison_producer_entry()
    entry["inputs"][1]["datatype"] = datatype
    with pytest.raises(
        ValidationError, match="a compared_assembly_fasta input is fasta"
    ):
        Producer.model_validate(entry)


@pytest.mark.parametrize("datatype", ["fasta.gz", "fastqsanger", "txt"])
def test_assembly_input_must_be_fasta(datatype):
    # The publisher has Galaxy unpack the hub's gzipped FASTA, so nothing
    # else could be what it stores.
    entry = producer_entry()
    entry["inputs"][0].update(source="assembly_fasta", datatype=datatype)
    with pytest.raises(ValidationError, match="an assembly_fasta input is fasta"):
        Producer.model_validate(entry)


def test_unknown_input_source():
    entry = producer_entry()
    entry["inputs"][0]["source"] = "url"
    with pytest.raises(ValidationError):
        Producer.model_validate(entry)


def set_output(entry, position, **changes):
    entry["outputs"][position].update(changes)
    return entry


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e.update(extra="x"),
        lambda e: e.update(id="Phix_Coverage"),
        lambda e: e.update(version=0),
        lambda e: e.update(version="1"),
        lambda e: e.update(version=True),
        lambda e: e.update(title=""),
        lambda e: e.update(inputs=[]),
        lambda e: e.update(outputs=[]),
        lambda e: e["workflow"].update(file="/etc/passwd"),
        lambda e: e["workflow"].update(file="../outside.gxwf.yml"),
        lambda e: e["workflow"].update(file="workflows/../../x.yml"),
        lambda e: set_output(e, 1, role="Coverage"),
        lambda e: set_output(e, 1, filename="sub/coverage.bw"),
        lambda e: set_output(e, 1, filename=".coverage.bw"),
        lambda e: set_output(e, 1, filename="coverage..bw"),
        lambda e: set_output(e, 1, filename="coverage bw"),
        lambda e: set_output(e, 1, filename="coverage%2Fbw"),
        lambda e: set_output(e, 1, datatype="big wig"),
        lambda e: set_output(
            e, 0, index={"metadata_file": "bam-index", "filename": "a.bam.bai"}
        ),
        lambda e: set_output(
            e, 0, index={"metadata_file": "bam_index", "filename": "../x.bai"}
        ),
    ],
)
def test_producer_invalid_field(change):
    entry = producer_entry()
    change(entry)
    with pytest.raises(ValidationError) as caught:
        Producer.model_validate(entry)
    # A field's own check, not a whole-record one.
    assert all(error["loc"] for error in caught.value.errors())


@pytest.mark.parametrize(
    "change, message",
    [
        (
            lambda e: e["inputs"].append({"label": "genome", "datatype": "fasta"}),
            "duplicate input labels: genome",
        ),
        (lambda e: set_output(e, 1, label="alignments"), "duplicate output labels"),
        (lambda e: set_output(e, 1, role="alignments"), "duplicate roles"),
        (lambda e: set_output(e, 1, filename="alignments.bam"), "duplicate filenames"),
        (
            lambda e: set_output(e, 1, filename="alignments.bam.bai"),
            "duplicate filenames: alignments.bam.bai",
        ),
        # The RO-Crate is published beside every bundle's outputs.
        (lambda e: set_output(e, 1, role="ro-crate"), "role ro-crate is reserved"),
        (
            lambda e: set_output(e, 1, filename="ro-crate.zip"),
            "filename ro-crate.zip is reserved",
        ),
        (
            lambda e: e["outputs"][0]["index"].update(filename="ro-crate.zip"),
            "filename ro-crate.zip is reserved",
        ),
    ],
)
def test_producer_duplicates(change, message):
    entry = producer_entry()
    change(entry)
    with pytest.raises(ValidationError, match=message):
        Producer.model_validate(entry)


# Bundle manifests


@pytest.mark.parametrize(
    "source",
    [
        "https://hgdownload.soe.ucsc.edu/hubs/GCF/x.fa.gz",
        "ftp://ftp.ncbi.nlm.nih.gov/genomes/x.fa.gz",
        "s3://bucket/reads.fq.gz",
        "reads.fastqsanger",
        "my reads (run 2).fq",
    ],
)
def test_manifest_records_an_input_source(source):
    entry = manifest_entry()
    entry["recipe"]["inputs"]["reads"]["source"] = source
    manifest = BundleManifest.model_validate(entry)
    assert manifest.recipe.inputs["reads"].source == source


@pytest.mark.parametrize(
    "source",
    [
        "",
        "/home/someone/data/reads.fastqsanger",
        "data/reads.fastqsanger",
        "C:\\data\\reads.fq",
        "..",
        "https://user:secret@example.org/reads.fq",
        "file:///home/someone/reads.fq",
        "https://example.org/a b.fq",
        "reads\n.fq",
        "https://example.org/reads.fq?token=secret",
        "s3://bucket/reads.fq#part",
    ],
)
def test_manifest_refuses_an_input_source(source):
    entry = manifest_entry()
    entry["recipe"]["inputs"]["reads"]["source"] = source
    with pytest.raises(ValidationError):
        BundleManifest.model_validate(entry)


def test_manifest_needs_an_input_source():
    entry = manifest_entry()
    del entry["recipe"]["inputs"]["reads"]["source"]
    with pytest.raises(ValidationError):
        BundleManifest.model_validate(entry)


def test_manifest_valid_and_round_trips():
    manifest = BundleManifest.model_validate(manifest_entry())
    assert manifest.files[0].index.filename == "alignments.bam.bai"
    again = BundleManifest.model_validate_json(manifest.model_dump_json())
    assert again == manifest


def test_manifest_compared_to_is_optional():
    manifest = BundleManifest.model_validate(manifest_entry())
    assert manifest.subject.compared_to is None


def test_manifest_with_a_compared_assembly():
    # compared_to isn't part of the bundle id: the compared genome's digest,
    # in the recipe hash, already tells comparisons apart.
    entry = manifest_entry()
    entry["subject"]["compared_to"] = "GCA_900093555.2"
    manifest = BundleManifest.model_validate(entry)
    assert manifest.subject.compared_to == "GCA_900093555.2"
    assert manifest.bundle_id == GOLDEN_BUNDLE_ID
    assert BundleManifest.model_validate_json(manifest.model_dump_json()) == manifest


def test_manifest_cant_compare_an_assembly_with_itself():
    entry = manifest_entry()
    entry["subject"]["compared_to"] = ACCESSION
    with pytest.raises(ValidationError, match="compared with itself"):
        BundleManifest.model_validate(entry)


@pytest.mark.parametrize("compared_to", ["GCA_9000935.2", "gca_900093555.2", ""])
def test_manifest_compared_to_must_be_an_accession(compared_to):
    entry = manifest_entry()
    entry["subject"]["compared_to"] = compared_to
    with pytest.raises(ValidationError):
        BundleManifest.model_validate(entry)


def test_manifest_accepts_local_galaxy_urls():
    entry = manifest_entry()
    entry["galaxy"]["base_url"] = "http://localhost:8080"
    run = run_hash("http://localhost:8080", INVOCATION_ID)
    entry["bundle_id"] = f"{GOLDEN_BUNDLE_ID[:-8]}{run[:8]}"
    BundleManifest.model_validate(entry)


@pytest.mark.parametrize(
    "url",
    [
        "https://usegalaxy.org/api/datasets/1/display?to_ext=bam",
        "https://usegalaxy.org?x=1",
        "https://usegalaxy.org/path/with@sign",
        "https://usegalaxy.org/x?q=a@b",
    ],
)
def test_manifest_accepts_urls_with_at_signs_past_the_host(url):
    entry = manifest_entry()
    set_file(entry, 1, url=url)
    BundleManifest.model_validate(entry)


def set_file(entry, position, **changes):
    entry["files"][position].update(changes)
    return entry


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e.update(schema_version=2),
        lambda e: e.update(published_at="2026-11-23T12:00:00"),
        lambda e: e.update(extra=1),
        lambda e: e.update(files=[]),
        lambda e: e["subject"].update(assembly="GCF_819615.1"),
        lambda e: e["subject"].update(assembly="GCX_000819615.1"),
        lambda e: e["subject"].update(assembly="GCF_000819615"),
        lambda e: e["subject"].update(assembly="xGCF_009858895.2"),
        lambda e: e["subject"].update(assembly="GCF_" + "\u0660" * 9 + ".1"),
        lambda e: e["subject"].update(assembly="GCF_009858895.2\n"),
        lambda e: e["recipe"].update(inputs={}),
        lambda e: e["recipe"].update(recipe_hash=GOLDEN_RECIPE_HASH.upper()),
        lambda e: e["recipe"]["inputs"]["reads"].update(sha256="b" * 63),
        lambda e: e["recipe"]["inputs"]["reads"].update(size=-1),
        lambda e: e["galaxy"].update(base_url="ftp://usegalaxy.org"),
        lambda e: e["galaxy"].update(invocation_id="f" * 15),
        lambda e: e["galaxy"].update(history_id="E" * 16),
        lambda e: set_file(e, 1, sha256="C" * 64),
        lambda e: set_file(e, 1, sha256="c" * 65),
        lambda e: set_file(e, 1, size=1.5),
        lambda e: set_file(e, 1, url="not a url"),
        lambda e: set_file(e, 1, url="https://user:secret@usegalaxy.org/api/x"),
        lambda e: set_file(e, 1, url="https://user@usegalaxy.org/api/x"),
        lambda e: set_file(e, 1, url="https://@usegalaxy.org/api/x"),
        lambda e: set_file(e, 1, url="https://usegalaxy.org\\@evil.test/x"),
        lambda e: e["files"][0]["index"].update(url="http://u:p@localhost:8080/x"),
        lambda e: e["galaxy"].update(base_url="https://user:secret@usegalaxy.org"),
        lambda e: set_file(e, 1, filename="a/b.bw"),
        lambda e: set_file(e, 1, filename=".."),
        lambda e: set_file(e, 1, filename="coverage.bw\n"),
        lambda e: set_file(e, 1, filename="cov\u00e9rage.bw"),
        lambda e: e["files"][0]["index"].update(filename="x/../y"),
        lambda e: e["files"][0]["index"].update(sha256="z" * 64),
        lambda e: e["ro_crate"].update(filename="ro crate.zip"),
    ],
)
def test_manifest_invalid_field(change):
    entry = manifest_entry()
    change(entry)
    with pytest.raises(ValidationError) as caught:
        BundleManifest.model_validate(entry)
    assert all(error["loc"] for error in caught.value.errors())


def test_manifest_recipe_hash_must_match_inputs():
    entry = manifest_entry()
    entry["recipe"]["inputs"]["reads"]["size"] = 1001
    with pytest.raises(ValidationError, match="recipe_hash is"):
        BundleManifest.model_validate(entry)


@pytest.mark.parametrize(
    "bad_id",
    [
        GOLDEN_BUNDLE_ID.replace("-v1-", "-v2-"),
        GOLDEN_BUNDLE_ID.replace("GCF_", "GCA_"),
        f"read-coverage-v1-{ACCESSION}-{GOLDEN_RECIPE_HASH[:12]}",
        f"read-coverage-v1-{ACCESSION}-{GOLDEN_RECIPE_HASH[:11]}-{GOLDEN_RUN_HASH[:8]}",
        f"read-coverage-v1-{ACCESSION}-{GOLDEN_RECIPE_HASH[:12]}-{GOLDEN_RUN_HASH[:7]}",
        f"read-coverage-v1-{ACCESSION}-{GOLDEN_RECIPE_HASH[:12]}-{GOLDEN_RUN_HASH}",
        f"read-coverage-v1-{ACCESSION}-{GOLDEN_RECIPE_HASH[:12]}-00000000",
    ],
)
def test_manifest_bundle_id_must_match_parts(bad_id):
    entry = manifest_entry()
    entry["bundle_id"] = bad_id
    with pytest.raises(ValidationError, match="bundle_id is"):
        BundleManifest.model_validate(entry)


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e["galaxy"].update(invocation_id="e" * 16),
        lambda e: e["galaxy"].update(base_url="https://usegalaxy.eu"),
    ],
)
def test_manifest_bundle_id_tracks_the_run(change):
    """The same recipe from another invocation or Galaxy is another bundle."""
    entry = manifest_entry()
    change(entry)
    with pytest.raises(ValidationError, match="bundle_id is"):
        BundleManifest.model_validate(entry)


def test_manifest_bundle_id_tracks_subject():
    """Changing only the subject breaks the id, even with a valid accession."""
    entry = manifest_entry()
    entry["subject"]["assembly"] = "GCA_000819615.1"
    with pytest.raises(ValidationError, match="bundle_id is"):
        BundleManifest.model_validate(entry)


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda e: set_file(e, 1, role="alignments"), "duplicate roles"),
        (lambda e: e["ro_crate"].update(role="coverage"), "duplicate roles"),
        (
            lambda e: set_file(e, 1, filename="alignments.bam"),
            "duplicate filenames: alignments.bam",
        ),
        (
            lambda e: set_file(e, 1, filename="alignments.bam.bai"),
            "duplicate filenames: alignments.bam.bai",
        ),
        (
            lambda e: e["ro_crate"].update(filename="coverage.bw"),
            "duplicate filenames: coverage.bw",
        ),
    ],
)
def test_manifest_duplicates(change, message):
    entry = manifest_entry()
    change(entry)
    with pytest.raises(ValidationError, match=message):
        BundleManifest.model_validate(entry)


def test_assembly_assets_response_requires_assembly_names():
    # The frontend reads assembly_names without a fallback, so the API schema
    # must not let a response go out without it.
    with pytest.raises(ValidationError, match="assembly_names"):
        AssemblyAssetsResponse(accession=ACCESSION, producers=[])
