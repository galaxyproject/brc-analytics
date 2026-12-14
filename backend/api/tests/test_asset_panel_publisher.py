"""End-to-end tests for panel publishing, HDCA list collections, fixed and
panel-bound workflow parameters, optional inputs, bundle_output chains, the
vendored comparative-panel-qc v1 producer, and panel CLI flags."""

import argparse
import io
import json
import shutil
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

import httpx
import pytest
import yaml

from app.models.assets import (
    CollectionProducerInput,
    DatasetProducerInput,
    PanelDefinition,
    PanelMember,
    ParameterProducerInput,
    Producer,
    ProducerOutput,
    ProducerWorkflow,
)
from app.services import asset_publisher
from app.services.asset_catalog import AssetCatalog
from app.services.asset_check import check_bundles
from app.services.asset_galaxy import AnonymousClient, GalaxyClient
from app.services.asset_panels import PanelRegistry
from app.services.asset_publisher import (
    AlreadyPublished,
    AssetPublisher,
    DatasetError,
    InputError,
    OutputMismatch,
    PublishInProgress,
    UnknownAssembly,
    UnknownPanelError,
    check_run_request,
)
from app.services.asset_registry import ASSETS_DIR, ProducerRegistry, check_bundle
from app.services.asset_store import load_manifest
from app.services.catalog_data import assembly_fasta_url
from scripts import publish_assets
from tests.test_asset_panels import (
    PVP01,
    PVW1,
    SALI,
    _write_panel_yaml,
)
from tests.test_asset_publisher import (
    GALAXY,
    KEY,
    FakeGalaxy,
    runs_like,
    written,
)

PANEL_CATALOG = frozenset({PVP01, SALI, PVW1})


def _panel(
    panel_id: str = "p-vivax",
    members: Optional[List[PanelMember]] = None,
    reference_assembly: Optional[str] = PVP01,
) -> PanelDefinition:
    return PanelDefinition(
        id=panel_id,
        title="Plasmodium vivax comparative panel",
        description="Curated P. vivax test panel.",
        rank="species",
        taxon_id="5855",
        reference_assembly=reference_assembly,
        members=members
        or [
            PanelMember(accession=PVP01, label="PvP01"),
            PanelMember(accession=SALI, label="Sal-I"),
        ],
    )


def _panel_publisher(
    galaxy: FakeGalaxy,
    bundles_dir: Path,
    panels: PanelRegistry,
    *,
    assets_dir: Optional[Path] = None,
    assemblies: frozenset[str] = PANEL_CATALOG,
) -> AssetPublisher:
    transport = httpx.MockTransport(galaxy.handler)
    client = GalaxyClient(GALAXY, KEY, transport=transport)
    kwargs = {}
    if assets_dir is not None:
        kwargs["assets_dir"] = assets_dir
    return AssetPublisher(
        client,
        assemblies,
        bundles_dir=bundles_dir,
        poll_interval=0.0,
        gene_models={},
        panels=panels,
        **kwargs,
    )


def _write_workflow(assets_dir: Path, filename: str, inputs: Dict[str, dict]) -> str:
    wf_dir = assets_dir / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    rel = f"workflows/{filename}"
    (assets_dir / rel).write_text(
        yaml.safe_dump(
            {
                "class": "GalaxyWorkflow",
                "label": filename,
                "inputs": inputs,
                "outputs": {"result": {"outputSource": "step1/out"}},
                "steps": {},
            }
        ),
        encoding="utf-8",
    )
    return rel


def _make_proteome(tmp_path: Path, name: str = "pvp01.faa") -> Path:
    path = tmp_path / name
    path.write_bytes(b">prot1\nMKTLLLTLVVVTIVCLDLGYT\n")
    return path


def _workflow_ro_crate_zip(workflow_path: str = "workflows/down.gxwf.yml") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("jobs_attrs.txt", "[]")
        zf.writestr("datasets_attrs.txt", "[]")
        zf.writestr(
            "ro-crate-metadata.json",
            json.dumps(
                {
                    "@context": "https://w3id.org/ro/crate/1.1/context",
                    "@graph": [
                        {
                            "@id": "ro-crate-metadata.json",
                            "@type": "CreativeWork",
                            "about": {"@id": "./"},
                        },
                        {
                            "@id": "./",
                            "@type": "Dataset",
                            "mainEntity": {"@id": workflow_path},
                        },
                        {
                            "@id": "#invocation-1",
                            "@type": "CreateAction",
                            "instrument": {"@id": workflow_path},
                        },
                    ],
                }
            ),
        )
    return buf.getvalue()


# ---------- Shipped comparative-panel-qc v1 producer end-to-end ----------


def test_shipped_comparative_panel_qc_end_to_end(tmp_path: Path):
    registry = ProducerRegistry.load()
    producer = registry.get("comparative-panel-qc", 1)
    assert producer.for_panel is True
    assert producer.scope == "panel"

    galaxy = FakeGalaxy()
    runs_like(galaxy, producer)
    panel = _panel()
    panels = PanelRegistry([panel])
    bundles_dir = tmp_path / "bundles"
    pub = _panel_publisher(galaxy, bundles_dir, panels)
    proteome = _make_proteome(tmp_path)

    started = pub.run(
        producer,
        panel="p-vivax",
        collections={"Annotated proteomes": [("PvP01", str(proteome))]},
    )
    # Parameters must be sent as bare scalars and collections as hdca refs.
    sent_inputs = galaxy.invoke_payloads[0]["inputs"]
    assert sent_inputs["Genome assemblies"]["src"] == "hdca"
    assert sent_inputs["Annotated proteomes"]["src"] == "hdca"
    assert sent_inputs["BUSCO database"] == "v5"
    assert sent_inputs["BUSCO lineage"] == "eukaryota_odb10"
    assert started.parameters == {
        "BUSCO database": "v5",
        "BUSCO lineage": "eukaryota_odb10",
    }

    result = pub.publish(producer, panel="p-vivax", invocation_id=started.invocation_id)
    manifest = result.manifest
    assert manifest.schema_version == 2
    multiqc = next(f for f in manifest.files if f.role == "multiqc-report")
    assert multiqc.url == f"{GALAXY}/api/datasets/{multiqc.dataset_id}/display"
    assert all(
        f.url == f"{GALAXY}/api/datasets/{f.dataset_id}/display?to_ext={f.datatype}"
        for f in manifest.files
        if f.role != "multiqc-report"
    )
    assert manifest.bundle_id == started.bundle_id
    assert (
        result.path == bundles_dir / "panels" / "p-vivax" / f"{manifest.bundle_id}.json"
    )
    assert manifest.subject.panel is not None
    assert manifest.subject.panel.panel_id == "p-vivax"
    assert manifest.subject.panel.membership_sha256 == panel.membership_sha256
    assert [
        el.identifier
        for el in manifest.recipe.collections["Genome assemblies"].elements
    ] == [
        "PvP01",
        "Sal-I",
    ]
    assert [
        el.source for el in manifest.recipe.collections["Genome assemblies"].elements
    ] == [assembly_fasta_url(PVP01), assembly_fasta_url(SALI)]
    assert [
        el.identifier
        for el in manifest.recipe.collections["Annotated proteomes"].elements
    ] == ["PvP01"]
    assert manifest.recipe.parameters == {
        "BUSCO database": "v5",
        "BUSCO lineage": "eukaryota_odb10",
    }
    assert sorted(f.role for f in manifest.files) == [
        "jaccard-labels",
        "jaccard-matrix",
        "max-containment-matrix",
        "multiqc-report",
        "panel-members",
    ]
    assert sorted(f.role for f in manifest.files) == sorted(
        o.role for o in producer.outputs
    )
    assert manifest.ro_crate.filename == "ro-crate.zip"
    assert manifest.ro_crate.role == "ro-crate"
    assert manifest.ro_crate.datatype == "zip"

    # Verify auto_decompress flags and collection creation ordering/type.
    ga_uploads = [
        d
        for d in galaxy.datasets.values()
        if d["sources"] and d["auto_decompress"] is not None
    ]
    assert [d["auto_decompress"] for d in ga_uploads] == [True, True]
    ap_uploads = [
        d
        for d in galaxy.datasets.values()
        if d["name"] == "pvp01.faa" and d["auto_decompress"] is not None
    ]
    assert [d["auto_decompress"] for d in ap_uploads] == [False]
    ga_hdca = sent_inputs["Genome assemblies"]["id"]
    ga_col = galaxy.collections[ga_hdca]
    assert ga_col["collection_type"] == "list"
    assert [
        el["element_identifier"]
        for el in galaxy.collection_contents[(ga_hdca, ga_col["collection_id"])]
    ] == ["PvP01", "Sal-I"]
    ap_hdca = sent_inputs["Annotated proteomes"]["id"]
    ap_col = galaxy.collections[ap_hdca]
    assert ap_col["collection_type"] == "list"
    inv = galaxy.invocations[started.invocation_id]
    assert sorted(inv["output_collections"]) == sorted(
        [
            "Sourmash signatures",
            "BUSCO summaries",
            "FASTA indexes",
            "Chromosome sizes",
        ]
    )
    check_bundle(load_manifest(result.path), producer)

    # Catalog strict load and check_bundles both accept the published panel bundle.
    catalog = AssetCatalog.load(
        bundles_dir, registry=registry, panels=panels, strict=True
    )
    assert catalog.bundle(manifest.bundle_id) == manifest
    assert catalog.is_current_composition(manifest) is True
    with AnonymousClient(transport=httpx.MockTransport(galaxy.handler)) as anon:
        report = check_bundles(anon, bundles_dir, registry=registry, panels=panels)
    assert report.ok, report.problems


# ---------- Workflow input pre-validation ----------


def test_run_prevalidates_workflow_input_labels_and_kinds(tmp_path: Path):
    assets_dir = tmp_path / "assets"
    rel_missing = _write_workflow(
        assets_dir, "missing.gxwf.yml", {"Genome assemblies": {"type": "collection"}}
    )
    rel_wrong_kind = _write_workflow(
        assets_dir,
        "wrong_kind.gxwf.yml",
        {
            "Genome assemblies": {"type": "data"},  # should be collection!
            "BUSCO lineage": {"type": "string"},
        },
    )
    panel = _panel()
    panels = PanelRegistry([panel])

    def _prod(wf_file: str) -> Producer:
        return Producer(
            id="panel-qc",
            version=1,
            title="QC",
            scope="panel",
            workflow=ProducerWorkflow(file=wf_file),
            inputs=[
                CollectionProducerInput(
                    label="Genome assemblies",
                    datatype="fasta",
                    source="panel_assembly_fastas",
                ),
                ParameterProducerInput(
                    label="BUSCO lineage",
                    param_type="string",
                    value="eukaryota_odb10",
                ),
            ],
            outputs=[
                ProducerOutput(
                    label="result",
                    role="result",
                    filename="result.tsv",
                    datatype="tabular",
                )
            ],
        )

    galaxy = FakeGalaxy()
    pub = _panel_publisher(galaxy, tmp_path / "bundles", panels, assets_dir=assets_dir)
    with pytest.raises(OutputMismatch, match="no input step labelled 'BUSCO lineage'"):
        pub.run(_prod(rel_missing), panel="p-vivax")
    assert galaxy.history_names == []
    assert not any(url.endswith("/api/tools/fetch") for url in galaxy.requests)
    assert galaxy.invoke_payloads == []

    galaxy2 = FakeGalaxy()
    pub2 = _panel_publisher(
        galaxy2, tmp_path / "bundles", panels, assets_dir=assets_dir
    )
    with pytest.raises(
        OutputMismatch, match="is data_input, expected data_collection_input"
    ):
        pub2.run(_prod(rel_wrong_kind), panel="p-vivax")
    assert galaxy2.history_names == []
    assert not any(url.endswith("/api/tools/fetch") for url in galaxy2.requests)
    assert galaxy2.invoke_payloads == []

    # Parameter type mismatch (e.g. workflow declares boolean vs producer string).
    rel_wrong_param = _write_workflow(
        assets_dir,
        "wrong_param.gxwf.yml",
        {
            "Genome assemblies": {"type": "collection"},
            "BUSCO lineage": {"type": "boolean"},
        },
    )
    galaxy3 = FakeGalaxy()
    pub3 = _panel_publisher(
        galaxy3, tmp_path / "bundles", panels, assets_dir=assets_dir
    )
    with pytest.raises(
        OutputMismatch, match="parameter_type 'boolean', expected 'text'"
    ):
        pub3.run(_prod(rel_wrong_param), panel="p-vivax")
    assert galaxy3.history_names == []

    # Undeclared parameter step with a default value: Galaxy would auto-populate
    # it at invoke time and publish() would reject the unexpected parameter.
    rel_extra_default_param = _write_workflow(
        assets_dir,
        "extra_default_param.gxwf.yml",
        {
            "Genome assemblies": {"type": "collection"},
            "BUSCO lineage": {"type": "string"},
            "surprise_flag": {"type": "boolean", "default": False},
        },
    )
    galaxy4 = FakeGalaxy()
    pub4 = _panel_publisher(
        galaxy4, tmp_path / "bundles", panels, assets_dir=assets_dir
    )
    with pytest.raises(
        OutputMismatch,
        match="undeclared parameter input 'surprise_flag' with a default",
    ):
        pub4.run(_prod(rel_extra_default_param), panel="p-vivax")
    assert galaxy4.history_names == []

    # Duplicate input labels or malformed inputs/steps schemas from Galaxy fail loudly.
    rel_ok = _write_workflow(
        assets_dir,
        "ok.gxwf.yml",
        {
            "Genome assemblies": {"type": "collection"},
            "BUSCO lineage": {"type": "string"},
        },
    )
    galaxy5 = FakeGalaxy()
    pub5 = _panel_publisher(
        galaxy5, tmp_path / "bundles", panels, assets_dir=assets_dir
    )
    wf_id = pub5.workflow(_prod(rel_ok))
    galaxy5.workflows[0]["inputs"]["99"] = {
        "label": "BUSCO lineage",
        "value": "",
        "uuid": None,
    }
    galaxy5.workflows[0]["steps"]["99"] = {"id": 99, "type": "data_input"}
    with pytest.raises(
        OutputMismatch,
        match=f"workflow {wf_id} has duplicate input label 'BUSCO lineage'",
    ):
        pub5.run(_prod(rel_ok), panel="p-vivax")
    assert galaxy5.history_names == []

    galaxy6 = FakeGalaxy()
    pub6 = _panel_publisher(
        galaxy6, tmp_path / "bundles", panels, assets_dir=assets_dir
    )
    wf_id6 = pub6.workflow(_prod(rel_ok))
    galaxy6.workflows[0]["inputs"] = None
    with pytest.raises(OutputMismatch, match=f"workflow {wf_id6} has unexpected"):
        pub6.run(_prod(rel_ok), panel="p-vivax")
    assert galaxy6.history_names == []


# ---------- Optional inputs & panel-bound parameters ----------


def test_optional_inputs_omitted_without_null_and_panel_bound_params(tmp_path: Path):
    assets_dir = tmp_path / "assets"
    wf_file = _write_workflow(
        assets_dir,
        "opt.gxwf.yml",
        {
            "Genome assemblies": {"type": "collection"},
            "Optional proteomes": {"type": "collection"},
            "Optional map": {"type": "data"},
            "panel_slug": {"type": "string"},
            "ref_label": {"type": "string"},
            "strict_mode": {"type": "boolean"},
        },
    )
    producer = Producer(
        id="panel-opt",
        version=1,
        title="Optional test",
        scope="panel",
        workflow=ProducerWorkflow(file=wf_file),
        inputs=[
            CollectionProducerInput(
                label="Genome assemblies",
                datatype="fasta",
                source="panel_assembly_fastas",
            ),
            CollectionProducerInput(
                label="Optional proteomes",
                datatype="fasta",
                source="operator",
                optional=True,
                match_panel_members="subset",
            ),
            DatasetProducerInput(
                label="Optional map",
                datatype="tabular",
                source="operator",
                optional=True,
            ),
            ParameterProducerInput(
                label="panel_slug", source="panel_id", param_type="string"
            ),
            ParameterProducerInput(
                label="ref_label", source="panel_reference_label", param_type="string"
            ),
            ParameterProducerInput(
                label="strict_mode", param_type="boolean", value=True
            ),
        ],
        outputs=[
            ProducerOutput(
                label="result", role="result", filename="result.tsv", datatype="tabular"
            )
        ],
    )

    galaxy = FakeGalaxy()
    galaxy.outputs = {"result": (b"ok\n", "tabular")}
    panel = _panel()
    panels = PanelRegistry([panel])
    bundles_dir = tmp_path / "bundles"
    pub = _panel_publisher(galaxy, bundles_dir, panels, assets_dir=assets_dir)

    # Omit both optional inputs: neither may appear as null in workflow inputs.
    started = pub.run(producer, panel="p-vivax")
    sent = galaxy.invoke_payloads[0]["inputs"]
    assert "Optional proteomes" not in sent
    assert "Optional map" not in sent
    assert sent["panel_slug"] == "p-vivax"
    assert sent["ref_label"] == "PvP01"
    assert sent["strict_mode"] is True
    assert started.omitted_inputs == ["Optional map", "Optional proteomes"]

    published = pub.publish(
        producer, panel="p-vivax", invocation_id=started.invocation_id
    )
    assert published.manifest.recipe.omitted_inputs == [
        "Optional map",
        "Optional proteomes",
    ]
    assert published.manifest.recipe.parameters == {
        "panel_slug": "p-vivax",
        "ref_label": "PvP01",
        "strict_mode": True,
    }
    check_bundle(load_manifest(published.path), producer)

    # Strict bool vs int parameter mismatch (1 instead of True) rejected on publish.
    inv = galaxy.invocations[started.invocation_id]
    for entry in inv["input_step_parameters"].values():
        if entry["label"] == "strict_mode":
            entry["parameter_value"] = 1
    with pytest.raises(InputError, match="parameter strict_mode is 1"):
        pub.publish(
            producer, panel="p-vivax", invocation_id=started.invocation_id, force=True
        )

    # Panel without reference_assembly fails before touching Galaxy.
    no_ref = _panel(panel_id="no-ref", reference_assembly=None)
    galaxy_ref = FakeGalaxy()
    pub_ref = _panel_publisher(
        galaxy_ref, bundles_dir, PanelRegistry([no_ref]), assets_dir=assets_dir
    )
    with pytest.raises(InputError, match="to define reference_assembly"):
        pub_ref.run(producer, panel="no-ref")
    assert galaxy_ref.requests == []


# ---------- bundle_output chaining & composition-drift refusal ----------


def test_bundle_output_chain_auto_override_and_mixed_composition_refusal(
    tmp_path: Path,
):
    assets_dir = tmp_path / "assets"
    wf_up = _write_workflow(
        assets_dir, "up.gxwf.yml", {"Genome assemblies": {"type": "collection"}}
    )
    wf_down = _write_workflow(
        assets_dir,
        "down.gxwf.yml",
        {
            "QC matrix": {"type": "data"},
            "panel_slug": {"type": "string"},
        },
    )
    up_prod = Producer(
        id="panel-qc",
        version=1,
        title="Upstream QC",
        scope="panel",
        workflow=ProducerWorkflow(file=wf_up),
        inputs=[
            CollectionProducerInput(
                label="Genome assemblies",
                datatype="fasta",
                source="panel_assembly_fastas",
            )
        ],
        outputs=[
            ProducerOutput(
                label="result", role="qc-matrix", filename="qc.csv", datatype="csv"
            )
        ],
    )
    down_prod = Producer(
        id="panel-selection",
        version=1,
        title="Downstream selection",
        scope="panel",
        workflow=ProducerWorkflow(file=wf_down),
        inputs=[
            DatasetProducerInput(
                label="QC matrix",
                datatype="csv",
                source="bundle_output",
                upstream_producer="panel-qc",
                upstream_role="qc-matrix",
            ),
            ParameterProducerInput(
                label="panel_slug", source="panel_id", param_type="string"
            ),
        ],
        outputs=[
            ProducerOutput(
                label="result",
                role="selection-table",
                filename="selection.tsv",
                datatype="tabular",
            )
        ],
    )

    panel_v1 = _panel()
    panels_v1 = PanelRegistry([panel_v1])
    bundles_dir = tmp_path / "bundles"
    galaxy = FakeGalaxy()
    galaxy.outputs = {"result": (b"a,b\n1,0.5\n", "csv")}
    pub = _panel_publisher(galaxy, bundles_dir, panels_v1, assets_dir=assets_dir)

    # Downstream run before upstream exists fails without touching Galaxy.
    with pytest.raises(InputError, match="no matching-composition published panel-qc"):
        pub.run(down_prod, panel="p-vivax")
    assert galaxy.requests == []

    # Publish upstream bundle v1 and forced second run so override can pick up1.
    up1 = pub.run_and_publish(up_prod, panel="p-vivax")
    up2 = pub.run_and_publish(up_prod, panel="p-vivax", force=True)
    assert up2.manifest.bundle_id != up1.manifest.bundle_id

    galaxy.outputs = {"result": (b"og\tsites\nOG1\t3\n", "tabular")}
    galaxy.crate = _workflow_ro_crate_zip()
    down_res = pub.run_and_publish(
        down_prod,
        panel="p-vivax",
        upstream_bundles={"QC matrix": up1.manifest.bundle_id},
    )
    assert down_res.manifest.recipe.inputs["QC matrix"].upstream_bundle_id == (
        up1.manifest.bundle_id
    )
    crate_bytes = galaxy.datasets[down_res.manifest.ro_crate.dataset_id]["content"]
    with zipfile.ZipFile(io.BytesIO(crate_bytes)) as zf:
        crate_meta = json.loads(zf.read("ro-crate-metadata.json"))
    by_id = {node["@id"]: node for node in crate_meta["@graph"]}
    expected_ref_id = "#brc-upstream-bundle-QC%20matrix"
    assert {"@id": expected_ref_id} in by_id["#invocation-1"].get(
        "additionalProperty", []
    )
    assert by_id[expected_ref_id] == {
        "@id": expected_ref_id,
        "@type": "PropertyValue",
        "name": "upstream_bundle_id",
        "propertyID": "QC matrix",
        "value": up1.manifest.bundle_id,
        "description": "Upstream asset bundle ID for workflow input QC matrix.",
    }
    # Full catalog strict load verifies the 2-step chain!
    reg = ProducerRegistry([up_prod, down_prod])
    catalog = AssetCatalog.load(
        bundles_dir, registry=reg, panels=panels_v1, strict=True
    )
    assert catalog.bundle(down_res.manifest.bundle_id) == down_res.manifest

    # Evolving the panel to 3 members must block chaining against the 2-member upstream!
    panel_v2 = _panel(
        members=[
            PanelMember(accession=PVP01, label="PvP01"),
            PanelMember(accession=SALI, label="Sal-I"),
            PanelMember(accession=PVW1, label="PvW1"),
        ]
    )
    pub_v2 = _panel_publisher(
        galaxy, bundles_dir, PanelRegistry([panel_v2]), assets_dir=assets_dir
    )
    with pytest.raises(InputError, match="no matching-composition published panel-qc"):
        pub_v2.run(down_prod, panel="p-vivax")
    with pytest.raises(InputError, match="isn't a matching-composition published"):
        pub_v2.run(
            down_prod,
            panel="p-vivax",
            upstream_bundles={"QC matrix": up1.manifest.bundle_id},
        )


def test_bundle_output_auto_resolution_and_failure_modes(tmp_path: Path):
    assets_dir = tmp_path / "assets"
    wf_up = _write_workflow(
        assets_dir, "up.gxwf.yml", {"Genome assemblies": {"type": "collection"}}
    )
    wf_down = _write_workflow(
        assets_dir,
        "down.gxwf.yml",
        {
            "Genome assemblies": {"type": "collection"},
            "QC matrix": {"type": "data"},
            "Optional notes": {"type": "data"},
        },
    )
    up_v1 = Producer(
        id="panel-qc",
        version=1,
        title="Upstream QC v1",
        scope="panel",
        workflow=ProducerWorkflow(file=wf_up),
        inputs=[
            CollectionProducerInput(
                label="Genome assemblies",
                datatype="fasta",
                source="panel_assembly_fastas",
            )
        ],
        outputs=[
            ProducerOutput(
                label="result", role="qc-matrix", filename="qc.csv", datatype="csv"
            )
        ],
    )
    up_v2 = up_v1.model_copy(update={"version": 2, "title": "Upstream QC v2"})
    down_opt = Producer(
        id="panel-down",
        version=1,
        title="Downstream",
        scope="panel",
        workflow=ProducerWorkflow(file=wf_down),
        inputs=[
            CollectionProducerInput(
                label="Genome assemblies",
                datatype="fasta",
                source="panel_assembly_fastas",
            ),
            DatasetProducerInput(
                label="QC matrix",
                datatype="csv",
                source="bundle_output",
                upstream_producer="panel-qc",
                upstream_role="qc-matrix",
                optional=True,
            ),
            DatasetProducerInput(
                label="Optional notes",
                datatype="txt",
                source="bundle_output",
                upstream_producer="panel-qc",
                upstream_role="missing-role",
                optional=True,
            ),
        ],
        outputs=[
            ProducerOutput(
                label="result", role="out", filename="out.tsv", datatype="tabular"
            )
        ],
    )
    panel_v1 = _panel()
    panel_v2 = _panel(
        members=[
            PanelMember(accession=PVP01, label="PvP01"),
            PanelMember(accession=SALI, label="Sal-I"),
            PanelMember(accession=PVW1, label="PvW1"),
        ]
    )
    bundles_dir = tmp_path / "bundles"
    galaxy = FakeGalaxy()
    pub_v1 = _panel_publisher(
        galaxy, bundles_dir, PanelRegistry([panel_v1]), assets_dir=assets_dir
    )

    # Optional bundle_output inputs omit cleanly when no upstream bundle exists.
    down_req_only = down_opt.model_copy(update={"inputs": down_opt.inputs[:2]})
    galaxy.outputs = {"result": (b"empty-opt\n", "tabular")}
    omitted_res = pub_v1.run_and_publish(down_req_only, panel="p-vivax")
    assert omitted_res.manifest.recipe.omitted_inputs == ["QC matrix"]

    # Publish v1, then v2 (different output bytes), then an unrelated panel_v2 bundle.
    galaxy.outputs = {"result": (b"v1\n", "csv")}
    b_v1 = pub_v1.run_and_publish(up_v1, panel="p-vivax")
    galaxy.outputs = {"result": (b"v2\n", "csv")}
    b_v2 = pub_v1.run_and_publish(up_v2, panel="p-vivax")
    pub_p2 = _panel_publisher(
        galaxy, bundles_dir, PanelRegistry([panel_v2]), assets_dir=assets_dir
    )
    galaxy.outputs = {"result": (b"v2-panel2\n", "csv")}
    pub_p2.run_and_publish(up_v2, panel="p-vivax")

    # Auto-resolution (upstream_bundles=None) selects newest matching-composition v2.
    galaxy.outputs = {"result": (b"out\n", "tabular")}
    galaxy.crate = _workflow_ro_crate_zip()
    auto_started = pub_v1.run(down_req_only, panel="p-vivax")
    assert auto_started.inputs["QC matrix"].upstream_bundle_id == (
        b_v2.manifest.bundle_id
    )
    auto_pub = pub_v1.publish(
        down_req_only, panel="p-vivax", invocation_id=auto_started.invocation_id
    )
    assert auto_pub.manifest.recipe.inputs["QC matrix"].upstream_bundle_id == (
        b_v2.manifest.bundle_id
    )

    # Passing --input or non-bundle_output --upstream-bundle fails cleanly.
    csv_local = tmp_path / "manual.csv"
    csv_local.write_bytes(b"a\n1\n")
    with pytest.raises(InputError, match="resolved from an upstream bundle"):
        pub_v1.run(down_req_only, panel="p-vivax", inputs={"QC matrix": str(csv_local)})
    with pytest.raises(InputError, match="not bundle_output inputs"):
        pub_v1.publish(
            down_req_only,
            panel="p-vivax",
            invocation_id=auto_started.invocation_id,
            upstream_bundles={"Not chained": b_v1.manifest.bundle_id},
        )

    # Missing upstream role on selected bundle raises InputError.
    with pytest.raises(InputError, match="has no missing-role output"):
        pub_v1.run(down_opt, panel="p-vivax")

    # Digest mismatch on upstream fetch fails run().
    b_v2_ds = b_v2.manifest.files[0].dataset_id
    orig_content = galaxy.datasets[b_v2_ds]["content"]
    galaxy.datasets[b_v2_ds]["content"] = b"corrupted\n"
    with pytest.raises(InputError, match="has digest"):
        pub_v1.run(down_req_only, panel="p-vivax")
    galaxy.datasets[b_v2_ds]["content"] = orig_content

    # Unmatched upstream digest or bad override on publish() fails cleanly.
    started2 = pub_v1.run(down_req_only, panel="p-vivax", force=True)
    inv_in_ds = next(
        ref["id"]
        for ref in galaxy.invocations[started2.invocation_id]["inputs"].values()
        if ref["label"] == "QC matrix"
    )
    galaxy.datasets[inv_in_ds]["content"] = b"tampered-input\n"
    with pytest.raises(InputError, match="doesn't match the qc-matrix output"):
        pub_v1.publish(
            down_req_only,
            panel="p-vivax",
            invocation_id=started2.invocation_id,
            force=True,
        )
    galaxy.datasets[inv_in_ds]["content"] = b"v2\n"
    with pytest.raises(InputError, match="isn't a matching-composition published"):
        pub_v1.publish(
            down_req_only,
            panel="p-vivax",
            invocation_id=started2.invocation_id,
            upstream_bundles={"QC matrix": "panel-qc-v1-p-vivax-0-0"},
            force=True,
        )

    # Corrupt upstream manifest in bundles_dir fails run() and publish().
    corrupt = bundles_dir / "panels" / "p-vivax" / "panel-qc-v1-p-vivax-bad.json"
    corrupt.write_text("{not-json", encoding="utf-8")
    with pytest.raises(InputError, match="can't inspect upstream bundles"):
        pub_v1.run(down_req_only, panel="p-vivax")
    with pytest.raises(InputError, match="can't inspect upstream bundles"):
        pub_v1.publish(
            down_req_only,
            panel="p-vivax",
            invocation_id=started2.invocation_id,
            force=True,
        )


# ---------- Collection & subject guards ----------


def test_panel_subject_and_collection_guards(tmp_path: Path):
    registry = ProducerRegistry.load()
    qc_prod = registry.get("comparative-panel-qc", 1)
    asm_prod = registry.get("read-coverage", 1)
    panel = _panel()
    panels = PanelRegistry([panel])
    galaxy = FakeGalaxy()
    pub = _panel_publisher(galaxy, tmp_path / "bundles", panels)
    prot = _make_proteome(tmp_path)

    # Wrong subject kind or unknown panel / unknown member accession.
    with pytest.raises(InputError, match="targets a comparative panel"):
        pub.run(qc_prod, accession=PVP01)
    with pytest.raises(InputError, match="works on an assembly, not a panel"):
        pub.run(asm_prod, panel="p-vivax")
    with pytest.raises(UnknownPanelError, match="isn't registered"):
        pub.run(qc_prod, panel="no-such-panel")
    pub_missing_asm = _panel_publisher(
        galaxy, tmp_path / "bundles", panels, assemblies=frozenset({PVP01})
    )
    with pytest.raises(UnknownAssembly, match=SALI):
        pub_missing_asm.run(
            qc_prod,
            panel="p-vivax",
            collections={"Annotated proteomes": [("PvP01", str(prot))]},
        )

    # Passing bound panel_assembly_fastas or unknown member label in subset fails.
    with pytest.raises(InputError, match="fetched from panel member assemblies"):
        pub.run(
            qc_prod,
            panel="p-vivax",
            collections={
                "Genome assemblies": [("PvP01", str(prot))],
                "Annotated proteomes": [("PvP01", str(prot))],
            },
        )
    with pytest.raises(InputError, match="not in panel p-vivax: UnknownStrain"):
        pub.run(
            qc_prod,
            panel="p-vivax",
            collections={"Annotated proteomes": [("UnknownStrain", str(prot))]},
        )
    assert galaxy.requests == []

    # Publish rejects nested collection or tampered element source URL in HDCA.
    runs_like(galaxy, qc_prod)
    started = pub.run(
        qc_prod,
        panel="p-vivax",
        collections={"Annotated proteomes": [("PvP01", str(prot))]},
    )
    inv = galaxy.invocations[started.invocation_id]
    [ga_hdca] = [
        r["id"] for r in inv["inputs"].values() if r["label"] == "Genome assemblies"
    ]
    col_id = galaxy.collections[ga_hdca]["collection_id"]
    first_el = galaxy.collection_contents[(ga_hdca, col_id)][0]
    galaxy.datasets[first_el["object"]["id"]]["sources"] = [
        {
            "extra_files_path": None,
            "source_uri": "https://example.org/wrong.fa",
            "transform": [],
        }
    ]
    with pytest.raises(InputError, match="should be 'PvP01' fetched from"):
        pub.publish(qc_prod, panel="p-vivax", invocation_id=started.invocation_id)

    galaxy.collection_contents[(ga_hdca, col_id)] = [
        {
            "element_identifier": "nested",
            "element_type": "dataset_collection",
            "object": {},
        }
    ]
    with pytest.raises(InputError, match="contains a nested collection"):
        pub.publish(qc_prod, panel="p-vivax", invocation_id=started.invocation_id)
    assert written(tmp_path / "bundles") == []
    assert galaxy.made_public == []


def test_scalar_int_and_false_bool_parameters_and_invocation_param_errors(
    tmp_path: Path,
):
    assets_dir = tmp_path / "assets"
    wf_file = _write_workflow(
        assets_dir,
        "params.gxwf.yml",
        {
            "Genome assemblies": {"type": "collection"},
            "threads": {"type": "int"},
            "dry_run": {"type": "boolean"},
        },
    )
    producer = Producer(
        id="panel-params",
        version=1,
        title="Scalar params",
        scope="panel",
        workflow=ProducerWorkflow(file=wf_file),
        inputs=[
            CollectionProducerInput(
                label="Genome assemblies",
                datatype="fasta",
                source="panel_assembly_fastas",
            ),
            ParameterProducerInput(label="threads", param_type="integer", value=4),
            ParameterProducerInput(label="dry_run", param_type="boolean", value=False),
        ],
        outputs=[
            ProducerOutput(
                label="result", role="out", filename="out.tsv", datatype="tabular"
            )
        ],
    )
    bundles_dir = tmp_path / "bundles"
    galaxy = FakeGalaxy()
    pub = _panel_publisher(
        galaxy, bundles_dir, PanelRegistry([_panel()]), assets_dir=assets_dir
    )
    galaxy.outputs = {"result": (b"ok\n", "tabular")}
    started = pub.run(producer, panel="p-vivax")
    assert galaxy.invoke_payloads[0]["inputs"]["threads"] == 4
    assert galaxy.invoke_payloads[0]["inputs"]["dry_run"] is False

    inv = galaxy.invocations[started.invocation_id]
    orig_params = dict(inv["input_step_parameters"])
    for bad_params, msg in [
        ({"0": "not-a-dict"}, "malformed input parameter"),
        (
            {
                "0": {"label": "threads", "parameter_value": 4},
                "1": {"label": "threads", "parameter_value": 4},
            },
            "duplicate input parameter label",
        ),
        (
            {"0": {"label": "threads", "parameter_value": 4}},
            "declares dry_run, threads",
        ),
        (
            {
                **orig_params,
                "9": {"label": "extra", "parameter_value": "x"},
            },
            "has input parameters dry_run, extra, threads",
        ),
        (
            {
                "0": {"label": "threads", "parameter_value": "4"},
                "1": {"label": "dry_run", "parameter_value": False},
            },
            "parameter threads is '4'",
        ),
        (
            {
                "0": {"label": "threads", "parameter_value": 4},
                "1": {"label": "dry_run", "parameter_value": 0},
            },
            "parameter dry_run is 0",
        ),
    ]:
        inv["input_step_parameters"] = bad_params
        with pytest.raises(InputError, match=msg):
            pub.publish(producer, panel="p-vivax", invocation_id=started.invocation_id)
    assert written(bundles_dir) == []
    assert galaxy.made_public == []

    inv["input_step_parameters"] = orig_params
    published = pub.publish(
        producer, panel="p-vivax", invocation_id=started.invocation_id
    )
    assert published.manifest.recipe.parameters == {"threads": 4, "dry_run": False}
    check_bundle(published.manifest, producer)


def test_publish_rejects_non_ok_or_wrong_datatype_input_datasets(tmp_path: Path):
    registry = ProducerRegistry.load()
    qc_prod = registry.get("comparative-panel-qc", 1)
    rc_prod = registry.get("read-coverage", 1)
    panel = _panel()
    panels = PanelRegistry([panel])
    galaxy = FakeGalaxy()
    runs_like(galaxy, qc_prod)
    pub = _panel_publisher(galaxy, tmp_path / "bundles", panels)
    prot = _make_proteome(tmp_path)

    started = pub.run(
        qc_prod,
        panel="p-vivax",
        collections={"Annotated proteomes": [("PvP01", str(prot))]},
    )
    inv = galaxy.invocations[started.invocation_id]
    [ap_hdca] = [
        r["id"] for r in inv["inputs"].values() if r["label"] == "Annotated proteomes"
    ]
    col_id = galaxy.collections[ap_hdca]["collection_id"]
    ap_ds_id = galaxy.collection_contents[(ap_hdca, col_id)][0]["object"]["id"]

    galaxy.datasets[ap_ds_id]["extension"] = "txt"
    with pytest.raises(InputError, match="has datatype 'txt', expected 'fasta'"):
        pub.publish(qc_prod, panel="p-vivax", invocation_id=started.invocation_id)

    galaxy.datasets[ap_ds_id]["extension"] = "fasta"
    galaxy.datasets[ap_ds_id]["state"] = "error"
    with pytest.raises(InputError, match="is in state 'error', not 'ok'"):
        pub.publish(qc_prod, panel="p-vivax", invocation_id=started.invocation_id)

    reads_path = tmp_path / "reads.fq"
    reads_path.write_bytes(b"@r1\nACGT\n+\nIIII\n")
    galaxy2 = FakeGalaxy()
    pub2 = _panel_publisher(
        galaxy2, tmp_path / "bundles2", panels, assemblies=frozenset({PVP01})
    )
    started_rc = pub2.run(rc_prod, PVP01, inputs={"reads": str(reads_path)})
    reads_ds_id = galaxy2.invocations[started_rc.invocation_id]["inputs"]["1"]["id"]

    galaxy2.datasets[reads_ds_id]["extension"] = "txt"
    with pytest.raises(InputError, match="has datatype 'txt', expected 'fastqsanger'"):
        pub2.publish(rc_prod, PVP01, started_rc.invocation_id)

    galaxy2.datasets[reads_ds_id]["extension"] = "fastqsanger"
    galaxy2.datasets[reads_ds_id]["state"] = "discarded"
    with pytest.raises(InputError, match="is in state 'discarded', not 'ok'"):
        pub2.publish(rc_prod, PVP01, started_rc.invocation_id)


# ---------- CLI tests (--panel, --collection, --upstream-bundle) ----------


def test_cli_panel_run_and_publish(monkeypatch, tmp_path: Path, capsys):
    registry = ProducerRegistry.load()
    qc_prod = registry.get("comparative-panel-qc", 1)
    panel = _panel()
    assets_dir = tmp_path / "assets"
    _write_panel_yaml(assets_dir, panel)
    (assets_dir / "workflows").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        ASSETS_DIR / qc_prod.workflow.file,
        assets_dir / qc_prod.workflow.file,
    )
    bundles_dir = tmp_path / "bundles"
    col_dir = tmp_path / "cols"
    col_dir.mkdir()
    prot = _make_proteome(col_dir)
    prot2 = col_dir / "sali.faa"
    prot2.write_bytes(b">sali\nMVLSPADKTNV\n")
    col_yaml = col_dir / "proteomes.yml"
    col_yaml.write_text(
        yaml.safe_dump(
            [
                {"identifier": "PvP01", "source": str(prot)},
                {"identifier": "Sal-I", "path": prot2.name},
            ]
        ),
        encoding="utf-8",
    )

    galaxy = FakeGalaxy()
    runs_like(galaxy, qc_prod)
    transport = httpx.MockTransport(galaxy.handler)

    monkeypatch.setenv("GALAXY_URL", GALAXY)
    monkeypatch.setenv("GALAXY_API_KEY", KEY)
    monkeypatch.setattr(publish_assets, "catalog_index", lambda: (PANEL_CATALOG, {}))
    monkeypatch.setattr(
        publish_assets,
        "GalaxyClient",
        lambda url, key: GalaxyClient(url, key, transport=transport),
    )
    monkeypatch.setattr(asset_publisher, "ASSETS_DIR", assets_dir)

    rc = publish_assets.main(
        [
            "run",
            "--producer",
            "comparative-panel-qc",
            "--version",
            "1",
            "--panel",
            "p-vivax",
            "--collection",
            f"Annotated proteomes={col_yaml}",
            "--bundles-dir",
            str(bundles_dir),
            "--poll-interval",
            "0",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "panel:      p-vivax (2 members)" in out
    first_bundles = sorted((bundles_dir / "panels" / "p-vivax").glob("*.json"))
    assert len(first_bundles) == 1

    # Rerunning without --force returns EXIT_ALREADY_PUBLISHED.
    rc_dup = publish_assets.main(
        [
            "run",
            "--producer",
            "comparative-panel-qc",
            "--version",
            "1",
            "--panel",
            "p-vivax",
            "--collection-item",
            f"Annotated proteomes:PvP01={prot}",
            "--collection-item",
            f"Annotated proteomes:Sal-I={prot2}",
            "--bundles-dir",
            str(bundles_dir),
            "--poll-interval",
            "0",
        ]
    )
    assert rc_dup == publish_assets.EXIT_ALREADY_PUBLISHED
    assert "pass --force" in capsys.readouterr().err

    # --force writes a new bundle beside the first.
    rc2 = publish_assets.main(
        [
            "run",
            "--producer",
            "comparative-panel-qc",
            "--version",
            "1",
            "--panel",
            "p-vivax",
            "--collection-item",
            f"Annotated proteomes:PvP01={prot}",
            "--collection-item",
            f"Annotated proteomes:Sal-I={prot2}",
            "--bundles-dir",
            str(bundles_dir),
            "--poll-interval",
            "0",
            "--force",
        ]
    )
    assert rc2 == 0
    forced_bundles = sorted((bundles_dir / "panels" / "p-vivax").glob("*.json"))
    assert len(forced_bundles) == 2

    # Exercise CLI `publish --panel` and `--upstream-bundle` together.
    wf_down = _write_workflow(
        assets_dir, "down_cli.gxwf.yml", {"QC matrix": {"type": "data"}}
    )
    down_prod = Producer(
        id="panel-downstream-cli",
        version=1,
        title="Downstream CLI",
        scope="panel",
        workflow=ProducerWorkflow(file=wf_down),
        inputs=[
            DatasetProducerInput(
                label="QC matrix",
                datatype="csv",
                source="bundle_output",
                upstream_producer="comparative-panel-qc",
                upstream_role="jaccard-matrix",
            )
        ],
        outputs=[
            ProducerOutput(
                label="result", role="out", filename="out.tsv", datatype="tabular"
            )
        ],
    )
    galaxy.outputs = {"result": (b"ok\n", "tabular")}
    galaxy.crate = _workflow_ro_crate_zip(wf_down)
    up_id = load_manifest(first_bundles[0]).bundle_id
    pub_direct = AssetPublisher(
        GalaxyClient(GALAXY, KEY, transport=transport),
        PANEL_CATALOG,
        bundles_dir=bundles_dir,
        assets_dir=assets_dir,
        poll_interval=0.0,
        gene_models={},
    )
    started_cli = pub_direct.run(
        down_prod, panel="p-vivax", upstream_bundles={"QC matrix": up_id}
    )

    class _FakeReg:
        def get(self, producer_id: str, version: int) -> Producer:
            assert (producer_id, version) == ("panel-downstream-cli", 1)
            return down_prod

    monkeypatch.setattr(publish_assets.ProducerRegistry, "load", lambda: _FakeReg())
    rc_pub = publish_assets.main(
        [
            "publish",
            "--producer",
            "panel-downstream-cli",
            "--version",
            "1",
            "--panel",
            "p-vivax",
            "--invocation",
            started_cli.invocation_id,
            "--upstream-bundle",
            f"QC matrix={up_id}",
            "--bundles-dir",
            str(bundles_dir),
            "--poll-interval",
            "0",
        ]
    )
    assert rc_pub == 0
    pub_out = capsys.readouterr().out
    assert "panel:      p-vivax (2 members)" in pub_out

    # Mixing --collection and --collection-item for the same label fails cleanly.
    rc_bad = publish_assets.main(
        [
            "run",
            "--producer",
            "comparative-panel-qc",
            "--version",
            "1",
            "--panel",
            "p-vivax",
            "--collection",
            f"Annotated proteomes={col_yaml}",
            "--collection-item",
            f"Annotated proteomes:PvP01={prot}",
            "--bundles-dir",
            str(bundles_dir),
        ]
    )
    assert rc_bad == publish_assets.EXIT_FAILED
    assert "both --collection and --collection-item" in capsys.readouterr().err

    # Passing both --assembly and --panel is rejected by argparse.
    with pytest.raises(SystemExit):
        publish_assets.build_parser().parse_args(
            [
                "run",
                "--producer",
                "comparative-panel-qc",
                "--version",
                "1",
                "--assembly",
                PVP01,
                "--panel",
                "p-vivax",
            ]
        )


def test_panel_registry_lazy_load_and_error_translation(tmp_path: Path):
    assets_dir = tmp_path / "assets"
    (assets_dir / "panels").mkdir(parents=True)
    (assets_dir / "panels" / "broken.yml").write_text(
        "id: Bad_Slug\n", encoding="utf-8"
    )
    pub = AssetPublisher(
        GalaxyClient(GALAXY, KEY, transport=httpx.MockTransport(FakeGalaxy().handler)),
        PANEL_CATALOG,
        bundles_dir=tmp_path / "bundles",
        assets_dir=assets_dir,
        gene_models={},
    )
    with pytest.raises(InputError, match="can't load panel registry"):
        pub._panel_registry()


def test_cli_panel_parsers_direct(tmp_path: Path):
    assert publish_assets.parse_upstream_bundles(["QC=bundle-1"]) == {"QC": "bundle-1"}
    with pytest.raises(ValueError, match="expected LABEL=BUNDLE_ID"):
        publish_assets.parse_upstream_bundles(["QC"])
    with pytest.raises(ValueError, match="given twice"):
        publish_assets.parse_upstream_bundles(["QC=b1", "QC=b2"])
    with pytest.raises(argparse.ArgumentTypeError, match="not a panel id"):
        publish_assets._slug("Invalid_Slug")

    for bad_col in (["bad"], ["A=1.yml", "A=2.yml"]):
        with pytest.raises(ValueError):
            publish_assets.parse_collections(bad_col, [])
    with pytest.raises(ValueError, match="expected LABEL:IDENTIFIER=PATH_OR_URL"):
        publish_assets.parse_collections([], ["bad"])

    for label, content in [
        ("missing", None),
        ("scalar", "just-a-string"),
        ("bad-map", "{123: a.faa}"),
        ("bad-list-elem", "- not-a-dict\n"),
        ("both", "- identifier: PvP01\n  source: a.faa\n  path: b.faa\n"),
    ]:
        col_path = tmp_path / f"{label}.yml"
        if content is not None:
            col_path.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError):
            publish_assets.parse_collections([f"Proteomes={col_path}"], [])


@pytest.mark.parametrize(
    "bad_url, secret",
    [
        ("https://user:SECRET@example.org/p.faa", "SECRET"),
        ("https://example.org/p.faa?token=SECRET", "SECRET"),
        ("https://example.org/p.faa#SECRET", "SECRET"),
    ],
)
def test_collection_element_url_credentials_and_redaction(
    tmp_path: Path, bad_url: str, secret: str
):
    registry = ProducerRegistry.load()
    qc_prod = registry.get("comparative-panel-qc", 1)
    galaxy = FakeGalaxy()
    runs_like(galaxy, qc_prod)
    pub = _panel_publisher(galaxy, tmp_path / "bundles", PanelRegistry([_panel()]))

    with pytest.raises(InputError, match="user name or password") as raised:
        pub.run(
            qc_prod,
            panel="p-vivax",
            collections={"Annotated proteomes": [("PvP01", bad_url)]},
        )
    assert secret not in str(raised.value)
    assert galaxy.requests == []

    for bad_ident in ("../PvP01", "PvP01/sub"):
        with pytest.raises(InputError, match="invalid collection element identifier"):
            pub.run(
                qc_prod,
                panel="p-vivax",
                collections={
                    "Annotated proteomes": [(bad_ident, "https://example.org/p.faa")]
                },
            )

    prot = _make_proteome(tmp_path)
    started = pub.run(
        qc_prod,
        panel="p-vivax",
        collections={"Annotated proteomes": [("PvP01", str(prot))]},
    )
    inv = galaxy.invocations[started.invocation_id]
    [ap_hdca] = [
        r["id"] for r in inv["inputs"].values() if r["label"] == "Annotated proteomes"
    ]
    col_id = galaxy.collections[ap_hdca]["collection_id"]
    ds_id = galaxy.collection_contents[(ap_hdca, col_id)][0]["object"]["id"]
    galaxy.datasets[ds_id]["sources"] = [
        {"extra_files_path": None, "source_uri": bad_url}
    ]
    with pytest.raises(InputError, match="source can't be recorded") as pub_raised:
        pub.publish(qc_prod, panel="p-vivax", invocation_id=started.invocation_id)
    assert secret not in str(pub_raised.value)

    galaxy.datasets[ds_id]["sources"] = [
        {"extra_files_path": None, "source_uri": "https://example.org/1.faa"},
        {"extra_files_path": None, "source_uri": "https://example.org/2.faa"},
    ]
    with pytest.raises(InputError, match="fetched from 2 places"):
        pub.publish(qc_prod, panel="p-vivax", invocation_id=started.invocation_id)


def test_collection_match_modes_optional_and_guard_edges(tmp_path: Path):
    assets_dir = tmp_path / "assets"
    wf_file = _write_workflow(
        assets_dir,
        "modes.gxwf.yml",
        {
            "Exact proteomes": {"type": "collection"},
            "Custom tracks": {"type": "collection"},
            "Opt proteomes": {"type": "collection"},
            "Opt notes": {"type": "data"},
        },
    )

    def _prod(match_mode: str = "exact", with_optionals: bool = False) -> Producer:
        inputs: list = [
            CollectionProducerInput(
                label="Exact proteomes",
                datatype="fasta",
                source="operator",
                match_panel_members=match_mode,  # type: ignore[arg-type]
            ),
            CollectionProducerInput(
                label="Custom tracks",
                datatype="fasta",
                source="operator",
                match_panel_members="none",
            ),
        ]
        if with_optionals:
            inputs += [
                CollectionProducerInput(
                    label="Opt proteomes",
                    datatype="fasta",
                    source="operator",
                    optional=True,
                ),
                DatasetProducerInput(
                    label="Opt notes", datatype="txt", source="operator", optional=True
                ),
            ]
        return Producer(
            id="panel-modes",
            version=1,
            title="Modes",
            scope="panel",
            workflow=ProducerWorkflow(file=wf_file),
            inputs=inputs,
            outputs=[
                ProducerOutput(
                    label="result", role="out", filename="out.tsv", datatype="tabular"
                )
            ],
        )

    panel = _panel()
    panels = PanelRegistry([panel])
    galaxy = FakeGalaxy()
    pub = _panel_publisher(galaxy, tmp_path / "bundles", panels, assets_dir=assets_dir)
    p1 = _make_proteome(tmp_path, "p1.faa")
    notes = tmp_path / "notes.txt"
    notes.write_bytes(b"ok\n")
    exact_prod = _prod("exact")

    with pytest.raises(InputError, match="pass --panel"):
        pub.run(exact_prod)
    with pytest.raises(InputError, match="declares no bundle_output inputs"):
        pub.run(
            exact_prod,
            panel="p-vivax",
            collections={
                "Exact proteomes": [("PvP01", str(p1)), ("Sal-I", str(p1))],
                "Custom tracks": [("Custom_1", str(p1))],
            },
            upstream_bundles={"Exact proteomes": "panel-qc-v1-p-vivax-0-0"},
        )
    for bad_cols, msg in [
        (
            {"Exact proteomes": [], "Custom tracks": [("Custom_1", str(p1))]},
            "at least one element",
        ),
        (
            {
                "Exact proteomes": [("PvP01", str(p1)), ("PvP01", str(p1))],
                "Custom tracks": [("Custom_1", str(p1))],
            },
            "duplicate collection element identifier",
        ),
        (
            {
                "Exact proteomes": [("Sal-I", str(p1)), ("PvP01", str(p1))],
                "Custom tracks": [("Custom_1", str(p1))],
            },
            "must match panel members",
        ),
        ({"Exact proteomes": [("PvP01", str(p1))]}, "missing Custom tracks"),
        (
            {
                "Exact proteomes": [("PvP01", str(p1)), ("Sal-I", str(p1))],
                "Custom tracks": [("Custom_1", str(p1))],
                "Extra col": [("Custom_1", str(p1))],
            },
            "unknown Extra col",
        ),
    ]:
        with pytest.raises(InputError, match=msg):
            pub.run(exact_prod, panel="p-vivax", collections=bad_cols)
    assert galaxy.requests == []

    # match_panel_members='exact' + 'none' + supplied optional dataset/collection.
    galaxy.outputs = {"result": (b"out\n", "tabular")}
    opt_prod = _prod("exact", with_optionals=True)
    res = pub.run_and_publish(
        opt_prod,
        panel="p-vivax",
        inputs={"Opt notes": str(notes)},
        collections={
            "Exact proteomes": [("PvP01", str(p1)), ("Sal-I", str(p1))],
            "Custom tracks": [("Custom_1", str(p1))],
            "Opt proteomes": [("Custom_2", str(p1))],
        },
    )
    assert res.manifest.recipe.omitted_inputs == []
    assert [
        el.identifier
        for el in res.manifest.recipe.collections["Custom tracks"].elements
    ] == ["Custom_1"]


def test_hdca_publish_error_edges_pagination_and_panel_locks(
    tmp_path: Path, monkeypatch
):
    registry = ProducerRegistry.load()
    qc_prod = registry.get("comparative-panel-qc", 1)
    bundles_dir = tmp_path / "bundles"
    panels = PanelRegistry([_panel()])
    galaxy = FakeGalaxy()
    runs_like(galaxy, qc_prod)
    pub = _panel_publisher(galaxy, bundles_dir, panels)
    prot = _make_proteome(tmp_path)

    # _create_list_collection multi-poll ('new' -> 'ok') and failed population.
    polls_created = 0
    created_ok: Dict[str, dict] = {}

    def col_handler(request: httpx.Request) -> httpx.Response:
        nonlocal polls_created
        resp = galaxy.handler(request)
        if (
            request.method == "POST"
            and request.url.path.endswith("/contents/dataset_collections")
            and resp.is_success
        ):
            polls_created += 1
            col_data = json.loads(resp.content)
            cid = col_data["id"]
            if polls_created == 1:
                created_ok[cid] = col_data
                galaxy.collections[cid] = [
                    {**col_data, "populated_state": "new"},
                    col_data,
                ]
            elif polls_created >= 3:
                galaxy.collections[cid] = {
                    **col_data,
                    "populated_state": "failed",
                    "populated_state_message": "broken",
                }
        return resp

    poll_pub = AssetPublisher(
        GalaxyClient(GALAXY, KEY, transport=httpx.MockTransport(col_handler)),
        PANEL_CATALOG,
        bundles_dir=bundles_dir,
        poll_interval=0.0,
        gene_models={},
        panels=panels,
    )
    started = poll_pub.run(
        qc_prod,
        panel="p-vivax",
        collections={
            "Annotated proteomes": [("PvP01", str(prot)), ("Sal-I", str(prot))]
        },
    )
    galaxy.collections.update(created_ok)
    with pytest.raises(DatasetError, match="failed to populate: broken"):
        poll_pub._create_list_collection(
            started.history_id,
            "bad-col",
            [("PvP01", next(iter(galaxy.datasets)))],
        )

    # Paginated HDCA input collection read across multiple COLLECTION_PAGE pages.
    monkeypatch.setattr(asset_publisher, "COLLECTION_PAGE", 1)
    first_pub = pub.publish(
        qc_prod, panel="p-vivax", invocation_id=started.invocation_id
    )
    assert (
        len(first_pub.manifest.recipe.collections["Annotated proteomes"].elements) == 2
    )

    # Panel AlreadyPublished (same recipe, same run with force=True, and locks).
    with pytest.raises(AlreadyPublished, match="--force"):
        pub.run(
            qc_prod,
            panel="p-vivax",
            collections={
                "Annotated proteomes": [("PvP01", str(prot)), ("Sal-I", str(prot))]
            },
        )
    with pytest.raises(AlreadyPublished, match="never published twice") as dup_run:
        pub.publish(
            qc_prod, panel="p-vivax", invocation_id=started.invocation_id, force=True
        )
    assert dup_run.value.same_run
    with pub._recipe_lock(
        qc_prod, "p-vivax", first_pub.manifest.recipe.recipe_hash, is_panel=True
    ):
        with pytest.raises(PublishInProgress):
            with pub._recipe_lock(
                qc_prod,
                "p-vivax",
                first_pub.manifest.recipe.recipe_hash,
                is_panel=True,
            ):
                pass

    # Forced second run: verify HDCA / invocation input error paths without publishing.
    started2 = pub.run(
        qc_prod,
        panel="p-vivax",
        collections={
            "Annotated proteomes": [("PvP01", str(prot)), ("Sal-I", str(prot))]
        },
        force=True,
    )
    inv = galaxy.invocations[started2.invocation_id]
    [ga_hdca] = [
        r["id"] for r in inv["inputs"].values() if r["label"] == "Genome assemblies"
    ]
    col_id = galaxy.collections[ga_hdca]["collection_id"]
    orig_col = dict(galaxy.collections[ga_hdca])
    orig_contents = list(galaxy.collection_contents[(ga_hdca, col_id)])
    published_before = list(galaxy.made_public)
    written_before = written(bundles_dir)

    # Non-ok populated_state, wrong collection_type, empty, missing ident/id, inline.
    galaxy.collections[ga_hdca] = {**orig_col, "populated_state": "new"}
    with pytest.raises(InputError, match="is not populated"):
        pub.publish(
            qc_prod, panel="p-vivax", invocation_id=started2.invocation_id, force=True
        )

    galaxy.collections[ga_hdca] = {**orig_col, "collection_type": "list:paired"}
    with pytest.raises(InputError, match="has collection_type 'list:paired'"):
        pub.publish(
            qc_prod, panel="p-vivax", invocation_id=started2.invocation_id, force=True
        )

    galaxy.collections[ga_hdca] = {
        "id": ga_hdca,
        "collection_type": "list",
        "populated_state": "ok",
        "elements": orig_contents,
    }
    # Inline elements work when collection_id is absent, rejecting swapped member order!
    galaxy.collections[ga_hdca]["elements"] = list(reversed(orig_contents))
    with pytest.raises(InputError, match="should be 'PvP01' fetched from"):
        pub.publish(
            qc_prod, panel="p-vivax", invocation_id=started2.invocation_id, force=True
        )

    galaxy.collections[ga_hdca]["elements"] = orig_contents[:1]
    with pytest.raises(InputError, match="has 1 element\\(s\\), but panel"):
        pub.publish(
            qc_prod, panel="p-vivax", invocation_id=started2.invocation_id, force=True
        )

    galaxy.collections[ga_hdca] = orig_col
    for bad_elements, msg in [
        ([], "is empty"),
        ([{"element_identifier": "", "object": {"id": "1"}}], "without an identifier"),
        ([{"element_identifier": "PvP01", "object": {}}], "has no HDA id"),
    ]:
        galaxy.collection_contents[(ga_hdca, col_id)] = bad_elements
        with pytest.raises(InputError, match=msg):
            pub.publish(
                qc_prod,
                panel="p-vivax",
                invocation_id=started2.invocation_id,
                force=True,
            )

    galaxy.collection_contents[(ga_hdca, col_id)] = orig_contents
    orig_inputs = dict(inv["inputs"])
    inv["inputs"]["0"]["src"] = "hda"
    with pytest.raises(InputError, match="not a collection"):
        pub.publish(
            qc_prod, panel="p-vivax", invocation_id=started2.invocation_id, force=True
        )
    inv["inputs"]["0"]["src"] = "hdca"
    inv["inputs"]["99"] = {"label": "Genome assemblies", "src": "hdca", "id": ga_hdca}
    with pytest.raises(InputError, match="takes exactly"):
        pub.publish(
            qc_prod, panel="p-vivax", invocation_id=started2.invocation_id, force=True
        )
    inv["inputs"] = orig_inputs

    assert galaxy.made_public == published_before
    assert written(bundles_dir) == written_before


def test_collection_yaml_redacts_parse_errors_and_rejects_duplicate_keys(
    tmp_path: Path,
):
    secret_yaml = tmp_path / "secret.yml"
    secret_yaml.write_text(
        'PvP01: "https://user:SECRET@example.org/p.faa?token=TOPSECRET\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="line 1") as raised:
        publish_assets.parse_collections([f"Annotated proteomes={secret_yaml}"], [])
    assert "SECRET" not in str(raised.value)
    assert "TOPSECRET" not in str(raised.value)

    dup_map_yaml = tmp_path / "dup-map.yml"
    dup_map_yaml.write_text("PvP01: a.faa\nPvP01: b.faa\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        publish_assets.parse_collections([f"Annotated proteomes={dup_map_yaml}"], [])

    dup_list_yaml = tmp_path / "dup-list.yml"
    dup_list_yaml.write_text(
        "- identifier: PvP01\n  identifier: Sal-I\n  source: a.faa\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate"):
        publish_assets.parse_collections([f"Annotated proteomes={dup_list_yaml}"], [])


def test_collection_yaml_path_resolution_empty_source_and_colon_label(
    tmp_path: Path, monkeypatch
):
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    col_dir = tmp_path / "inputs"
    col_dir.mkdir()
    prot = col_dir / "rel.faa"
    prot.write_bytes(b">p\nMK\n")
    rel_yaml = col_dir / "col.yml"
    rel_yaml.write_text(
        yaml.safe_dump(
            {
                "PvP01": "rel.faa",
                "Sal-I": "https://example.org/sali.faa",
            }
        ),
        encoding="utf-8",
    )
    parsed = publish_assets.parse_collections([f"Proteomes={rel_yaml}"], [])
    assert parsed["Proteomes"] == [
        ("PvP01", str(prot.resolve())),
        ("Sal-I", "https://example.org/sali.faa"),
    ]

    empty_source_yaml = col_dir / "empty-src.yml"
    empty_source_yaml.write_text(
        yaml.safe_dump([{"identifier": "PvP01", "source": "", "path": "rel.faa"}]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        publish_assets.parse_collections([f"Proteomes={empty_source_yaml}"], [])

    colon_parsed = publish_assets.parse_collections(
        [], ["Step 1: proteomes:PvP01=pvp01.faa"]
    )
    assert colon_parsed == {"Step 1: proteomes": [("PvP01", "pvp01.faa")]}


def test_publish_requires_invocation_id_without_calling_galaxy(tmp_path: Path):
    registry = ProducerRegistry.load()
    qc_prod = registry.get("comparative-panel-qc", 1)
    galaxy = FakeGalaxy()
    pub = _panel_publisher(galaxy, tmp_path / "bundles", PanelRegistry([_panel()]))

    with pytest.raises(InputError, match="invocation_id is required"):
        pub.publish(qc_prod, panel="p-vivax")
    with pytest.raises(InputError, match="invocation_id is required"):
        pub.publish(qc_prod, panel="p-vivax", invocation_id="")
    assert galaxy.requests == []


def test_check_run_request_validates_upstream_override_labels_without_bundles_dir(
    tmp_path: Path,
):
    assets_dir = tmp_path / "assets"
    wf_file = _write_workflow(
        assets_dir, "down.gxwf.yml", {"QC matrix": {"type": "data"}}
    )
    down_prod = Producer(
        id="panel-downstream",
        version=1,
        title="Downstream",
        scope="panel",
        workflow=ProducerWorkflow(file=wf_file),
        inputs=[
            DatasetProducerInput(
                label="QC matrix",
                datatype="csv",
                source="bundle_output",
                upstream_producer="panel-qc",
                upstream_role="qc-matrix",
            )
        ],
        outputs=[
            ProducerOutput(
                label="result", role="out", filename="out.tsv", datatype="tabular"
            )
        ],
    )
    panels = PanelRegistry([_panel()])
    with pytest.raises(
        InputError, match="not bundle_output inputs of panel-downstream"
    ):
        check_run_request(
            down_prod,
            PANEL_CATALOG,
            panel="p-vivax",
            panels=panels,
            gene_models={},
            upstream_bundles={"nonexistent": "panel-qc-v1-p-vivax-0-0"},
            bundles_dir=None,
        )


def test_match_upstream_bundle_uses_recorded_dataset_url_on_identical_outputs(
    tmp_path: Path,
):
    assets_dir = tmp_path / "assets"
    wf_up = _write_workflow(
        assets_dir, "up.gxwf.yml", {"Genome assemblies": {"type": "collection"}}
    )
    wf_down = _write_workflow(
        assets_dir, "down.gxwf.yml", {"QC matrix": {"type": "data"}}
    )
    up_prod = Producer(
        id="panel-qc",
        version=1,
        title="Upstream QC",
        scope="panel",
        workflow=ProducerWorkflow(file=wf_up),
        inputs=[
            CollectionProducerInput(
                label="Genome assemblies",
                datatype="fasta",
                source="panel_assembly_fastas",
            )
        ],
        outputs=[
            ProducerOutput(
                label="result", role="qc-matrix", filename="qc.csv", datatype="csv"
            )
        ],
    )
    down_prod = Producer(
        id="panel-down",
        version=1,
        title="Downstream",
        scope="panel",
        workflow=ProducerWorkflow(file=wf_down),
        inputs=[
            DatasetProducerInput(
                label="QC matrix",
                datatype="csv",
                source="bundle_output",
                upstream_producer="panel-qc",
                upstream_role="qc-matrix",
            )
        ],
        outputs=[
            ProducerOutput(
                label="result", role="out", filename="out.tsv", datatype="tabular"
            )
        ],
    )
    panels = PanelRegistry([_panel()])
    bundles_dir = tmp_path / "bundles"
    galaxy = FakeGalaxy()
    galaxy.outputs = {"result": (b"a,b\n1,2\n", "csv")}
    pub = _panel_publisher(galaxy, bundles_dir, panels, assets_dir=assets_dir)
    up1 = pub.run_and_publish(up_prod, panel="p-vivax")
    up2 = pub.run_and_publish(up_prod, panel="p-vivax", force=True)

    galaxy.outputs = {"result": (b"ok\n", "tabular")}
    galaxy.crate = _workflow_ro_crate_zip()
    started = pub.run(
        down_prod,
        panel="p-vivax",
        upstream_bundles={"QC matrix": up1.manifest.bundle_id},
    )
    with pytest.raises(InputError, match="conflicts with --upstream-bundle"):
        pub.publish(
            down_prod,
            panel="p-vivax",
            invocation_id=started.invocation_id,
            upstream_bundles={"QC matrix": up2.manifest.bundle_id},
        )
    published = pub.publish(
        down_prod,
        panel="p-vivax",
        invocation_id=started.invocation_id,
    )
    assert published.manifest.recipe.inputs["QC matrix"].upstream_bundle_id == (
        up1.manifest.bundle_id
    )
