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
    GalaxyRun,
    ManifestProducer,
    Producer,
    ProducerInput,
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
from app.services.asset_catalog import AssetCatalog
from app.services.asset_galaxy import GalaxyClient
from app.services.asset_properties import (
    PropertyExtractionError,
    extract_liftoff_stats,
)
from app.services.asset_publisher import (
    AssetPublisher,
    DatasetError,
    InputError,
    OutputMismatch,
    _inject_crate_properties,
    _strip_crate,
    check_run_request,
    workflow_tag,
)
from app.services.asset_registry import (
    ProducerRegistry,
    RegistryError,
    bound_inputs,
    check_bundle,
    is_valid_donor_gene_model_url,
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
                role="annotations",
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
                ProducerInput(label="target", datatype="fasta", source="assembly_fasta")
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


def test_manifest_rejects_non_finite_and_oversized_properties():
    with pytest.raises(ValidationError, match="finite number"):
        _liftover_manifest(properties={"score": float("nan")})

    oversized = {f"k_{i}": "x" * 200 for i in range(25)}
    with pytest.raises(ValidationError, match="exceeds 4096 bytes"):
        _liftover_manifest(properties=oversized)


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


# ---------------------------------------------------------------------------
# Donor GTF binding
# ---------------------------------------------------------------------------


def test_is_valid_donor_gene_model_url():
    assert is_valid_donor_gene_model_url(DONOR, DONOR_GTF)
    assert not is_valid_donor_gene_model_url(TARGET, DONOR_GTF)
    assert not is_valid_donor_gene_model_url(TARGET, AUGUSTUS_GTF)
    assert not is_valid_donor_gene_model_url(DONOR, f"{DONOR_GTF}?token=secret")
    assert not is_valid_donor_gene_model_url(
        DONOR,
        "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/655/"
        "GCF_000002655.1/genes/nested/foo.ncbiRefSeq.gtf.gz",
    )


def test_bound_inputs_refuses_augustus_or_missing_donor_gtf():
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    subject = Subject(assembly=TARGET, compared_to=DONOR)

    resolved = bound_inputs(producer, subject, gene_models={DONOR: DONOR_GTF})
    assert resolved["donor_annotation"] == (DONOR, DONOR_GTF)

    with pytest.raises(RegistryError, match="no geneModelUrl"):
        bound_inputs(producer, subject, gene_models={})

    augustus_donor = (
        "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/655/"
        "GCF_000002655.1/genes/GCF_000002655.1_ASM265v1.augustus.gtf.gz"
    )
    with pytest.raises(RegistryError, match="non-AUGUSTUS"):
        bound_inputs(producer, subject, gene_models={DONOR: augustus_donor})

    with pytest.raises(InputError, match="non-AUGUSTUS"):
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


def test_extract_liftoff_stats_reads_bgzip_and_ignores_extra_copies(tmp_path):
    gff_gz = tmp_path / "projected-annotations.gff3.gz"
    with gzip.open(gff_gz, "wt", encoding="utf-8") as fh:
        fh.write(SAMPLE_GFF3)
    unmapped = tmp_path / "unmapped-genes.txt"
    unmapped.write_text(SAMPLE_UNMAPPED, encoding="utf-8")

    props = extract_liftoff_stats({"annotations": gff_gz, "unmapped": unmapped})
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


def test_extract_liftoff_stats_empty_and_malformed(tmp_path):
    gff = tmp_path / "empty.gff3"
    gff.write_text("##gff-version 3\n", encoding="utf-8")
    unmapped = tmp_path / "unmapped.txt"
    unmapped.write_text("g1\ng2\n", encoding="utf-8")

    props = extract_liftoff_stats({"annotations": gff, "unmapped": unmapped})
    assert props["outcome"] == "empty"
    assert props["genes_transferred"] == 0
    assert props["genes_unmapped"] == 2
    assert props["flags"] == ["low_transfer_rate"]

    bad = tmp_path / "bad.gff3"
    bad.write_text("not-enough-columns\n", encoding="utf-8")
    with pytest.raises(PropertyExtractionError, match="expected 9"):
        extract_liftoff_stats({"annotations": bad, "unmapped": unmapped})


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

    _strip_crate(exported, stripped, properties=props, property_specs=specs)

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


def test_inject_crate_properties_requires_create_action():
    raw = json.dumps({"@graph": [{"@id": "./", "@type": "Dataset"}]}).encode()
    spec = ProducerProperty(name="outcome", type="string", description="Outcome")
    with pytest.raises(DatasetError, match="no CreateAction"):
        _inject_crate_properties(raw, {"outcome": "ok"}, [spec])


# ---------------------------------------------------------------------------
# End-to-end publisher + API response with properties
# ---------------------------------------------------------------------------


def test_publish_annotation_liftover_writes_manifest_and_crate_properties(tmp_path):
    producer = ProducerRegistry.load().get("annotation-liftover", 1)
    gff_bytes = gzip.compress(SAMPLE_GFF3.encode("utf-8"))
    tbi_bytes = gzip.compress(b"fake-tbi-index")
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
        result = publisher.publish(producer, TARGET, inv_id, compared_to=DONOR)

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


def test_tbi_magic_is_checked_on_index_file(tmp_path):
    producer = ProducerRegistry.load().get("annotation-liftover", 1)

    # Minimal mock returning non-gzip bytes for tabix_index.
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/metadata_file"):
            return httpx.Response(200, content=b"not-a-tbi")
        raise AssertionError(request.url)

    transport = httpx.MockTransport(handler)
    with GalaxyClient(
        "https://galaxy.test", "secret-key", transport=transport
    ) as client:
        publisher = AssetPublisher(client, assemblies={TARGET, DONOR})
        with pytest.raises(OutputMismatch, match="BGZF/TBI"):
            publisher._index_file(
                "aaaa1111bbbb2222",
                "tabix_index",
                "projected-annotations.gff3.gz.tbi",
            )
    assert producer.id == "annotation-liftover"
