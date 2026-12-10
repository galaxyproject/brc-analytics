"""Tests for manifest properties, RO-Crate PropertyValue injection,
compared_gene_model_gtf input binding, and the annotation-liftover v1
producer."""

import gzip
import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.v1 import assets
from app.core.dependencies import get_asset_catalog
from app.models.assets import (
    BundleFile,
    BundleIndexFile,
    BundleManifest,
    DatasetProducerInput,
    GalaxyRun,
    ManifestProducer,
    Producer,
    ProducerOutput,
    ProducerProperty,
    ProducerWorkflow,
    Recipe,
    RecipeInput,
    Subject,
    bundle_id,
    recipe_hash,
    run_hash,
)
from app.services import asset_publisher
from app.services.asset_catalog import AssetCatalog
from app.services.asset_crate import (
    CrateError,
    inject_crate_properties,
    property_value_entities,
    strip_crate,
    upstream_bundle_entities,
)
from app.services.asset_galaxy import GalaxyClient
from app.services.asset_properties import (
    PropertyExtractionError,
    PropertyExtractor,
    extract_liftoff_stats,
    liftoff_stats,
)
from app.services.asset_publisher import (
    AssetPublisher,
    InputError,
    OutputMismatch,
    check_run_request,
    workflow_tag,
)
from app.services.asset_registry import (
    ASSETS_DIR,
    ProducerRegistry,
    RegistryError,
    bound_inputs,
    check_bundle,
    is_valid_donor_gene_model_url,
    load_producer,
)
from app.services.asset_store import load_manifest, write_manifest
from app.services.catalog_data import assembly_fasta_url

TARGET = "GCA_001599455.1"
DONOR = "GCF_000002655.1"
DONOR_GTF = (
    "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/655/"
    "GCF_000002655.1/genes/GCF_000002655.1_ASM265v1.ncbiRefSeq.gtf.gz"
)
AUGUSTUS_GTF = (
    "https://hgdownload.soe.ucsc.edu/hubs/GCA/001/599/455/"
    "GCA_001599455.1/genes/GCA_001599455.1_ASM159945v1.augustus.gtf.gz"
)
SAMPLE_GFF3 = (
    "##gff-version 3\n"
    "chr1\tLiftoff\tgene\t100\t900\t.\t+\t.\t"
    "ID=g1;coverage=1.0;sequence_ID=0.99;extra_copy_number=0\n"
    "chr1\tLiftoff\tmRNA\t100\t900\t.\t+\t.\tID=t1;Parent=g1\n"
    "chr1\tLiftoff\tgene\t1200\t2000\t.\t-\t.\t"
    "ID=g2;coverage=0.80;sequence_ID=0.95;partial_mapping=True;extra_copy_number=0\n"
    "chr1\tLiftoff\tgene\t2500\t3100\t.\t+\t.\t"
    "ID=g1_1;coverage=0.90;sequence_ID=0.90;extra_copy_number=1\n"
)
SAMPLE_UNMAPPED = "AFUA_1G00100\n# comment\n\n"
SHA = "a" * 64


def _make_ro_crate_zip(path: Path, graph: list[dict[str, Any]] | None = None) -> None:
    if graph is None:
        graph = [
            {
                "@id": "ro-crate-metadata.json",
                "@type": "CreativeWork",
                "about": {"@id": "./"},
            },
            {
                "@id": "./",
                "@type": "Dataset",
                "mainEntity": {"@id": "workflows/main.gxwf.yml"},
            },
            {
                "@id": "#invocation-1",
                "@type": "CreateAction",
                "instrument": {"@id": "workflows/main.gxwf.yml"},
                "result": [{"@id": "datasets/out1"}],
            },
        ]
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("jobs_attrs.txt", json.dumps([{"id": 1, "command_line": "secret"}]))
        zf.writestr("datasets_attrs.txt", json.dumps([{"id": 1, "info": "stdout"}]))
        zf.writestr(
            "ro-crate-metadata.json",
            json.dumps(
                {"@context": "https://w3id.org/ro/crate/1.1/context", "@graph": graph}
            ),
        )


def _liftover_manifest(properties: Dict[str, Any] | None = None) -> BundleManifest:
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    inputs = {
        "target_genome": RecipeInput(
            sha256="1" * 64, size=100, source=assembly_fasta_url(TARGET)
        ),
        "donor_genome": RecipeInput(
            sha256="2" * 64, size=200, source=assembly_fasta_url(DONOR)
        ),
        "donor_annotation": RecipeInput(sha256="3" * 64, size=50, source=DONOR_GTF),
    }
    rec_hash = recipe_hash(producer.id, producer.version, inputs)
    inv_id = "0123456789abcdef"
    base_url = "https://usegalaxy.org"
    bid = bundle_id(
        producer.id,
        producer.version,
        TARGET,
        rec_hash,
        run_hash(base_url, inv_id),
    )
    return BundleManifest(
        schema_version=1,
        bundle_id=bid,
        published_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        producer=ManifestProducer(id=producer.id, version=producer.version),
        subject=Subject(assembly=TARGET, compared_to=DONOR),
        recipe=Recipe(inputs=inputs, recipe_hash=rec_hash),
        galaxy=GalaxyRun(
            base_url=base_url,
            invocation_id=inv_id,
            history_id="fedcba9876543210",
            workflow_id="1111222233334444",
        ),
        files=[
            BundleFile(
                role="projected-annotations",
                filename="projected-annotations.gff3.gz",
                datatype="gff_tabix.gz",
                dataset_id="aaaa1111bbbb2222",
                url=f"{base_url}/api/datasets/aaaa1111bbbb2222/display?to_ext=gff_tabix.gz",
                size=123,
                sha256=SHA,
                index=BundleIndexFile(
                    filename="projected-annotations.gff3.gz.tbi",
                    url=f"{base_url}/api/datasets/aaaa1111bbbb2222/metadata_file?metadata_file=tabix_index",
                    size=45,
                    sha256=SHA,
                ),
            ),
            BundleFile(
                role="unmapped",
                filename="unmapped-genes.txt",
                datatype="txt",
                dataset_id="cccc3333dddd4444",
                url=f"{base_url}/api/datasets/cccc3333dddd4444/display?to_ext=txt",
                size=12,
                sha256=SHA,
            ),
        ],
        ro_crate=BundleFile(
            role="ro-crate",
            filename="ro-crate.zip",
            datatype="zip",
            dataset_id="eeee5555ffff6666",
            url=f"{base_url}/api/datasets/eeee5555ffff6666/display?to_ext=zip",
            size=99,
            sha256=SHA,
        ),
        properties=properties,
    )


def _valid_liftover_properties() -> Dict[str, Any]:
    return {
        "outcome": "ok",
        "flags": [],
        "donor_genes_total": 100,
        "genes_transferred": 95,
        "genes_unmapped": 5,
        "genes_partial": 2,
        "pct_genes_transferred": 95.0,
        "median_coverage": 0.99,
        "median_sequence_identity": 0.98,
    }


# ---------------------------------------------------------------------------
# Producer & manifest property model validation
# ---------------------------------------------------------------------------


def test_shipped_annotation_liftover_producer_loads():
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    assert producer.compares is True
    assert producer.property_extractor == "liftoff-stats"
    assert [p.name for p in producer.properties] == [
        "outcome",
        "flags",
        "donor_genes_total",
        "genes_transferred",
        "genes_unmapped",
        "genes_partial",
        "pct_genes_transferred",
        "median_coverage",
        "median_sequence_identity",
    ]


def test_producer_property_enum_only_allowed_for_strings():
    with pytest.raises(ValidationError, match="only valid for string"):
        ProducerProperty(
            name="count", type="integer", description="Count", enum=["1", "2"]
        )


def test_producer_rejects_properties_without_extractor():
    with pytest.raises(ValidationError, match="require a property_extractor"):
        Producer(
            id="demo",
            version=1,
            title="Demo",
            workflow=ProducerWorkflow(file="workflows/genome-alignment.gxwf.yml"),
            inputs=[
                DatasetProducerInput(
                    label="target", datatype="fasta", source="assembly_fasta"
                )
            ],
            outputs=[
                ProducerOutput(
                    label="out", role="out", filename="out.txt", datatype="txt"
                )
            ],
            properties=[
                ProducerProperty(name="outcome", type="string", description="Outcome")
            ],
        )


def test_manifest_rejects_non_finite_html_and_oversized_properties():
    with pytest.raises(ValidationError, match="finite number"):
        _liftover_manifest(properties={"score": float("nan")})

    for bad in ("<b>ok</b>", "a < b", "a > b", "a & b"):
        with pytest.raises(ValidationError, match="HTML characters"):
            _liftover_manifest(properties={"outcome": bad})

    oversized = {f"k_{i}": "x" * 200 for i in range(25)}
    with pytest.raises(ValidationError, match="exceeds 4096 bytes"):
        _liftover_manifest(properties=oversized)


@pytest.mark.parametrize(
    "properties, match",
    [
        ({"note": "x" * 257}, "exceeds 256 characters"),
        ({"note": "line\nbreak"}, "contains control characters"),
        ({"note": "del\x7f"}, "contains control characters"),
        ({"tags": ["ok", "bell\x07"]}, "contains control characters"),
        ({f"k{i}": 0 for i in range(33)}, "more than 32 entries"),
    ],
    ids=["long-string", "newline", "delete", "list-item", "too-many-keys"],
)
def test_manifest_rejects_unbounded_properties(properties, match):
    with pytest.raises(ValidationError, match=match):
        _liftover_manifest(properties=properties)


def test_manifest_accepts_properties_at_their_bounds():
    _liftover_manifest(properties={"note": "x" * 256})
    _liftover_manifest(properties={f"k{i}": 0 for i in range(32)})


@pytest.mark.parametrize(
    "name, value, match",
    [
        ("median_coverage", "0.9", "must be a number, not string"),
        ("median_coverage", True, "must be a number, not boolean"),
        ("flags", ["low_transfer_rate", "bogus"], r"values \['bogus'\] aren't in"),
    ],
    ids=["number-as-string", "number-as-boolean", "string-list-enum"],
)
def test_check_bundle_enforces_property_types_and_enums(name, value, match):
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    props = {**_valid_liftover_properties(), name: value}
    with pytest.raises(RegistryError, match=match):
        check_bundle(_liftover_manifest(properties=props), producer)


def test_manifest_omits_properties_on_disk_when_none(tmp_path):
    manifest = _liftover_manifest(properties=None)
    path = tmp_path / f"{manifest.bundle_id}.json"
    write_manifest(manifest, path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert "properties" not in raw
    assert load_manifest(path).properties is None


def test_check_bundle_validates_properties_and_donor_gtf():
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    manifest = _liftover_manifest(properties=_valid_liftover_properties())
    check_bundle(manifest, producer)

    # Missing properties fails.
    with pytest.raises(RegistryError, match="missing properties"):
        check_bundle(_liftover_manifest(properties=None), producer)

    # Boolean is not an integer.
    bad_bool = {**_valid_liftover_properties(), "genes_transferred": True}
    with pytest.raises(RegistryError, match="must be integer, not boolean"):
        check_bundle(_liftover_manifest(properties=bad_bool), producer)

    # Invalid enum value fails.
    bad_enum = {**_valid_liftover_properties(), "outcome": "bogus"}
    with pytest.raises(RegistryError, match="isn't in"):
        check_bundle(_liftover_manifest(properties=bad_enum), producer)

    # Extra or missing property key fails.
    extra_key = {**_valid_liftover_properties(), "unexpected": 1}
    with pytest.raises(RegistryError, match="its properties are"):
        check_bundle(_liftover_manifest(properties=extra_key), producer)

    # Non-curated donor GTF fails check_bundle even if recipe hash matches.
    bad_donor_gtf = (
        "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/655/"
        "GCF_000002655.1/genes/GCF_000002655.1_ASM265v1.xenoRefGene.gtf.gz"
    )
    bad_manifest = _liftover_manifest(properties=_valid_liftover_properties())
    bad_inputs = {
        **bad_manifest.recipe.inputs,
        "donor_annotation": RecipeInput(sha256="3" * 64, size=50, source=bad_donor_gtf),
    }
    bad_rec = recipe_hash(producer.id, producer.version, bad_inputs)
    bad_bid = bundle_id(
        producer.id,
        producer.version,
        TARGET,
        bad_rec,
        run_hash(bad_manifest.galaxy.base_url, bad_manifest.galaxy.invocation_id),
    )
    bad_manifest = bad_manifest.model_copy(
        update={
            "bundle_id": bad_bid,
            "recipe": Recipe(inputs=bad_inputs, recipe_hash=bad_rec),
        }
    )
    with pytest.raises(RegistryError, match="curated NCBI"):
        check_bundle(bad_manifest, producer)

    # Unexpected properties on a producer declaring none fail check_bundle.
    rc = ProducerRegistry.load().get("read-coverage", 1)
    rc_inputs = {
        "genome": RecipeInput(
            sha256="1" * 64, size=100, source=assembly_fasta_url(TARGET)
        ),
        "reads": RecipeInput(sha256="2" * 64, size=50, source="reads.fq"),
    }
    rc_rec = recipe_hash(rc.id, rc.version, rc_inputs)
    rc_bid = bundle_id(
        rc.id,
        rc.version,
        TARGET,
        rc_rec,
        run_hash("https://usegalaxy.org", "0123456789abcdef"),
    )
    rc_manifest = BundleManifest(
        schema_version=1,
        bundle_id=rc_bid,
        published_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        producer=ManifestProducer(id=rc.id, version=rc.version),
        subject=Subject(assembly=TARGET),
        recipe=Recipe(inputs=rc_inputs, recipe_hash=rc_rec),
        galaxy=GalaxyRun(
            base_url="https://usegalaxy.org",
            invocation_id="0123456789abcdef",
            history_id="fedcba9876543210",
            workflow_id="1111222233334444",
        ),
        files=[
            BundleFile(
                role="alignments",
                filename="alignments.bam",
                datatype="bam",
                dataset_id="aaaa1111bbbb2222",
                url="https://usegalaxy.org/api/datasets/aaaa1111bbbb2222/display?to_ext=bam",
                size=10,
                sha256=SHA,
                index=BundleIndexFile(
                    filename="alignments.bam.bai",
                    url="https://usegalaxy.org/api/datasets/aaaa1111bbbb2222/metadata_file?metadata_file=bam_index",
                    size=5,
                    sha256=SHA,
                ),
            ),
            BundleFile(
                role="coverage",
                filename="coverage.bw",
                datatype="bigwig",
                dataset_id="bbbb2222cccc3333",
                url="https://usegalaxy.org/api/datasets/bbbb2222cccc3333/display?to_ext=bigwig",
                size=10,
                sha256=SHA,
            ),
            BundleFile(
                role="mapping-stats",
                filename="mapping-stats.tsv",
                datatype="tabular",
                dataset_id="cccc3333dddd4444",
                url="https://usegalaxy.org/api/datasets/cccc3333dddd4444/display?to_ext=tabular",
                size=10,
                sha256=SHA,
            ),
        ],
        ro_crate=BundleFile(
            role="ro-crate",
            filename="ro-crate.zip",
            datatype="zip",
            dataset_id="eeee5555ffff6666",
            url="https://usegalaxy.org/api/datasets/eeee5555ffff6666/display?to_ext=zip",
            size=99,
            sha256=SHA,
        ),
        properties={"unexpected": 1},
    )
    with pytest.raises(RegistryError, match="declares none"):
        check_bundle(rc_manifest, rc)


def test_load_producer_validates_extractor_roles_and_workflow_out_keys(tmp_path):
    wf_dir = tmp_path / "workflows"
    prod_dir = tmp_path / "producers"
    wf_dir.mkdir()
    prod_dir.mkdir()

    def write_pair(wf_yaml: str, prod_yaml: str) -> Path:
        (wf_dir / "demo.gxwf.yml").write_text(wf_yaml, encoding="utf-8")
        p = prod_dir / "demo-v1.yml"
        p.write_text(prod_yaml, encoding="utf-8")
        return p

    base_wf = (
        "class: GalaxyWorkflow\n"
        "inputs:\n"
        "  g: {type: data, format: fasta}\n"
        "outputs:\n"
        "  o: {outputSource: s/out}\n"
        "steps:\n"
        "  s:\n"
        "    tool_id: t\n"
        "    out:\n"
        "      out:\n"
        "        change_datatype: txt\n"
    )
    bad_ext_prod = (
        "id: demo\n"
        "version: 1\n"
        "title: Demo\n"
        "workflow: {file: workflows/demo.gxwf.yml}\n"
        "inputs: [{label: g, datatype: fasta, source: assembly_fasta}]\n"
        "outputs: [{label: o, role: out, filename: out.txt, datatype: txt}]\n"
        "property_extractor: does-not-exist\n"
        "properties: [{name: outcome, type: string, description: Outcome}]\n"
    )
    with pytest.raises(RegistryError, match="unknown property_extractor"):
        load_producer(write_pair(base_wf, bad_ext_prod), tmp_path)

    missing_roles_prod = bad_ext_prod.replace("does-not-exist", "liftoff-stats")
    with pytest.raises(RegistryError, match="requires output roles"):
        load_producer(write_pair(base_wf, missing_roles_prod), tmp_path)

    bad_out_wf = base_wf.replace("change_datatype:", "filetype:")
    ok_prod = (
        "id: demo\n"
        "version: 1\n"
        "title: Demo\n"
        "workflow: {file: workflows/demo.gxwf.yml}\n"
        "inputs: [{label: g, datatype: fasta, source: assembly_fasta}]\n"
        "outputs: [{label: o, role: out, filename: out.txt, datatype: txt}]\n"
    )
    with pytest.raises(RegistryError, match="unknown gxformat2 action key"):
        load_producer(write_pair(bad_out_wf, ok_prod), tmp_path)


# ---------------------------------------------------------------------------
# Donor GTF binding
# ---------------------------------------------------------------------------


def test_is_valid_donor_gene_model_url():
    ncbi_gene = (
        "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/655/"
        "GCF_000002655.1/genes/GCF_000002655.1_ASM265v1.ncbiGene.gtf.gz"
    )
    xeno = (
        "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/655/"
        "GCF_000002655.1/genes/GCF_000002655.1_ASM265v1.xenoRefGene.gtf.gz"
    )
    unknown = (
        "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/655/"
        "GCF_000002655.1/genes/GCF_000002655.1_ASM265v1.other.gtf.gz"
    )
    assert is_valid_donor_gene_model_url(DONOR, DONOR_GTF)
    assert is_valid_donor_gene_model_url(DONOR, ncbi_gene)
    assert not is_valid_donor_gene_model_url(TARGET, DONOR_GTF)
    assert not is_valid_donor_gene_model_url(TARGET, AUGUSTUS_GTF)
    assert not is_valid_donor_gene_model_url(DONOR, xeno)
    assert not is_valid_donor_gene_model_url(DONOR, unknown)
    assert not is_valid_donor_gene_model_url(DONOR, f"{DONOR_GTF}?token=secret")
    assert not is_valid_donor_gene_model_url(
        DONOR,
        "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/655/"
        "GCF_000002655.1/genes/nested/foo.ncbiRefSeq.gtf.gz",
    )


@pytest.mark.parametrize(
    "remainder",
    [
        "../GCF_000002655.1_ASM265v1.ncbiRefSeq.gtf.gz",
        "x?.ncbiRefSeq.gtf.gz",
        "x?y=GCF_000002655.1_ASM265v1.ncbiRefSeq.gtf.gz",
        "x#.ncbiRefSeq.gtf.gz",
    ],
    ids=["dot-dot", "query", "query-value", "fragment"],
)
def test_donor_gene_model_url_must_be_a_plain_file_under_genes(remainder):
    # Each keeps a valid suffix, so only the path-shape checks can refuse it.
    prefix = DONOR_GTF.rsplit("/", 1)[0] + "/"
    assert not is_valid_donor_gene_model_url(DONOR, prefix + remainder)


def test_bound_inputs_refuses_augustus_or_missing_donor_gtf():
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    subject = Subject(assembly=TARGET, compared_to=DONOR)

    resolved = bound_inputs(producer, subject, gene_models={DONOR: DONOR_GTF})
    assert resolved["donor_annotation"] == (DONOR, DONOR_GTF)

    with pytest.raises(RegistryError, match="no geneModelUrl"):
        bound_inputs(producer, subject, gene_models={})

    # Forgetting the catalog's gene models is a caller bug, not a missing URL.
    with pytest.raises(TypeError, match="gene_models"):
        bound_inputs(producer, subject)  # type: ignore[call-arg]
    with GalaxyClient("https://galaxy.test", "k") as client:
        with pytest.raises(TypeError, match="gene_models"):
            AssetPublisher(client, {TARGET})  # type: ignore[call-arg]

    augustus_donor = (
        "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/655/"
        "GCF_000002655.1/genes/GCF_000002655.1_ASM265v1.augustus.gtf.gz"
    )
    with pytest.raises(RegistryError, match="curated NCBI"):
        bound_inputs(producer, subject, gene_models={DONOR: augustus_donor})

    with pytest.raises(InputError, match="curated NCBI"):
        check_run_request(
            producer,
            {TARGET, DONOR},
            TARGET,
            {},
            compared_to=DONOR,
            gene_models={DONOR: augustus_donor},
        )


# ---------------------------------------------------------------------------
# liftoff-stats extractor
# ---------------------------------------------------------------------------


def _gene_row(
    gene_id: str,
    coverage: float = 1.0,
    seq_id: float = 0.99,
    extra_copy: int = 0,
    partial: bool = False,
) -> str:
    attrs = (
        f"ID={gene_id};coverage={coverage};sequence_ID={seq_id};"
        f"extra_copy_number={extra_copy}"
    )
    if partial:
        attrs += ";partial_mapping=True"
    return f"chr1\tLiftoff\tgene\t100\t900\t.\t+\t.\t{attrs}\n"


def test_extract_liftoff_stats_reads_bgzip_and_ignores_extra_copies(tmp_path):
    gff_gz = tmp_path / "projected-annotations.gff3.gz"
    with gzip.open(gff_gz, "wt", encoding="utf-8") as fh:
        fh.write(SAMPLE_GFF3)
    unmapped_gz = tmp_path / "unmapped-genes.txt.gz"
    with gzip.open(unmapped_gz, "wt", encoding="utf-8") as fh:
        fh.write(SAMPLE_UNMAPPED)

    props = extract_liftoff_stats(
        {"projected-annotations": gff_gz, "unmapped": unmapped_gz}
    )
    # 2 primary transferred genes (extra_copy_number=1 excluded) + 1 unmapped = 3
    assert props == {
        "outcome": "partial",
        "flags": ["high_partial_rate", "low_transfer_rate"],
        "donor_genes_total": 3,
        "genes_transferred": 2,
        "genes_unmapped": 1,
        "genes_partial": 1,
        "pct_genes_transferred": 66.67,
        "median_coverage": 0.9,
        "median_sequence_identity": 0.97,
    }


def test_liftoff_stats_thresholds_and_outcomes():
    # Exact boundary: 80% transferred (8/10) and 10% partial (1/10 -> 1/8 is 12.5%,
    # so use 8 transferred + 2 unmapped with 0 partial for exact 80% transfer,
    # and 10 transferred with 1 partial for exact 10% partial).
    at_80_transfer = liftoff_stats(
        [_gene_row(f"g{i}") for i in range(8)],
        ["u1\n", "u2\n"],
    )
    assert at_80_transfer["outcome"] == "ok"
    assert at_80_transfer["flags"] == []
    assert at_80_transfer["pct_genes_transferred"] == 80.0

    at_10_partial = liftoff_stats(
        [_gene_row(f"g{i}", partial=(i == 0)) for i in range(10)],
        [],
    )
    assert at_10_partial["outcome"] == "ok"
    assert at_10_partial["flags"] == []

    # High partial rate alone downgrades outcome to "partial" even at 100% transfer.
    high_partial_only = liftoff_stats(
        [_gene_row(f"g{i}", partial=(i < 2)) for i in range(10)],
        [],
    )
    assert high_partial_only["pct_genes_transferred"] == 100.0
    assert high_partial_only["flags"] == ["high_partial_rate"]
    assert high_partial_only["outcome"] == "partial"

    # Just below 80% transfer triggers low_transfer_rate and partial outcome.
    below_80 = liftoff_stats(
        [_gene_row(f"g{i}") for i in range(7)],
        ["u1\n", "u2\n", "u3\n"],
    )
    assert below_80["flags"] == ["low_transfer_rate"]
    assert below_80["outcome"] == "partial"


def test_liftoff_stats_reports_medians_not_means():
    # One badly mapped gene among three drags a mean well below the median.
    stats = liftoff_stats(
        [
            _gene_row("g1", coverage=1.0, seq_id=0.99),
            _gene_row("g2", coverage=0.1, seq_id=0.3),
            _gene_row("g3", coverage=0.95, seq_id=0.97),
        ],
        [],
    )
    assert stats["median_coverage"] == 0.95
    assert stats["median_sequence_identity"] == 0.97


def test_liftoff_stats_refuses_a_run_with_no_donor_genes(tmp_path):
    with pytest.raises(PropertyExtractionError, match="no donor genes"):
        liftoff_stats([], [])
    # Extra copies and comment lines aren't donor genes either.
    with pytest.raises(PropertyExtractionError, match="no donor genes"):
        liftoff_stats(
            ["##gff-version 3\n", _gene_row("g1_1", extra_copy=1)], ["# none\n", "\n"]
        )

    gff = tmp_path / "empty.gff3"
    gff.write_text("##gff-version 3\n", encoding="utf-8")
    unmapped = tmp_path / "unmapped.txt"
    unmapped.write_text("", encoding="utf-8")
    with pytest.raises(PropertyExtractionError, match="no donor genes"):
        extract_liftoff_stats({"projected-annotations": gff, "unmapped": unmapped})


def test_extract_liftoff_stats_empty_and_malformed(tmp_path):
    gff = tmp_path / "empty.gff3"
    gff.write_text("##gff-version 3\n", encoding="utf-8")
    unmapped = tmp_path / "unmapped.txt"
    unmapped.write_text("g1\ng2\n", encoding="utf-8")

    props = extract_liftoff_stats({"projected-annotations": gff, "unmapped": unmapped})
    assert props["outcome"] == "empty"
    assert props["genes_transferred"] == 0
    assert props["genes_unmapped"] == 2
    assert props["flags"] == ["low_transfer_rate"]

    bad = tmp_path / "bad.gff3"
    bad.write_text("not-enough-columns\n", encoding="utf-8")
    with pytest.raises(PropertyExtractionError, match="expected 9"):
        extract_liftoff_stats({"projected-annotations": bad, "unmapped": unmapped})

    # GTF-syntax Liftoff output must fail closed rather than silently returning 0.0.
    gtf_line = (
        "chr1\tLiftoff\tgene\t100\t900\t.\t+\t.\t"
        'gene_id "g1"; coverage "1.0"; sequence_ID "0.99"; extra_copy_number "0";\n'
    )
    with pytest.raises(
        PropertyExtractionError, match="missing required GFF3 attribute ID"
    ):
        liftoff_stats([gtf_line], [])

    # Missing required Liftoff attributes or out-of-range values fail closed.
    for bad_attrs, match in [
        (
            "ID=g1;coverage=1.0;sequence_ID=0.99",
            "missing required GFF3 attribute extra_copy_number",
        ),
        (
            "ID=g1;extra_copy_number=0;sequence_ID=0.99",
            "missing required GFF3 attribute coverage",
        ),
        (
            "ID=g1;extra_copy_number=0;coverage=1.0",
            "missing required GFF3 attribute sequence_ID",
        ),
        (
            "ID=g1;extra_copy_number=0;coverage=1.5;sequence_ID=0.9",
            r"must be in \[0, 1\]",
        ),
        (
            "ID=g1;extra_copy_number=0;coverage=0.9;sequence_ID=-0.1",
            r"must be in \[0, 1\]",
        ),
        (
            "ID=g1;extra_copy_number=nope;coverage=0.9;sequence_ID=0.9",
            "extra_copy_number isn't a non-negative integer",
        ),
    ]:
        line = f"chr1\tLiftoff\tgene\t1\t10\t.\t+\t.\t{bad_attrs}\n"
        with pytest.raises(PropertyExtractionError, match=match):
            liftoff_stats([line], [])


# ---------------------------------------------------------------------------
# RO-Crate PropertyValue injection
# ---------------------------------------------------------------------------


def test_strip_crate_injects_schema_org_property_values(tmp_path):
    exported = tmp_path / "exported.zip"
    stripped = tmp_path / "ro-crate.zip"
    _make_ro_crate_zip(exported)

    specs = [
        ProducerProperty(
            name="pct_genes_transferred",
            type="number",
            unit="percent",
            description="Percentage of donor genes transferred",
            property_id="http://edamontology.org/data_2048",
        ),
        ProducerProperty(
            name="outcome",
            type="string",
            enum=["ok", "partial", "empty"],
            description="Overall transfer outcome",
        ),
    ]
    props = {"pct_genes_transferred": 95.5, "outcome": "ok"}

    strip_crate(
        exported,
        stripped,
        extra_entities=property_value_entities(props, specs),
    )

    with zipfile.ZipFile(stripped) as zf:
        jobs = json.loads(zf.read("jobs_attrs.txt"))
        assert "command_line" not in jobs[0]
        crate = json.loads(zf.read("ro-crate-metadata.json"))

    by_id = {node["@id"]: node for node in crate["@graph"]}
    action = by_id["#invocation-1"]
    assert action["additionalProperty"] == [
        {"@id": "#brc-property-pct_genes_transferred"},
        {"@id": "#brc-property-outcome"},
    ]
    assert by_id["#brc-property-pct_genes_transferred"] == {
        "@id": "#brc-property-pct_genes_transferred",
        "@type": "PropertyValue",
        "name": "pct_genes_transferred",
        "value": 95.5,
        "description": "Percentage of donor genes transferred",
        "unitText": "percent",
        "propertyID": "http://edamontology.org/data_2048",
    }
    assert by_id["#brc-property-outcome"] == {
        "@id": "#brc-property-outcome",
        "@type": "PropertyValue",
        "name": "outcome",
        "value": "ok",
        "description": "Overall transfer outcome",
    }


def test_strip_crate_ignores_nested_metadata_and_picks_main_entity_action(tmp_path):
    exported = tmp_path / "exported.zip"
    stripped = tmp_path / "ro-crate.zip"
    graph = [
        {
            "@id": "ro-crate-metadata.json",
            "@type": "CreativeWork",
            "about": {"@id": "./"},
        },
        {
            "@id": "./",
            "@type": "Dataset",
            "mainEntity": {"@id": "workflows/main.gxwf.yml"},
        },
        {
            "@id": "#step-action",
            "@type": "CreateAction",
            "instrument": {"@id": "#some-tool"},
        },
        {
            "@id": "#workflow-action",
            "@type": "CreateAction",
            "instrument": {"@id": "workflows/main.gxwf.yml"},
        },
    ]
    _make_ro_crate_zip(exported, graph=graph)
    nested_payload = b'{"nested": true}'
    with zipfile.ZipFile(exported, "a") as zf:
        zf.writestr("datasets/ro-crate-metadata.json", nested_payload)

    spec = ProducerProperty(name="outcome", type="string", description="Outcome")
    strip_crate(
        exported,
        stripped,
        extra_entities=property_value_entities({"outcome": "ok"}, [spec]),
    )

    with zipfile.ZipFile(stripped) as zf:
        assert zf.read("datasets/ro-crate-metadata.json") == nested_payload
        crate = json.loads(zf.read("ro-crate-metadata.json"))
    by_id = {node["@id"]: node for node in crate["@graph"]}
    assert "additionalProperty" not in by_id["#step-action"]
    assert by_id["#workflow-action"]["additionalProperty"] == [
        {"@id": "#brc-property-outcome"}
    ]


def test_inject_crate_properties_requires_create_action():
    raw = json.dumps({"@graph": [{"@id": "./", "@type": "Dataset"}]}).encode()
    spec = ProducerProperty(name="outcome", type="string", description="Outcome")
    with pytest.raises(CrateError, match="no CreateAction"):
        inject_crate_properties(raw, property_value_entities({"outcome": "ok"}, [spec]))


def _outcome_entities() -> list[dict[str, Any]]:
    spec = ProducerProperty(name="outcome", type="string", description="Outcome")
    return property_value_entities({"outcome": "ok"}, [spec])


@pytest.mark.parametrize(
    "root",
    [
        {"@id": "./", "@type": "Dataset", "mainEntity": {"@id": "workflows/x.yml"}},
        {"@id": "./", "@type": "Dataset"},
    ],
    ids=["main-entity-mismatch", "no-main-entity"],
)
def test_inject_crate_properties_requires_the_workflow_action(root):
    # Only a tool step's action: falling back to it would put the bundle's
    # properties on the wrong run.
    graph = [
        root,
        {
            "@id": "#step-action",
            "@type": "CreateAction",
            "instrument": {"@id": "#some-tool"},
        },
    ]
    raw = json.dumps({"@graph": graph}).encode()
    with pytest.raises(CrateError, match="no CreateAction whose instrument"):
        inject_crate_properties(raw, _outcome_entities())


def _workflow_graph(**action_extra: Any) -> list[dict[str, Any]]:
    return [
        {"@id": "./", "@type": "Dataset", "mainEntity": {"@id": "wf.yml"}},
        {
            "@id": "#run",
            "@type": "CreateAction",
            "instrument": {"@id": "wf.yml"},
            **action_extra,
        },
    ]


@pytest.mark.parametrize(
    "raw, match",
    [
        (b"{not json", "isn't valid JSON"),
        (b"[]", "no @graph list"),
        (b'{"@context": "x"}', "no @graph list"),
        (b'{"@graph": {"@id": "./"}}', "no @graph list"),
        (b'{"@graph": ["./"]}', "entries must be objects"),
    ],
    ids=["invalid-json", "not-an-object", "no-graph", "graph-not-a-list", "scalar"],
)
def test_inject_crate_properties_rejects_malformed_metadata(raw, match):
    with pytest.raises(CrateError, match=match):
        inject_crate_properties(raw, _outcome_entities())


def test_inject_crate_properties_refuses_an_existing_property_id():
    graph = [*_workflow_graph(), {"@id": "#brc-property-outcome", "name": "x"}]
    raw = json.dumps({"@graph": graph}).encode()
    with pytest.raises(CrateError, match="already has #brc-property-outcome"):
        inject_crate_properties(raw, _outcome_entities())


@pytest.mark.parametrize(
    "existing",
    [{"@id": "#theirs"}, [{"@id": "#theirs"}]],
    ids=["single", "list"],
)
def test_inject_crate_properties_keeps_existing_additional_properties(existing):
    graph = _workflow_graph(additionalProperty=existing)
    raw = json.dumps({"@graph": graph}).encode()
    crate = json.loads(inject_crate_properties(raw, _outcome_entities()))
    action = next(n for n in crate["@graph"] if n["@id"] == "#run")
    assert action["additionalProperty"] == [
        {"@id": "#theirs"},
        {"@id": "#brc-property-outcome"},
    ]


def test_strip_crate_requires_root_metadata_for_properties(tmp_path):
    exported = tmp_path / "exported.zip"
    with zipfile.ZipFile(exported, "w") as zf:
        zf.writestr("jobs_attrs.txt", "[]")
        zf.writestr("datasets/ro-crate-metadata.json", b'{"nested": true}')
    with pytest.raises(CrateError, match="has no ro-crate-metadata.json"):
        strip_crate(exported, tmp_path / "ro-crate.zip", _outcome_entities())
    # Without properties to record, a crate with no root metadata is fine.
    strip_crate(exported, tmp_path / "plain.zip")


def test_strip_crate_injects_upstream_bundle_entities_with_properties(tmp_path):
    exported = tmp_path / "exported.zip"
    stripped = tmp_path / "ro-crate.zip"
    _make_ro_crate_zip(exported)
    spec = ProducerProperty(name="outcome", type="string", description="Outcome")
    recipe_inputs = {
        "plain": RecipeInput(sha256="1" * 64, size=10, source="plain.fa"),
        "QC matrix": RecipeInput(
            sha256="2" * 64,
            size=20,
            source="https://galaxy.test/api/datasets/d1/display",
            upstream_bundle_id="panel-qc-v1-p-vivax-abcd-1234",
        ),
    }
    entities = [
        *property_value_entities({"outcome": "ok"}, [spec]),
        *upstream_bundle_entities(recipe_inputs),
    ]
    strip_crate(exported, stripped, extra_entities=entities)
    with zipfile.ZipFile(stripped) as zf:
        crate = json.loads(zf.read("ro-crate-metadata.json"))
    by_id = {node["@id"]: node for node in crate["@graph"]}
    assert by_id["#invocation-1"]["additionalProperty"] == [
        {"@id": "#brc-property-outcome"},
        {"@id": "#brc-upstream-bundle-QC%20matrix"},
    ]
    assert by_id["#brc-upstream-bundle-QC%20matrix"]["value"] == (
        "panel-qc-v1-p-vivax-abcd-1234"
    )
    assert by_id["#brc-upstream-bundle-QC%20matrix"]["propertyID"] == "QC matrix"


# ---------------------------------------------------------------------------
# End-to-end publisher + API response with properties
# ---------------------------------------------------------------------------


def test_run_and_publish_annotation_liftover_end_to_end(tmp_path):
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    gff_bytes = gzip.compress(SAMPLE_GFF3.encode("utf-8"))
    tbi_bytes = gzip.compress(b"TBI\x01fake-tabix-body")
    unmapped_bytes = SAMPLE_UNMAPPED.encode("utf-8")

    exported_crate = tmp_path / "exported.zip"
    _make_ro_crate_zip(exported_crate)
    exported_bytes = exported_crate.read_bytes()

    inv_id = "0123456789abcdef"
    hist_id = "fedcba9876543210"
    wf_id = "1111222233334444"
    ds_target = "0000000000000001"
    ds_donor = "0000000000000002"
    ds_gtf = "0000000000000003"
    ds_gff = "0000000000000004"
    ds_unmapped = "0000000000000005"
    ds_crate = "0000000000000006"

    url_to_ds = {
        assembly_fasta_url(TARGET): ds_target,
        assembly_fasta_url(DONOR): ds_donor,
        DONOR_GTF: ds_gtf,
    }
    fetched_elements: list[dict[str, Any]] = []

    datasets: Dict[str, Dict[str, Any]] = {
        ds_target: {
            "id": ds_target,
            "state": "ok",
            "extension": "fasta",
            "file_size": 100,
            "hashes": [{"hash_function": "SHA-256", "hash_value": "1" * 64}],
            "sources": [{"source_uri": assembly_fasta_url(TARGET)}],
        },
        ds_donor: {
            "id": ds_donor,
            "state": "ok",
            "extension": "fasta",
            "file_size": 200,
            "hashes": [{"hash_function": "SHA-256", "hash_value": "2" * 64}],
            "sources": [{"source_uri": assembly_fasta_url(DONOR)}],
        },
        ds_gtf: {
            "id": ds_gtf,
            "state": "ok",
            "extension": "gtf",
            "file_size": 50,
            "hashes": [{"hash_function": "SHA-256", "hash_value": "3" * 64}],
            "sources": [{"source_uri": DONOR_GTF}],
        },
        ds_gff: {
            "id": ds_gff,
            "state": "ok",
            "extension": "gff_tabix.gz",
            "file_size": len(gff_bytes),
            "hashes": [
                {
                    "hash_function": "SHA-256",
                    "hash_value": hashlib.sha256(gff_bytes).hexdigest(),
                }
            ],
            "meta_files": [{"file_type": "tabix_index"}],
        },
        ds_unmapped: {
            "id": ds_unmapped,
            "state": "ok",
            "extension": "txt",
            "file_size": len(unmapped_bytes),
            "hashes": [
                {
                    "hash_function": "SHA-256",
                    "hash_value": hashlib.sha256(unmapped_bytes).hexdigest(),
                }
            ],
        },
    }
    blobs: Dict[str, bytes] = {
        ds_gff: gff_bytes,
        ds_unmapped: unmapped_bytes,
    }
    uploaded_crate: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/users/current":
            return httpx.Response(200, json={"username": "brc-bot"})
        if path == "/api/histories" and request.method == "POST":
            return httpx.Response(200, json={"id": hist_id})
        if path == "/api/workflows" and request.method == "GET":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": wf_id,
                        "owner": "brc-bot",
                        "tags": [workflow_tag(producer)],
                        "deleted": False,
                    }
                ],
            )
        if path == f"/api/workflows/{wf_id}/invocations" and request.method == "POST":
            return httpx.Response(200, json={"id": inv_id})
        if path == f"/api/invocations/{inv_id}":
            return httpx.Response(
                200,
                json={
                    "id": inv_id,
                    "state": "scheduled",
                    "history_id": hist_id,
                    "workflow_id": wf_id,
                    "steps": [],
                    "inputs": {
                        "0": {"label": "target_genome", "src": "hda", "id": ds_target},
                        "1": {"label": "donor_genome", "src": "hda", "id": ds_donor},
                        "2": {"label": "donor_annotation", "src": "hda", "id": ds_gtf},
                    },
                    "outputs": {
                        "lifted_gff3": {"src": "hda", "id": ds_gff},
                        "unmapped_features": {"src": "hda", "id": ds_unmapped},
                    },
                },
            )
        if path == f"/api/invocations/{inv_id}/request":
            return httpx.Response(200, json={})
        if path == "/api/jobs":
            return httpx.Response(200, json=[{"id": "job1", "state": "ok"}])
        if path == f"/api/workflows/{wf_id}":
            return httpx.Response(
                200,
                json={
                    "id": wf_id,
                    "owner": "brc-bot",
                    "tags": [workflow_tag(producer)],
                    "inputs": {
                        "0": {"label": "target_genome", "value": "", "uuid": None},
                        "1": {"label": "donor_genome", "value": "", "uuid": None},
                        "2": {"label": "donor_annotation", "value": "", "uuid": None},
                    },
                    "steps": {
                        "0": {"id": 0, "type": "data_input"},
                        "1": {"id": 1, "type": "data_input"},
                        "2": {"id": 2, "type": "data_input"},
                    },
                },
            )
        if path == f"/api/workflows/{wf_id}/versions":
            return httpx.Response(200, json=[{"version": 0}])
        if path == f"/api/invocations/{inv_id}/prepare_store_download":
            return httpx.Response(200, json={"storage_request_id": "store-1"})
        if path == "/api/short_term_storage/store-1/ready":
            return httpx.Response(200, json=True)
        if path == "/api/short_term_storage/store-1":
            return httpx.Response(200, content=exported_bytes)
        if path == "/api/tools/fetch":
            content_type = request.headers.get("content-type", "")
            if content_type.startswith("application/json"):
                body = json.loads(request.read())
                elem = body["targets"][0]["elements"][0]
                fetched_elements.append(elem)
                return httpx.Response(
                    200, json={"outputs": [{"id": url_to_ds[elem["url"]]}]}
                )
            # Extract the uploaded ro-crate.zip bytes from multipart form data.
            raw_body = request.read()
            start = raw_body.index(b"PK\x03\x04")
            end = raw_body.rindex(b"\r\n--")
            crate_bytes = raw_body[start:end]
            uploaded_crate.append(crate_bytes)
            blobs[ds_crate] = crate_bytes
            datasets[ds_crate] = {
                "id": ds_crate,
                "state": "ok",
                "extension": "zip",
                "file_size": len(crate_bytes),
                "hashes": [
                    {
                        "hash_function": "SHA-256",
                        "hash_value": hashlib.sha256(crate_bytes).hexdigest(),
                    }
                ],
            }
            return httpx.Response(200, json={"outputs": [{"id": ds_crate}]})
        if path.startswith("/api/datasets/"):
            parts = path.split("/")
            did = parts[3]
            if len(parts) == 4:
                return httpx.Response(200, json=datasets[did])
            if parts[4] == "permissions":
                return httpx.Response(200, json={})
            if parts[4] == "metadata_file":
                data = tbi_bytes
            else:
                data = blobs[did]
            if request.method == "HEAD":
                return httpx.Response(200, headers={"Content-Length": str(len(data))})
            if request.headers.get("Range") == "bytes=0-0":
                return httpx.Response(
                    206,
                    stream=httpx.ByteStream(data[:1]),
                    headers={"Content-Range": f"bytes 0-0/{len(data)}"},
                )
            return httpx.Response(200, content=data)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    transport = httpx.MockTransport(handler)
    bundles_dir = tmp_path / "bundles"
    with GalaxyClient(
        "https://galaxy.test", "secret-key", transport=transport
    ) as client:
        publisher = AssetPublisher(
            client,
            assemblies={TARGET, DONOR},
            bundles_dir=bundles_dir,
            gene_models={DONOR: DONOR_GTF},
            poll_interval=0.0,
        )
        result = publisher.run_and_publish(producer, TARGET, {}, compared_to=DONOR)

    assert [(e["url"], e["ext"], e["auto_decompress"]) for e in fetched_elements] == [
        (assembly_fasta_url(TARGET), "fasta", True),
        (assembly_fasta_url(DONOR), "fasta", True),
        (DONOR_GTF, "gtf", True),
    ]
    assert result.manifest.properties is not None
    assert result.manifest.properties["genes_transferred"] == 2
    assert result.manifest.properties["genes_unmapped"] == 1
    assert result.manifest.properties["pct_genes_transferred"] == 66.67

    # Confirm uploaded RO-Crate contains the PropertyValue nodes.
    assert len(uploaded_crate) == 1
    with zipfile.ZipFile(io.BytesIO(uploaded_crate[0])) as zf:
        crate = json.loads(zf.read("ro-crate-metadata.json"))
    pv_names = {
        node["name"]: node["value"]
        for node in crate["@graph"]
        if node.get("@type") == "PropertyValue"
    }
    assert pv_names["genes_transferred"] == 2
    assert pv_names["outcome"] == "partial"

    # Confirm the API serves the properties from the loaded catalog.
    catalog = AssetCatalog.load(bundles_dir, strict=True)
    test_app = FastAPI()
    test_app.include_router(assets.router, prefix="/api/v1/assets")
    test_app.dependency_overrides[get_asset_catalog] = lambda: catalog
    api = TestClient(test_app)
    resp = api.get(f"/api/v1/assets/assemblies/{TARGET}")
    assert resp.status_code == 200
    body = resp.json()
    assert (
        body["producers"][0]["bundles"][0]["properties"] == result.manifest.properties
    )


@pytest.mark.parametrize(
    "payload, match",
    [
        (b"not-gzip-at-all", "valid gzipped tabix"),
        (gzip.compress(b"CSI\x01csi-index"), "TBI tabix index"),
        (gzip.compress(b"plain-gzip-text"), "TBI tabix index"),
    ],
)
def test_tbi_magic_rejects_non_tbi_payloads(payload, match):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/metadata_file"):
            return httpx.Response(200, content=payload)
        raise AssertionError(request.url)

    transport = httpx.MockTransport(handler)
    with GalaxyClient(
        "https://galaxy.test", "secret-key", transport=transport
    ) as client:
        publisher = AssetPublisher(client, assemblies={TARGET, DONOR}, gene_models={})
        with pytest.raises(OutputMismatch, match=match):
            publisher._index_file(
                "aaaa1111bbbb2222",
                "tabix_index",
                "projected-annotations.gff3.gz.tbi",
            )


def test_tbi_magic_accepts_valid_tabix_index():
    payload = gzip.compress(b"TBI\x01index-bytes")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/metadata_file"):
            return httpx.Response(200, content=payload)
        raise AssertionError(request.url)

    transport = httpx.MockTransport(handler)
    with GalaxyClient(
        "https://galaxy.test", "secret-key", transport=transport
    ) as client:
        publisher = AssetPublisher(client, assemblies={TARGET, DONOR}, gene_models={})
        idx = publisher._index_file(
            "aaaa1111bbbb2222",
            "tabix_index",
            "projected-annotations.gff3.gz.tbi",
        )
    assert idx.filename == "projected-annotations.gff3.gz.tbi"
    assert idx.size == len(payload)


def test_invocation_digests_turns_a_missing_donor_gtf_into_an_input_error():
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    inv_id = "0123456789abcdef"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/api/invocations/{inv_id}/request":
            return httpx.Response(200, json={})
        raise AssertionError(request.url)

    invocation = {
        "id": inv_id,
        "inputs": {
            str(n): {"label": spec.label, "src": "hda", "id": f"{n:016d}"}
            for n, spec in enumerate(producer.inputs)
        },
    }
    with GalaxyClient(
        "https://galaxy.test", "secret-key", transport=httpx.MockTransport(handler)
    ) as client:
        publisher = AssetPublisher(client, assemblies={TARGET, DONOR}, gene_models={})
        with pytest.raises(InputError, match="no geneModelUrl"):
            publisher._invocation_recipe(
                producer, Subject(assembly=TARGET, compared_to=DONOR), invocation
            )


def _extracting_publisher(client: GalaxyClient) -> AssetPublisher:
    return AssetPublisher(
        client, assemblies={TARGET, DONOR}, gene_models={DONOR: DONOR_GTF}
    )


def test_extract_properties_turns_a_parse_failure_into_an_output_mismatch():
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    files = _liftover_manifest().files
    blobs = {
        "aaaa1111bbbb2222": b"chr1\tLiftoff\tgene\n",
        "cccc3333dddd4444": SAMPLE_UNMAPPED.encode(),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=blobs[request.url.path.split("/")[3]])

    with GalaxyClient(
        "https://galaxy.test", "secret-key", transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(OutputMismatch, match="liftoff-stats failed: .*expected 9"):
            _extracting_publisher(client)._extract_properties(producer, files)


def test_extract_properties_refuses_properties_off_the_producer_schema(monkeypatch):
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    off_schema = {**_valid_liftover_properties(), "outcome": "bogus"}
    monkeypatch.setitem(
        asset_publisher.EXTRACTORS,
        "liftoff-stats",
        PropertyExtractor(roles=frozenset(), extract=lambda files: off_schema),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(request.url)

    with GalaxyClient(
        "https://galaxy.test", "secret-key", transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(
            OutputMismatch, match="liftoff-stats produced invalid properties: .*bogus"
        ):
            _extracting_publisher(client)._extract_properties(
                producer, _liftover_manifest().files
            )


def test_shipped_workflows_pass_gxformat2_out_validation():
    registry = ProducerRegistry.load(ASSETS_DIR)
    assert registry.get("annotation-liftover", 1).id == "annotation-liftover"
