"""Tests for the producer registry and for reading and writing bundle
manifests."""

import json
import os
import stat

import pytest
import yaml

from app.models.assets import (
    BundleManifest,
    Producer,
    RecipeInput,
    bundle_id,
    recipe_hash,
    run_hash,
)
from app.services import asset_store
from app.services.asset_registry import (
    ASSETS_DIR,
    ProducerRegistry,
    RegistryError,
    UnknownProducer,
    check_bundle,
    load_producer,
    workflow_labels,
)
from app.services.asset_store import (
    load_manifest,
    manifest_path,
    manifests_for_recipe,
    write_manifest,
)
from app.services.catalog_data import assembly_fasta_url
from tests.test_asset_models import (
    comparison_producer_entry,
    manifest_entry,
    producer_entry,
)

WORKFLOW = {
    "class": "GalaxyWorkflow",
    "inputs": {"genome": {"type": "data"}, "reads": {"type": "data"}},
    "outputs": {
        "alignments": {"outputSource": "map/output"},
        "coverage": {"outputSource": "coverage/outfile"},
        "mapping_stats": {"outputSource": "stats/output"},
    },
    "steps": {},
}


@pytest.fixture
def assets(tmp_path):
    """An assets directory holding the workflow; producers are added per test."""
    (tmp_path / "producers").mkdir()
    (tmp_path / "workflows").mkdir()
    write_workflow(tmp_path, WORKFLOW)
    return tmp_path


def write_workflow(assets_dir, document, name="read-coverage.gxwf.yml"):
    path = assets_dir / "workflows" / name
    path.write_text(yaml.safe_dump(document))
    return path


def write_producer(assets_dir, entry, name=None):
    name = name or f"{entry['id']}-v{entry['version']}.yml"
    path = assets_dir / "producers" / name
    path.write_text(yaml.safe_dump(entry))
    return path


# The shipped registry


def test_shipped_registry_loads():
    """The registered producers and their workflows agree, so a workflow
    rewritten with different labels fails here."""
    registry = ProducerRegistry.load()
    producer = registry.get("read-coverage", 1)
    assert [o.filename for o in producer.outputs] == [
        "alignments.bam",
        "coverage.bw",
        "mapping-stats.tsv",
    ]
    assert producer.outputs[0].index.filename == "alignments.bam.bai"


MINIMAP2 = "toolshed.g2.bx.psu.edu/repos/iuc/minimap2/minimap2/2.31+galaxy1"


def test_shipped_genome_alignment_producer():
    """The assembly's genome is minimap2's target and the compared one its
    query, aligned with the asm5 preset as PAF."""
    producer = ProducerRegistry.load().get("genome-alignment", 1)
    assert producer.compares
    assert [(i.label, i.datatype, i.source) for i in producer.inputs] == [
        ("target", "fasta", "assembly_fasta"),
        ("query", "fasta", "compared_assembly_fasta"),
    ]
    [output] = producer.outputs
    assert (output.label, output.role, output.filename, output.datatype) == (
        "alignment",
        "alignment",
        "alignment.paf",
        "paf",
    )
    assert output.index is None

    path = ASSETS_DIR / producer.workflow.file
    document = yaml.safe_load(path.read_text())
    [step] = document["steps"].values()
    assert (step["tool_id"], step["tool_version"]) == (MINIMAP2, "2.31+galaxy1")
    assert step["in"] == {
        "reference_source|ref_file": "target",
        "fastq_input|fastq_input1": "query",
    }
    state = step["tool_state"]
    assert state["fastq_input"]["analysis_type_selector"] == "asm5"
    assert state["io_options"]["output_format"] == "paf"
    assert document["outputs"]["alignment"]["outputSource"] == (
        "minimap2/alignment_output"
    )


# Workflow labels


def test_workflow_labels_mapping_form(assets):
    inputs, outputs = workflow_labels(assets / "workflows" / "read-coverage.gxwf.yml")
    assert inputs == {"genome", "reads"}
    assert outputs == {"alignments", "coverage", "mapping_stats"}


def test_workflow_labels_list_form(assets):
    path = write_workflow(
        assets,
        {
            "class": "GalaxyWorkflow",
            "inputs": [{"id": "genome", "type": "data"}, "reads"],
            "outputs": [
                {"label": "alignments", "outputSource": "map/output"},
                {"id": "coverage", "outputSource": "coverage/outfile"},
            ],
        },
        name="list.gxwf.yml",
    )
    assert workflow_labels(path) == ({"genome", "reads"}, {"alignments", "coverage"})


def test_workflow_labels_entry_label_overrides_key(assets):
    path = write_workflow(
        assets,
        {
            "class": "GalaxyWorkflow",
            "outputs": {"out1": {"label": "coverage", "outputSource": "c/out"}},
        },
        name="keyed.gxwf.yml",
    )
    assert workflow_labels(path) == (set(), {"coverage"})


@pytest.mark.parametrize(
    "document, message",
    [
        ({"class": "NotAWorkflow"}, "not a gxformat2 workflow"),
        (["class", "GalaxyWorkflow"], "not a gxformat2 workflow"),
        ({"class": "GalaxyWorkflow", "outputs": "coverage"}, "neither a mapping"),
        ({"class": "GalaxyWorkflow", "outputs": [{"outputSource": "x"}]}, "no label"),
    ],
)
def test_workflow_labels_rejects(assets, document, message):
    path = write_workflow(assets, document, name="bad.gxwf.yml")
    with pytest.raises(RegistryError, match=message):
        workflow_labels(path)


def test_workflow_labels_rejects_bad_yaml(assets):
    path = assets / "workflows" / "bad.gxwf.yml"
    path.write_text("class: [GalaxyWorkflow\n")
    with pytest.raises(RegistryError, match="not valid YAML"):
        workflow_labels(path)


def test_workflow_labels_rejects_bad_utf8(assets):
    path = assets / "workflows" / "bad.gxwf.yml"
    path.write_bytes(b"class: GalaxyWorkflow\nlabel: caf\xe9\n")
    with pytest.raises(RegistryError, match="not UTF-8"):
        workflow_labels(path)


def test_producer_with_bad_utf8_is_a_registry_error(assets):
    (assets / "producers" / "read-coverage-v1.yml").write_bytes(
        b"id: read-coverage\ntitle: caf\xe9\n"
    )
    with pytest.raises(RegistryError, match="not UTF-8"):
        ProducerRegistry.load(assets)


def test_manifest_with_bad_utf8_is_a_registry_error(tmp_path, manifest):
    path = tmp_path / f"{manifest.bundle_id}.json"
    path.write_bytes(b'{"schema_version": 1, "bundle_id": "caf\xe9"}')
    with pytest.raises(RegistryError):
        load_manifest(path)


# Loading producers


def test_load_producer(assets):
    producer = load_producer(write_producer(assets, producer_entry()), assets)
    assert (producer.id, producer.version) == ("read-coverage", 1)


def test_load_producer_allows_extra_workflow_outputs(assets):
    write_workflow(
        assets,
        {**WORKFLOW, "outputs": {**WORKFLOW["outputs"], "unpublished": {}}},
    )
    load_producer(write_producer(assets, producer_entry()), assets)


def test_load_producer_rejects_invalid_entry(assets):
    entry = producer_entry()
    entry["outputs"][0]["filename"] = "../alignments.bam"
    with pytest.raises(RegistryError, match="read-coverage-v1.yml"):
        load_producer(write_producer(assets, entry), assets)


def test_load_producer_rejects_misnamed_file(assets):
    path = write_producer(assets, producer_entry(), name="read-coverage.yml")
    with pytest.raises(RegistryError, match="must be named read-coverage-v1"):
        load_producer(path, assets)


def test_load_producer_rejects_missing_workflow(assets):
    entry = producer_entry()
    entry["workflow"]["file"] = "workflows/missing.gxwf.yml"
    with pytest.raises(RegistryError, match="doesn't exist"):
        load_producer(write_producer(assets, entry), assets)


def test_load_producer_rejects_workflow_outside_assets(assets, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "w.gxwf.yml"
    outside.write_text(yaml.safe_dump(WORKFLOW))
    (assets / "workflows" / "link").symlink_to(outside.parent)
    entry = producer_entry()
    entry["workflow"]["file"] = "workflows/link/w.gxwf.yml"
    with pytest.raises(RegistryError, match="outside"):
        load_producer(write_producer(assets, entry), assets)


def test_load_producer_rejects_missing_workflow_output(assets):
    outputs = dict(WORKFLOW["outputs"])
    del outputs["mapping_stats"]
    write_workflow(assets, {**WORKFLOW, "outputs": outputs})
    with pytest.raises(RegistryError, match="no output labelled mapping_stats"):
        load_producer(write_producer(assets, producer_entry()), assets)


def test_load_producer_rejects_missing_workflow_input(assets):
    write_workflow(assets, {**WORKFLOW, "inputs": {"genome": {"type": "data"}}})
    with pytest.raises(RegistryError, match="no input labelled reads"):
        load_producer(write_producer(assets, producer_entry()), assets)


def test_load_producer_allows_a_pinned_built_in_tool(assets):
    """Galaxy checks every pinned version, tool shed or not, when run asks
    for exact versions."""
    steps = {"concat": {"tool_id": "cat1", "tool_version": "1.0.0"}}
    write_workflow(assets, {**WORKFLOW, "steps": steps})
    load_producer(write_producer(assets, producer_entry()), assets)


def test_load_producer_allows_a_subworkflow_step(assets):
    """Galaxy checks the tool versions a subworkflow pins too, and the
    publisher waits on its jobs; only the top level's labels count."""
    inner = {
        "class": "GalaxyWorkflow",
        "inputs": {"sequences": {"type": "data"}},
        "outputs": {"inner_out": {"outputSource": "concat/out_file1"}},
        "steps": {
            "concat": {
                "tool_id": "cat1",
                "tool_version": "1.0.0",
                "in": {"input1": "sequences"},
            }
        },
    }
    steps = {"inner": {"run": inner, "in": {"sequences": "genome"}}}
    write_workflow(assets, {**WORKFLOW, "steps": steps})
    load_producer(write_producer(assets, producer_entry()), assets)


@pytest.mark.parametrize("nested", [False, True])
def test_load_producer_refuses_a_subworkflow_in_another_file(assets, nested):
    """Only the workflow file's own bytes are imported into Galaxy and
    hashed into its tag, so a subworkflow must be written inline."""
    run = "inner.gxwf.yml"
    if nested:
        run = {"class": "GalaxyWorkflow", "steps": [{"run": run}]}
    write_workflow(assets, {**WORKFLOW, "steps": {"inner": {"run": run}}})
    with pytest.raises(RegistryError, match="inline"):
        load_producer(write_producer(assets, producer_entry()), assets)


# The registry


def test_registry_lookup(assets):
    write_producer(assets, producer_entry())
    write_producer(assets, {**producer_entry(), "version": 2})
    registry = ProducerRegistry.load(assets)
    assert registry.get("read-coverage", 2).version == 2
    assert [p.version for p in registry.producers()] == [1, 2]
    with pytest.raises(UnknownProducer):
        registry.get("read-coverage", 3)
    with pytest.raises(UnknownProducer):
        registry.get("other", 1)


def test_registry_rejects_duplicates():
    producer = Producer.model_validate(producer_entry())
    with pytest.raises(RegistryError, match="registered twice"):
        ProducerRegistry([producer, producer])


def test_registry_load_fails_on_any_bad_producer(assets):
    write_producer(assets, producer_entry())
    write_producer(assets, {**producer_entry(), "version": 2}, name="wrong.yml")
    with pytest.raises(RegistryError):
        ProducerRegistry.load(assets)


# Checking a manifest against its producer


@pytest.fixture
def producer():
    return Producer.model_validate(producer_entry())


def test_check_bundle(producer):
    check_bundle(BundleManifest.model_validate(manifest_entry()), producer)


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda e: e["files"].pop(2), "its roles are"),
        (
            lambda e: e["files"][1].update(filename="cov.bw"),
            "coverage is cov.bw",
        ),
        (lambda e: e["files"][1].update(datatype="wig"), r"coverage is coverage.bw"),
        (lambda e: e["files"][0].pop("index"), "alignments's index is None"),
        (
            lambda e: e["files"][1].update(
                index={
                    "filename": "coverage.bw.idx",
                    "url": "https://usegalaxy.org/x",
                    "size": 1,
                    "sha256": "0" * 64,
                }
            ),
            "coverage's index is coverage.bw.idx",
        ),
        (lambda e: e["ro_crate"].update(role="provenance"), "its RO-Crate is"),
        (
            lambda e: e["ro_crate"].update(filename="provenance.tar"),
            "its RO-Crate is",
        ),
        (lambda e: e["ro_crate"].update(datatype="bam"), "its RO-Crate is"),
        (
            lambda e: e["ro_crate"].update(
                index={
                    "filename": "ro-crate.zip.idx",
                    "url": "https://usegalaxy.org/x",
                    "size": 1,
                    "sha256": "0" * 64,
                }
            ),
            "its RO-Crate has an index",
        ),
    ],
)
def test_check_bundle_rejects_mismatch(producer, change, message):
    entry = manifest_entry()
    change(entry)
    with pytest.raises(RegistryError, match=message):
        check_bundle(BundleManifest.model_validate(entry), producer)


def test_check_bundle_rejects_other_producer(producer):
    other = producer.model_copy(update={"version": 2})
    with pytest.raises(RegistryError, match="different producer"):
        check_bundle(BundleManifest.model_validate(manifest_entry()), other)


def test_check_bundle_rejects_other_inputs(producer):
    entry = manifest_entry()
    entry["recipe"]["inputs"]["extra"] = {"sha256": "0" * 64, "size": 1, "source": "x"}
    entry["recipe"]["recipe_hash"] = recipe_hash(
        "read-coverage",
        1,
        {k: RecipeInput(**v) for k, v in entry["recipe"]["inputs"].items()},
    )
    entry["bundle_id"] = bundle_id(
        "read-coverage",
        1,
        entry["subject"]["assembly"],
        entry["recipe"]["recipe_hash"],
        run_hash(entry["galaxy"]["base_url"], entry["galaxy"]["invocation_id"]),
    )
    with pytest.raises(RegistryError, match="its inputs are"):
        check_bundle(BundleManifest.model_validate(entry), producer)


def comparison_manifest_entry(compared_to="GCA_900093555.2"):
    """A manifest of comparison_producer_entry(), its genomes fetched from
    the URLs their accessions name."""
    entry = manifest_entry()
    accession = entry["subject"]["assembly"]
    entry["producer"]["id"] = "synteny"
    entry["subject"]["compared_to"] = compared_to
    entry["recipe"]["inputs"] = {
        "genome": {
            "sha256": "a" * 64,
            "size": 10,
            "source": assembly_fasta_url(accession),
        },
        "query": {
            "sha256": "b" * 64,
            "size": 20,
            "source": assembly_fasta_url(compared_to),
        },
    }
    return rehash(entry)


def rehash(entry):
    """entry with its recipe hash and bundle id worked out again."""
    producer = entry["producer"]
    entry["recipe"]["recipe_hash"] = recipe_hash(
        producer["id"],
        producer["version"],
        {k: RecipeInput(**v) for k, v in entry["recipe"]["inputs"].items()},
    )
    entry["bundle_id"] = bundle_id(
        producer["id"],
        producer["version"],
        entry["subject"]["assembly"],
        entry["recipe"]["recipe_hash"],
        run_hash(entry["galaxy"]["base_url"], entry["galaxy"]["invocation_id"]),
    )
    return entry


@pytest.fixture
def comparison_producer():
    return Producer.model_validate(comparison_producer_entry())


def test_check_comparison_bundle(comparison_producer):
    manifest = BundleManifest.model_validate(comparison_manifest_entry())
    check_bundle(manifest, comparison_producer)


def test_check_bundle_wants_a_compared_assembly_for_a_comparison(
    comparison_producer,
):
    entry = comparison_manifest_entry()
    del entry["subject"]["compared_to"]
    with pytest.raises(RegistryError, match="compares the assembly with another"):
        check_bundle(BundleManifest.model_validate(entry), comparison_producer)


def test_check_bundle_refuses_a_compared_assembly_without_a_comparison(producer):
    entry = manifest_entry()
    entry["subject"]["compared_to"] = "GCA_900093555.2"
    with pytest.raises(RegistryError, match="doesn't compare assemblies"):
        check_bundle(BundleManifest.model_validate(entry), producer)


@pytest.mark.parametrize(
    "change, label",
    [
        # The subject edited to name another compared assembly.
        (lambda e: e["subject"].update(compared_to="GCA_914969965.1"), "query"),
        # The two genomes swapped.
        (
            lambda e: e["recipe"]["inputs"].update(
                genome=e["recipe"]["inputs"]["query"],
                query=e["recipe"]["inputs"]["genome"],
            ),
            "genome",
        ),
    ],
)
def test_check_bundle_wants_each_genome_from_its_accession(
    comparison_producer, change, label
):
    entry = comparison_manifest_entry()
    change(entry)
    with pytest.raises(RegistryError, match=f"input {label} is from"):
        check_bundle(BundleManifest.model_validate(rehash(entry)), comparison_producer)


# Reading and writing manifests


@pytest.fixture
def manifest():
    return BundleManifest.model_validate(manifest_entry())


def test_write_then_load(tmp_path, manifest):
    path = manifest_path(tmp_path / "bundles", manifest)
    assert path == (
        tmp_path / "bundles" / "GCF_009858895.2" / f"{manifest.bundle_id}.json"
    )
    assert write_manifest(manifest, path) == path
    assert load_manifest(path) == manifest
    assert json.loads(path.read_text())["bundle_id"] == manifest.bundle_id
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]


def test_write_leaves_out_compared_to_without_a_comparison(tmp_path, manifest):
    path = write_manifest(manifest, manifest_path(tmp_path, manifest))
    assert "compared_to" not in json.loads(path.read_text())["subject"]


def test_write_then_load_a_comparison(tmp_path):
    manifest = BundleManifest.model_validate(comparison_manifest_entry())
    path = manifest_path(tmp_path, manifest)
    # Filed under its assembly, not the one it's compared with.
    assert path.parent.name == manifest.subject.assembly
    write_manifest(manifest, path)
    assert json.loads(path.read_text())["subject"] == {
        "assembly": manifest.subject.assembly,
        "compared_to": "GCA_900093555.2",
    }
    assert load_manifest(path) == manifest


def test_write_never_replaces_an_existing_manifest(tmp_path, manifest):
    path = manifest_path(tmp_path, manifest)
    path.parent.mkdir(parents=True)
    path.write_text("old")
    with pytest.raises(FileExistsError):
        write_manifest(manifest, path)
    assert path.read_text() == "old"
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]


def test_write_refuses_a_manifest_that_appears_mid_write(
    tmp_path, manifest, monkeypatch
):
    """Another publisher's manifest landing after any earlier check, but
    before the link, still wins: the link is the check."""
    path = manifest_path(tmp_path, manifest)
    real_fsync = os.fsync

    def fsync_then_race(fd):
        real_fsync(fd)
        path.write_text("the other publisher's")

    monkeypatch.setattr(asset_store.os, "fsync", fsync_then_race)
    with pytest.raises(FileExistsError):
        write_manifest(manifest, path)
    assert path.read_text() == "the other publisher's"
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]


def test_failed_write_leaves_no_partial(tmp_path, manifest, monkeypatch):
    path = manifest_path(tmp_path, manifest)

    def fail(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(asset_store.os, "link", fail)
    with pytest.raises(OSError, match="disk full"):
        write_manifest(manifest, path)
    assert os.listdir(path.parent) == []


def test_failed_write_leaves_no_file(tmp_path, manifest, monkeypatch):
    path = manifest_path(tmp_path, manifest)

    def fail(fd):
        raise OSError("io error")

    monkeypatch.setattr(asset_store.os, "fsync", fail)
    with pytest.raises(OSError, match="io error"):
        write_manifest(manifest, path)
    assert os.listdir(path.parent) == []


def test_write_rejects_misnamed_path(tmp_path, manifest):
    with pytest.raises(RegistryError, match="should be named"):
        write_manifest(manifest, tmp_path / "other.json")
    assert list(tmp_path.iterdir()) == []


def test_load_rejects_misnamed_file(tmp_path, manifest):
    path = tmp_path / "other.json"
    path.write_text(manifest.model_dump_json())
    with pytest.raises(RegistryError, match="should be named"):
        load_manifest(path)


def test_load_rejects_invalid_manifest(tmp_path):
    entry = manifest_entry()
    entry["recipe"]["recipe_hash"] = "0" * 64
    path = tmp_path / f"{entry['bundle_id']}.json"
    path.write_text(json.dumps(entry))
    with pytest.raises(RegistryError, match="recipe_hash is"):
        load_manifest(path)


def test_load_rejects_credentials_without_repeating_them(tmp_path):
    entry = manifest_entry()
    entry["recipe"]["inputs"]["genome"]["source"] = (
        "https://example.org/genome.fa?token=SECRET"
    )
    path = tmp_path / f"{entry['bundle_id']}.json"
    path.write_text(json.dumps(entry))
    with pytest.raises(RegistryError, match="recipe.inputs.genome.source") as err:
        load_manifest(path)
    assert "SECRET" not in str(err.value)


# Finding a recipe's manifests


def _recipe_args(manifest):
    return (
        manifest.producer.id,
        manifest.producer.version,
        manifest.subject.assembly,
        manifest.recipe.recipe_hash,
    )


def test_manifests_for_recipe(tmp_path, manifest):
    bundles_dir = tmp_path / "bundles"
    assert manifests_for_recipe(bundles_dir, *_recipe_args(manifest)) == []
    path = write_manifest(manifest, manifest_path(bundles_dir, manifest))
    assert manifests_for_recipe(bundles_dir, *_recipe_args(manifest)) == [path]

    producer_id, version, accession, recipe = _recipe_args(manifest)
    assert manifests_for_recipe(bundles_dir, producer_id, 2, accession, recipe) == []
    other = recipe[:12] + "0" * 52
    # Same filename prefix, but the manifest's own hash is another recipe's.
    assert (
        manifests_for_recipe(bundles_dir, producer_id, version, accession, other) == []
    )


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read anything")
def test_manifests_for_recipe_refuses_a_directory_it_cant_read(tmp_path, manifest):
    # A duplicate may be in there, so it isn't taken for an empty directory.
    bundles_dir = tmp_path / "bundles"
    path = write_manifest(manifest, manifest_path(bundles_dir, manifest))
    path.parent.chmod(0o300)
    try:
        with pytest.raises(PermissionError):
            manifests_for_recipe(bundles_dir, *_recipe_args(manifest))
    finally:
        path.parent.chmod(0o755)


def test_manifests_for_recipe_counts_one_that_wont_load(tmp_path, manifest):
    bundles_dir = tmp_path / "bundles"
    path = manifest_path(bundles_dir, manifest)
    broken = path.with_name(f"{manifest.bundle_id[:-8]}00000000.json")
    broken.parent.mkdir(parents=True)
    broken.write_text("{not json")
    assert manifests_for_recipe(bundles_dir, *_recipe_args(manifest)) == [broken]
