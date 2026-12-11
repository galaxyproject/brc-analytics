"""Tests for PanelRegistry, schema_version 2 panel manifests, typed recipes,
and panel catalog/API routes."""

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import TypeAdapter, ValidationError

from app.api.v1 import assets as assets_api
from app.core.dependencies import get_asset_catalog
from app.models.assets import (
    BundleFile,
    BundleManifest,
    CollectionElementDigest,
    CollectionProducerInput,
    DatasetProducerInput,
    GalaxyRun,
    ManifestProducer,
    PanelDefinition,
    PanelMember,
    PanelSubject,
    ParameterProducerInput,
    Producer,
    ProducerInput,
    ProducerOutput,
    ProducerWorkflow,
    Recipe,
    RecipeCollectionInput,
    RecipeInput,
    Subject,
    bundle_id,
    membership_sha256,
    recipe_hash,
    run_hash,
)
from app.services import asset_catalog, asset_store
from app.services.asset_catalog import AssetCatalog
from app.services.asset_panels import PanelRegistry, UnknownPanel, load_panel
from app.services.asset_registry import (
    ProducerRegistry,
    RegistryError,
    check_bundle,
)
from app.services.asset_store import (
    load_manifest,
    manifest_path,
    manifests_for_producer,
    manifests_for_recipe,
    manifests_for_subject,
    recipe_lock_path,
    write_manifest,
)
from app.services.catalog_data import assembly_fasta_url
from tests.test_asset_catalog import make_manifest, make_registry, write_all
from tests.test_asset_models import GOLDEN_RECIPE_HASH, INPUTS

PREFIX = "/api/v1/assets"
PVP01 = "GCA_900093555.2"
SALI = "GCA_000002415.2"
PVW1 = "GCA_914969965.1"
BASE_URL = "https://usegalaxy.org"


def _panel_def(
    panel_id: str = "p-vivax",
    members: Optional[List[PanelMember]] = None,
    reference_assembly: Optional[str] = PVP01,
    rank: str = "species",
    taxon_id: str = "5855",
) -> PanelDefinition:
    return PanelDefinition(
        id=panel_id,
        title="Plasmodium vivax comparative panel",
        description="Curated P. vivax comparative panel.",
        rank=rank,
        taxon_id=taxon_id,
        reference_assembly=reference_assembly,
        members=members
        or [
            PanelMember(accession=PVP01, label="PvP01"),
            PanelMember(accession=SALI, label="Sal-I"),
        ],
        ucsc_hub_url="https://genome.ucsc.edu/hubspace/p-vivax/hub.txt",
    )


def _write_panel_yaml(assets_dir: Path, panel: PanelDefinition) -> Path:
    panels_dir = assets_dir / "panels"
    panels_dir.mkdir(parents=True, exist_ok=True)
    path = panels_dir / f"{panel.id}.yml"
    path.write_text(
        yaml.safe_dump(panel.model_dump(mode="json", exclude_none=True)),
        encoding="utf-8",
    )
    return path


def _qc_producer(version: int = 1) -> Producer:
    return Producer(
        id="comparative-panel-qc",
        version=version,
        title="Comparative panel QC",
        scope="panel",
        workflow=ProducerWorkflow(file="workflows/qc.gxwf.yml"),
        inputs=[
            CollectionProducerInput(
                label="Genome assemblies",
                datatype="fasta",
                source="panel_assembly_fastas",
            ),
            CollectionProducerInput(
                label="Annotated proteomes",
                datatype="fasta",
                source="operator",
                match_panel_members="subset",
            ),
            ParameterProducerInput(
                label="BUSCO lineage",
                param_type="string",
                value="eukaryota_odb10",
            ),
            DatasetProducerInput(
                label="Optional notes",
                datatype="tabular",
                source="operator",
                optional=True,
            ),
        ],
        outputs=[
            ProducerOutput(
                label="Jaccard similarity matrix CSV",
                role="jaccard-matrix",
                filename="jaccard.csv",
                datatype="csv",
            ),
        ],
    )


def _downstream_producer(version: int = 1) -> Producer:
    return Producer(
        id="panel-selection",
        version=version,
        title="Panel selection",
        scope="panel",
        workflow=ProducerWorkflow(file="workflows/sel.gxwf.yml"),
        inputs=[
            DatasetProducerInput(
                label="QC matrix",
                datatype="csv",
                source="bundle_output",
                upstream_producer="comparative-panel-qc",
                upstream_role="jaccard-matrix",
            ),
            ParameterProducerInput(
                label="bundle_id",
                source="panel_id",
                param_type="string",
            ),
            ParameterProducerInput(
                label="ref_name",
                source="panel_reference_label",
                param_type="string",
            ),
        ],
        outputs=[
            ProducerOutput(
                label="Selection summary",
                role="selection-table",
                filename="gene_selection.tsv",
                datatype="tabular",
            ),
        ],
    )


def _qc_bundle(
    panel: PanelDefinition,
    *,
    version: int = 1,
    invocation_id: str = "1" * 16,
    published_at: datetime = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc),
    output_sha: str = "d" * 64,
    omit_optional: bool = True,
    proteome_labels: Optional[List[str]] = None,
) -> BundleManifest:
    subject = Subject(panel=panel.to_subject())
    genome_elements = [
        CollectionElementDigest(
            identifier=m.label,
            sha256=f"{idx:064x}",
            size=1000 + idx,
            source=assembly_fasta_url(m.accession),
        )
        for idx, m in enumerate(panel.members, start=1)
    ]
    prot_labels = proteome_labels or [panel.members[0].label]
    prot_elements = [
        CollectionElementDigest(
            identifier=lbl,
            sha256=f"{100 + idx:064x}",
            size=500 + idx,
            source=f"{lbl}.faa",
        )
        for idx, lbl in enumerate(prot_labels, start=1)
    ]
    inputs: Dict[str, RecipeInput] = {}
    omitted: List[str] = []
    if omit_optional:
        omitted = ["Optional notes"]
    else:
        inputs["Optional notes"] = RecipeInput(
            sha256="e" * 64, size=42, source="notes.tsv"
        )
    collections = {
        "Genome assemblies": RecipeCollectionInput(elements=genome_elements),
        "Annotated proteomes": RecipeCollectionInput(elements=prot_elements),
    }
    parameters = {"BUSCO lineage": "eukaryota_odb10"}
    r_hash = recipe_hash(
        "comparative-panel-qc",
        version,
        inputs,
        collections=collections,
        parameters=parameters,
        omitted_inputs=omitted,
    )
    b_id = bundle_id(
        "comparative-panel-qc",
        version,
        panel.id,
        r_hash,
        run_hash(BASE_URL, invocation_id),
    )
    return BundleManifest(
        schema_version=2,
        bundle_id=b_id,
        published_at=published_at,
        producer=ManifestProducer(id="comparative-panel-qc", version=version),
        subject=subject,
        recipe=Recipe(
            inputs=inputs,
            collections=collections,
            parameters=parameters,
            omitted_inputs=omitted,
            recipe_hash=r_hash,
        ),
        galaxy=GalaxyRun(
            base_url=BASE_URL,
            invocation_id=invocation_id,
            history_id="2" * 16,
            workflow_id="3" * 16,
        ),
        files=[
            BundleFile(
                role="jaccard-matrix",
                filename="jaccard.csv",
                datatype="csv",
                dataset_id="4" * 16,
                url=f"{BASE_URL}/api/datasets/{'4' * 16}/display?to_ext=csv",
                size=256,
                sha256=output_sha,
            )
        ],
        ro_crate=BundleFile(
            role="ro-crate",
            filename="ro-crate.zip",
            datatype="zip",
            dataset_id="5" * 16,
            url=f"{BASE_URL}/api/datasets/{'5' * 16}/display?to_ext=zip",
            size=1024,
            sha256="f" * 64,
        ),
    )


def _downstream_bundle(
    panel: PanelDefinition,
    upstream: BundleManifest,
    *,
    invocation_id: str = "9" * 16,
    sha_override: Optional[str] = None,
    upstream_id_override: Optional[str] = None,
) -> BundleManifest:
    matrix = upstream.files[0]
    inputs = {
        "QC matrix": RecipeInput(
            sha256=sha_override or matrix.sha256,
            size=matrix.size,
            source=f"{BASE_URL}/api/datasets/{matrix.dataset_id}/display",
            upstream_bundle_id=upstream_id_override or upstream.bundle_id,
        )
    }
    parameters = {
        "bundle_id": panel.id,
        "ref_name": panel.to_subject().reference_label or "",
    }
    r_hash = recipe_hash("panel-selection", 1, inputs, parameters=parameters)
    b_id = bundle_id(
        "panel-selection",
        1,
        panel.id,
        r_hash,
        run_hash(BASE_URL, invocation_id),
    )
    return BundleManifest(
        schema_version=2,
        bundle_id=b_id,
        published_at=datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc),
        producer=ManifestProducer(id="panel-selection", version=1),
        subject=Subject(panel=panel.to_subject()),
        recipe=Recipe(inputs=inputs, parameters=parameters, recipe_hash=r_hash),
        galaxy=GalaxyRun(
            base_url=BASE_URL,
            invocation_id=invocation_id,
            history_id="6" * 16,
            workflow_id="7" * 16,
        ),
        files=[
            BundleFile(
                role="selection-table",
                filename="gene_selection.tsv",
                datatype="tabular",
                dataset_id="8" * 16,
                url=f"{BASE_URL}/api/datasets/{'8' * 16}/display?to_ext=tabular",
                size=512,
                sha256="a" * 64,
            )
        ],
        ro_crate=BundleFile(
            role="ro-crate",
            filename="ro-crate.zip",
            datatype="zip",
            dataset_id="b" * 16,
            url=f"{BASE_URL}/api/datasets/{'b' * 16}/display?to_ext=zip",
            size=1024,
            sha256="c" * 64,
        ),
    )


# ---------- Golden v1 compatibility & typed recipe_hash ----------


def test_legacy_recipe_hash_unchanged_with_empty_v2_fields():
    inputs = {k: RecipeInput(**v) for k, v in INPUTS.items()}
    assert (
        recipe_hash(
            "read-coverage",
            1,
            inputs,
            collections={},
            parameters={},
            omitted_inputs=[],
        )
        == GOLDEN_RECIPE_HASH
    )
    assert recipe_hash("read-coverage", 1, inputs) == GOLDEN_RECIPE_HASH

    # Non-hash fields (source, upstream_bundle_id) and omitted_inputs order/dups
    # do not change recipe_hash, while 0 / False / "0" stay distinct.
    with_meta = {
        k: RecipeInput(**v, upstream_bundle_id="up-1") for k, v in INPUTS.items()
    }
    assert recipe_hash("read-coverage", 1, with_meta) == GOLDEN_RECIPE_HASH
    el1 = CollectionElementDigest(
        identifier="A", sha256="1" * 64, size=10, source="a.fa"
    )
    el2 = CollectionElementDigest(
        identifier="A", sha256="1" * 64, size=10, source="other.fa"
    )
    assert recipe_hash(
        "p", 1, {}, collections={"c": RecipeCollectionInput(elements=[el1])}
    ) == recipe_hash(
        "p", 1, {}, collections={"c": RecipeCollectionInput(elements=[el2])}
    )
    assert recipe_hash("p", 1, {}, omitted_inputs=["b", "a", "a"]) == recipe_hash(
        "p", 1, {}, omitted_inputs=["a", "b"]
    )
    assert (
        len(
            {
                recipe_hash("p", 1, {}, parameters={"k": 0}),
                recipe_hash("p", 1, {}, parameters={"k": False}),
                recipe_hash("p", 1, {}, parameters={"k": "0"}),
            }
        )
        == 3
    )


def test_recipe_hash_distinguishes_element_order_labels_and_param_types():
    el_a = CollectionElementDigest(
        identifier="A", sha256="1" * 64, size=10, source="a.fa"
    )
    el_b = CollectionElementDigest(
        identifier="B", sha256="2" * 64, size=20, source="b.fa"
    )
    el_a_renamed = CollectionElementDigest(
        identifier="A2", sha256="1" * 64, size=10, source="a.fa"
    )
    h_ab = recipe_hash(
        "p", 1, {}, collections={"c": RecipeCollectionInput(elements=[el_a, el_b])}
    )
    h_ba = recipe_hash(
        "p", 1, {}, collections={"c": RecipeCollectionInput(elements=[el_b, el_a])}
    )
    h_renamed = recipe_hash(
        "p",
        1,
        {},
        collections={"c": RecipeCollectionInput(elements=[el_a_renamed, el_b])},
    )
    assert len({h_ab, h_ba, h_renamed}) == 3

    # "1", 1, and True must never hash identically.
    h_str = recipe_hash("p", 1, {}, parameters={"k": "1"})
    h_int = recipe_hash("p", 1, {}, parameters={"k": 1})
    h_bool = recipe_hash("p", 1, {}, parameters={"k": True})
    assert len({h_str, h_int, h_bool}) == 3

    # Omitted optional input affects the hash.
    h_no_omit = recipe_hash("p", 1, {})
    h_omit = recipe_hash("p", 1, {}, omitted_inputs=["opt"])
    assert h_no_omit != h_omit

    # Float parameters are rejected outright.
    with pytest.raises(ValueError, match="string, integer, or boolean"):
        recipe_hash("p", 1, {}, parameters={"k": 1.5})  # type: ignore[dict-item]


# ---------- PanelRegistry, PanelSubject, Subject, Producer validation ----------


def test_panel_registry_loads_and_validates(tmp_path: Path):
    # Missing panels/ directory loads an empty registry cleanly.
    assert len(PanelRegistry.load(tmp_path)) == 0

    panel = _panel_def()
    path = _write_panel_yaml(tmp_path, panel)
    reg = PanelRegistry.load(tmp_path)
    assert len(reg) == 1
    assert "p-vivax" in reg
    assert reg.get("p-vivax") == panel

    with pytest.raises(UnknownPanel):
        reg.get("missing-panel")

    # Filename mismatch rejected.
    bad_path = tmp_path / "panels" / "wrong-name.yml"
    bad_path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(RegistryError, match="must be named p-vivax.yml"):
        load_panel(bad_path)

    # Duplicate panel id rejected.
    with pytest.raises(RegistryError, match="registered twice"):
        PanelRegistry([panel, panel])


def test_load_panel_rejects_credentials_without_leaking_them(
    tmp_path: Path, caplog, monkeypatch
):
    panels_dir = tmp_path / "panels"
    panels_dir.mkdir()
    bad_yaml = panels_dir / "p-vivax.yml"
    bad_yaml.write_text(
        yaml.safe_dump(
            {
                "id": "p-vivax",
                "title": "Test panel",
                "members": [
                    {"accession": PVP01, "label": "PvP01"},
                    {"accession": SALI, "label": "Sal-I"},
                ],
                "ucsc_hub_url": "https://user:FAKEKEY@example.com/hub.txt",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(RegistryError) as exc_info:
        load_panel(bad_yaml)
    assert "FAKEKEY" not in str(exc_info.value)

    monkeypatch.setattr(asset_catalog, "ASSETS_DIR", tmp_path)
    with caplog.at_level(logging.ERROR, logger="app.services"):
        AssetCatalog.load(tmp_path / "bundles", registry=ProducerRegistry([]))
    assert "FAKEKEY" not in caplog.text


def test_catalog_load_uses_shipped_assets_and_preserves_assemblies_on_bad_panel(
    tmp_path: Path, monkeypatch
):
    # A custom bundles_dir must NOT read panels/ from bundles_dir.parent.
    bundles_dir = tmp_path / "custom" / "bundles"
    asm_manifest = make_manifest()
    write_all(bundles_dir, asm_manifest)
    bad_parent_panels = tmp_path / "custom" / "panels"
    bad_parent_panels.mkdir()
    (bad_parent_panels / "untrusted.yml").write_text(":::bad yaml", encoding="utf-8")
    catalog = AssetCatalog.load(bundles_dir, registry=make_registry(), strict=True)
    assert len(catalog) == 1
    assert catalog.bundle(asm_manifest.bundle_id) == asm_manifest

    # Invalid panel YAML under ASSETS_DIR preserves assemblies and valid panels.
    assets_dir = tmp_path / "assets"
    good_panel = _panel_def()
    _write_panel_yaml(assets_dir, good_panel)
    (assets_dir / "panels" / "broken.yml").write_text(":::bad yaml", encoding="utf-8")
    good_panel_bundle = _qc_bundle(good_panel)
    write_all(bundles_dir, good_panel_bundle)

    reg = ProducerRegistry([*make_registry().producers(), _qc_producer()])
    monkeypatch.setattr(asset_catalog, "ASSETS_DIR", assets_dir)
    with pytest.raises(RegistryError):
        AssetCatalog.load(bundles_dir, registry=reg, strict=True)
    non_strict = AssetCatalog.load(bundles_dir, registry=reg, strict=False)
    assert non_strict.bundle(asm_manifest.bundle_id) == asm_manifest
    assert non_strict.bundle(good_panel_bundle.bundle_id) == good_panel_bundle
    assert non_strict.panel_definition("p-vivax") == good_panel


def test_panel_and_subject_invariants():
    with pytest.raises(ValidationError):
        Subject()  # neither assembly nor panel
    with pytest.raises(ValidationError):
        Subject(assembly=PVP01, panel=_panel_def().to_subject())
    with pytest.raises(ValidationError):
        Subject(compared_to=SALI, panel=_panel_def().to_subject())

    # Duplicate accession or label, <2 members, or missing reference rejected.
    with pytest.raises(ValidationError):
        _panel_def(members=[PanelMember(accession=PVP01, label="PvP01")])
    with pytest.raises(ValidationError):
        _panel_def(
            members=[
                PanelMember(accession=PVP01, label="A"),
                PanelMember(accession=PVP01, label="B"),
            ]
        )
    with pytest.raises(ValidationError):
        _panel_def(
            members=[
                PanelMember(accession=PVP01, label="Same"),
                PanelMember(accession=SALI, label="Same"),
            ]
        )
    with pytest.raises(ValidationError):
        _panel_def(reference_assembly=PVW1)

    # Tampered membership_sha256 rejected.
    snap = _panel_def().to_subject()
    with pytest.raises(ValidationError, match="membership_sha256"):
        PanelSubject(**{**snap.model_dump(), "membership_sha256": "0" * 64})

    # Reordered members produce a different membership_sha256.
    m1 = PanelMember(accession=PVP01, label="PvP01")
    m2 = PanelMember(accession=SALI, label="Sal-I")
    assert membership_sha256([m1, m2]) != membership_sha256([m2, m1])


def test_schema_version_1_rejects_panel_and_v2_recipe_features():
    panel = _panel_def()
    bundle = _qc_bundle(panel)
    with pytest.raises(ValidationError, match="schema_version 2"):
        BundleManifest.model_validate({**bundle.model_dump(), "schema_version": 1})

    # Assembly bundle with parameters also requires schema_version 2.
    inp = {"reads": RecipeInput(sha256="a" * 64, size=10, source="r.fq")}
    params = {"flag": True}
    rh = recipe_hash("read-coverage", 1, inp, parameters=params)
    bid = bundle_id("read-coverage", 1, PVP01, rh, run_hash(BASE_URL, "1" * 16))
    with pytest.raises(ValidationError, match="schema_version 2"):
        BundleManifest(
            schema_version=1,
            bundle_id=bid,
            published_at=datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc),
            producer=ManifestProducer(id="read-coverage", version=1),
            subject=Subject(assembly=PVP01),
            recipe=Recipe(inputs=inp, parameters=params, recipe_hash=rh),
            galaxy=GalaxyRun(
                base_url=BASE_URL,
                invocation_id="1" * 16,
                history_id="2" * 16,
                workflow_id="3" * 16,
            ),
            files=[
                BundleFile(
                    role="cov",
                    filename="cov.bw",
                    datatype="bigwig",
                    dataset_id="4" * 16,
                    url=f"{BASE_URL}/api/datasets/{'4' * 16}/display",
                    size=10,
                    sha256="b" * 64,
                )
            ],
            ro_crate=BundleFile(
                role="ro-crate",
                filename="ro-crate.zip",
                datatype="zip",
                dataset_id="5" * 16,
                url=f"{BASE_URL}/api/datasets/{'5' * 16}/display",
                size=10,
                sha256="c" * 64,
            ),
        )


def test_producer_input_validation_guards():
    adapter: TypeAdapter[ProducerInput] = TypeAdapter(ProducerInput)

    # Legacy producer YAML omitting kind defaults to DatasetProducerInput.
    legacy = adapter.validate_python({"label": "reads", "datatype": "fastqsanger"})
    assert isinstance(legacy, DatasetProducerInput)
    assert legacy.kind == "dataset"

    # Collection defaults collection_type to "list" cleanly without mutation.
    col = adapter.validate_python(
        {"label": "genomes", "kind": "collection", "datatype": "fasta"}
    )
    assert isinstance(col, CollectionProducerInput)
    assert col.collection_type == "list"

    # Unknown kind rejected cleanly.
    with pytest.raises(ValidationError):
        adapter.validate_python({"label": "x", "kind": "mystery", "datatype": "txt"})

    # Bool-as-int parameter rejected.
    with pytest.raises(ValidationError, match="integer, not boolean"):
        ParameterProducerInput(label="n", param_type="integer", value=True)
    # Float-as-bool parameter rejected in both ParameterProducerInput and Recipe.
    for bad_float in (1.0, 0.0, 1.5):
        with pytest.raises(ValidationError):
            ParameterProducerInput(
                label="b",
                param_type="boolean",
                value=bad_float,  # type: ignore[arg-type]
            )
        with pytest.raises(ValidationError):
            Recipe.model_validate(
                {
                    "inputs": {
                        "a": {
                            "sha256": "a" * 64,
                            "size": 10,
                            "source": "a.fa",
                        }
                    },
                    "parameters": {"b": bad_float},
                    "recipe_hash": "a" * 64,
                }
            )
        with pytest.raises(ValidationError):
            Recipe.model_validate_json(
                f'{{"inputs": {{"a": {{"sha256": "{"a" * 64}", "size": 10, '
                f'"source": "a.fa"}}}}, "parameters": {{"b": {bad_float}}}, '
                f'"recipe_hash": "{"a" * 64}"}}'
            )
    # panel_assembly_fastas cannot also set match_panel_members.
    with pytest.raises(ValidationError, match="match_panel_members"):
        CollectionProducerInput(
            label="g",
            datatype="fasta",
            source="panel_assembly_fastas",
            match_panel_members="subset",
        )
    # Cross-kind fields (datatype / optional on parameter) rejected via extra="forbid".
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        adapter.validate_python(
            {
                "label": "s",
                "kind": "parameter",
                "datatype": "txt",
                "param_type": "string",
                "value": "x",
            }
        )
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        adapter.validate_python(
            {
                "label": "s",
                "kind": "parameter",
                "param_type": "string",
                "value": "x",
                "optional": True,
            }
        )
    # bundle_output without upstream_producer/role rejected.
    with pytest.raises(ValidationError, match="upstream_producer"):
        DatasetProducerInput(label="d", datatype="tsv", source="bundle_output")
    # Assembly producer cannot use panel_assembly_fastas.
    with pytest.raises(ValidationError, match="cannot use panel binding"):
        Producer(
            id="bad",
            version=1,
            title="Bad",
            scope="assembly",
            workflow=ProducerWorkflow(file="workflows/x.gxwf.yml"),
            inputs=[
                CollectionProducerInput(
                    label="g",
                    datatype="fasta",
                    source="panel_assembly_fastas",
                )
            ],
            outputs=[
                ProducerOutput(
                    label="o", role="o", filename="o.tsv", datatype="tabular"
                )
            ],
        )
    # Panel producer cannot use assembly_fasta.
    with pytest.raises(ValidationError, match="cannot use assembly source"):
        Producer(
            id="bad",
            version=1,
            title="Bad",
            scope="panel",
            workflow=ProducerWorkflow(file="workflows/x.gxwf.yml"),
            inputs=[
                DatasetProducerInput(
                    label="g", datatype="fasta", source="assembly_fasta"
                )
            ],
            outputs=[
                ProducerOutput(
                    label="o", role="o", filename="o.tsv", datatype="tabular"
                )
            ],
        )


# ---------- Store, check_bundle, AssetCatalog, composition drift, chains ----------


def test_manifest_serialization_byte_identity_and_subject_options(tmp_path: Path):
    # Subject serializer must honor exclude_none and mode="json".
    assert Subject(assembly=PVP01).model_dump(exclude_none=True) == {"assembly": PVP01}

    # Pilot schema_version 1 manifests survive write_manifest byte-for-byte.
    pilot_dir = Path(__file__).parent / "data" / "assets" / "bundles"
    for src in sorted(pilot_dir.rglob("*.json")):
        loaded = load_manifest(src)
        dest = manifest_path(tmp_path / "pilot", loaded)
        write_manifest(loaded, dest)
        assert dest.read_bytes() == src.read_bytes()

    # Pydantic JSON formatting (literal UTF-8 and exponent floats) is preserved.
    sample = load_manifest(next(pilot_dir.rglob("*.json")))
    v1_props = sample.model_copy(update={"properties": {"note": "café", "pval": 1e-7}})
    v1_path = manifest_path(tmp_path / "props", v1_props)
    write_manifest(v1_props, v1_path)
    text = v1_path.read_text(encoding="utf-8")
    assert '"note": "café"' in text
    assert '"pval": 1e-7' in text
    assert '"panel"' not in text and '"collections"' not in text

    # v2 panel manifest omits assembly/compared_to and empty v2 fields on disk.
    panel = _panel_def()
    qc = _qc_bundle(panel)
    sel = _downstream_bundle(panel, qc)
    sel_path = manifest_path(tmp_path / "v2", sel)
    write_manifest(sel, sel_path)
    raw = sel_path.read_text(encoding="utf-8")
    assert '"assembly"' not in raw
    assert '"compared_to"' not in raw
    assert '"collections"' not in raw
    assert '"omitted_inputs"' not in raw
    assert manifests_for_recipe(
        tmp_path / "v2",
        "panel-selection",
        1,
        "",
        sel.recipe.recipe_hash,
        subject=sel.subject,
    ) == [sel_path]


def test_panel_store_and_check_bundle(tmp_path: Path):
    panel = _panel_def()
    producer = _qc_producer()
    manifest = _qc_bundle(panel)
    check_bundle(manifest, producer)

    out = manifest_path(tmp_path, manifest)
    assert out == tmp_path / "panels" / "p-vivax" / f"{manifest.bundle_id}.json"
    write_manifest(manifest, out)
    assert load_manifest(out) == manifest

    # Overwriting an existing manifest raises FileExistsError.
    with pytest.raises(FileExistsError):
        write_manifest(manifest, out)

    # Lock path and recipe lookup stay under panels/<panel_id>.
    lock = recipe_lock_path(
        tmp_path,
        "comparative-panel-qc",
        1,
        "p-vivax",
        manifest.recipe.recipe_hash,
        is_panel=True,
    )
    assert lock.parent == tmp_path / "panels" / "p-vivax"
    assert manifests_for_recipe(
        tmp_path,
        "comparative-panel-qc",
        1,
        "p-vivax",
        manifest.recipe.recipe_hash,
        is_panel=True,
    ) == [out]
    assert manifests_for_subject(
        tmp_path, "comparative-panel-qc", 1, manifest.subject
    ) == [manifest]

    # Wrong subset label fails check_bundle.
    bad_prot = _qc_bundle(panel, proteome_labels=["UNKNOWN_STRAIN"])
    with pytest.raises(RegistryError, match="not in panel p-vivax"):
        check_bundle(bad_prot, producer)

    # Both unknown labels and declared non-optional inputs in omitted_inputs fail.
    non_optional_cols = {
        k: v for k, v in manifest.recipe.collections.items() if k != "Genome assemblies"
    }
    for cols, bad_omitted in [
        (manifest.recipe.collections, ["Not an input"]),
        (non_optional_cols, ["Genome assemblies"]),
    ]:
        bad_recipe_hash = recipe_hash(
            "comparative-panel-qc",
            1,
            {},
            collections=cols,
            parameters=manifest.recipe.parameters,
            omitted_inputs=bad_omitted,
        )
        bad_manifest = manifest.model_copy(
            update={
                "bundle_id": bundle_id(
                    "comparative-panel-qc",
                    1,
                    panel.id,
                    bad_recipe_hash,
                    run_hash(BASE_URL, manifest.galaxy.invocation_id),
                ),
                "recipe": Recipe(
                    inputs={},
                    collections=cols,
                    parameters=manifest.recipe.parameters,
                    omitted_inputs=bad_omitted,
                    recipe_hash=bad_recipe_hash,
                ),
            }
        )
        with pytest.raises(RegistryError, match="omitted_inputs"):
            check_bundle(bad_manifest, producer)


def test_manifests_for_producer_filters_and_tie_breaks(tmp_path: Path, monkeypatch):
    panel_v1 = _panel_def()
    panel_v2 = _panel_def(
        members=[
            PanelMember(accession=PVP01, label="PvP01"),
            PanelMember(accession=SALI, label="Sal-I"),
            PanelMember(accession=PVW1, label="PvW1"),
        ]
    )
    same_ts = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    m_inv1 = _qc_bundle(panel_v1, invocation_id="1" * 16).model_copy(
        update={"published_at": same_ts}
    )
    m_inv2 = _qc_bundle(panel_v1, invocation_id="2" * 16).model_copy(
        update={"published_at": same_ts}
    )
    first, second = sorted([m_inv1, m_inv2], key=lambda m: m.bundle_id)
    v2_manifest = _qc_bundle(panel_v1, version=2).model_copy(
        update={"published_at": datetime(2026, 12, 9, 0, tzinfo=timezone.utc)}
    )
    other_comp = _qc_bundle(panel_v2)
    other_prod_panel = first.model_copy(
        update={
            "bundle_id": bundle_id(
                "comparative-panel-qc-extra",
                1,
                panel_v1.id,
                first.recipe.recipe_hash,
                run_hash(BASE_URL, "3" * 16),
            ),
            "producer": ManifestProducer(id="comparative-panel-qc-extra", version=1),
        }
    )

    for m in (first, second, v2_manifest, other_comp, other_prod_panel):
        write_manifest(m, manifest_path(tmp_path, m))

    # Equal timestamps must tie-break by bundle_id even if scandir order flips.
    orig_named = asset_store._named
    monkeypatch.setattr(
        asset_store,
        "_named",
        lambda directory, prefix: list(reversed(orig_named(directory, prefix))),
    )
    found = manifests_for_producer(tmp_path, "comparative-panel-qc", first.subject)
    assert [m.bundle_id for m in found] == [
        first.bundle_id,
        second.bundle_id,
        v2_manifest.bundle_id,
    ]
    # Assembly subject only matches exact same assembly vs comparison subject.
    asm_v1 = make_manifest(PVP01, 1, same_ts.isoformat(), producer_id="read-coverage")
    cmp_v1 = make_manifest(
        PVP01, 1, same_ts.isoformat(), producer_id="read-coverage", compared_to=SALI
    )
    write_manifest(asm_v1, manifest_path(tmp_path, asm_v1))
    write_manifest(cmp_v1, manifest_path(tmp_path, cmp_v1))
    assert manifests_for_producer(
        tmp_path, "read-coverage", Subject(assembly=PVP01)
    ) == [asm_v1]
    assert manifests_for_producer(
        tmp_path, "read-coverage", Subject(assembly=PVP01, compared_to=SALI)
    ) == [cmp_v1]


def test_catalog_panel_drift_and_upstream_chain_validation(tmp_path: Path):
    panel_v1 = _panel_def()
    # Panel YAML later evolves to 3 strains (adds PVW1).
    panel_v2 = _panel_def(
        members=[
            PanelMember(accession=PVP01, label="PvP01"),
            PanelMember(accession=SALI, label="Sal-I"),
            PanelMember(accession=PVW1, label="PvW1"),
        ]
    )
    _write_panel_yaml(tmp_path, panel_v2)

    bundles_dir = tmp_path / "bundles"
    qc_v1 = _qc_bundle(panel_v1, invocation_id="1" * 16)
    sel_v1 = _downstream_bundle(panel_v1, qc_v1, invocation_id="2" * 16)
    qc_v2 = _qc_bundle(
        panel_v2,
        invocation_id="3" * 16,
        published_at=datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc),
    )

    for m in (qc_v1, sel_v1, qc_v2):
        write_manifest(m, manifest_path(bundles_dir, m))

    registry = ProducerRegistry([_qc_producer(), _downstream_producer()])
    panels = PanelRegistry.load(tmp_path)

    # Strict load succeeds even though qc_v1/sel_v1 predate the 3-strain YAML!
    catalog = AssetCatalog.load(
        bundles_dir, registry=registry, panels=panels, strict=True
    )
    assert len(catalog) == 3
    assert catalog.is_current_composition(qc_v2) is True
    assert catalog.is_current_composition(qc_v1) is False
    assert catalog.is_current_composition(sel_v1) is False
    assert catalog.assembly_panels(PVP01) == ["p-vivax"]
    assert catalog.assembly_panels(PVW1) == ["p-vivax"]

    # Mixed-composition downstream chain (panel_v2 referencing panel_v1 upstream) fails!
    bad_mixed = _downstream_bundle(panel_v2, qc_v1, invocation_id="4" * 16)
    write_manifest(bad_mixed, manifest_path(bundles_dir, bad_mixed))
    with pytest.raises(RegistryError, match="mixed-composition chain"):
        AssetCatalog.load(bundles_dir, registry=registry, panels=panels, strict=True)

    # Non-strict skips only the bad downstream bundle.
    non_strict = AssetCatalog.load(
        bundles_dir, registry=registry, panels=panels, strict=False
    )
    assert len(non_strict) == 3
    assert non_strict.bundle(bad_mixed.bundle_id) is None

    # Sha256 mismatch against upstream bundle also rejected.
    manifest_path(bundles_dir, bad_mixed).unlink()
    bad_sha = _downstream_bundle(
        panel_v1, qc_v1, invocation_id="5" * 16, sha_override="0" * 64
    )
    write_manifest(bad_sha, manifest_path(bundles_dir, bad_sha))
    with pytest.raises(RegistryError, match="doesn't match upstream"):
        AssetCatalog.load(bundles_dir, registry=registry, panels=panels, strict=True)

    # Size mismatch against upstream bundle (even with matching sha256) is rejected.
    manifest_path(bundles_dir, bad_sha).unlink()
    bad_size = _downstream_bundle(panel_v1, qc_v1, invocation_id="6" * 16)
    bad_inp = bad_size.recipe.inputs["QC matrix"].model_copy(update={"size": 99999})
    bad_inputs = {"QC matrix": bad_inp}
    bad_hash = recipe_hash(
        "panel-selection",
        1,
        bad_inputs,
        parameters=bad_size.recipe.parameters,
    )
    bad_size = bad_size.model_copy(
        update={
            "bundle_id": bundle_id(
                "panel-selection",
                1,
                panel_v1.id,
                bad_hash,
                run_hash(BASE_URL, bad_size.galaxy.invocation_id),
            ),
            "recipe": bad_size.recipe.model_copy(
                update={"inputs": bad_inputs, "recipe_hash": bad_hash}
            ),
        }
    )
    write_manifest(bad_size, manifest_path(bundles_dir, bad_size))
    with pytest.raises(RegistryError, match="doesn't match upstream"):
        AssetCatalog.load(bundles_dir, registry=registry, panels=panels, strict=True)
    manifest_path(bundles_dir, bad_size).unlink()

    # UnknownPanel rejected in strict mode and skipped in non-strict mode.
    empty_panels = PanelRegistry([])
    with pytest.raises(RegistryError, match="no panel p-vivax"):
        AssetCatalog.load(
            bundles_dir, registry=registry, panels=empty_panels, strict=True
        )
    assert (
        len(
            AssetCatalog.load(
                bundles_dir, registry=registry, panels=empty_panels, strict=False
            )
        )
        == 0
    )

    # Fixed-point transitive drop: A (bad) -> B -> C drops both B and C.
    third_prod = Producer(
        id="panel-hub",
        version=1,
        title="Panel hub",
        scope="panel",
        workflow=ProducerWorkflow(file="workflows/hub.gxwf.yml"),
        inputs=[
            DatasetProducerInput(
                label="Selection table",
                datatype="tabular",
                source="bundle_output",
                upstream_producer="panel-selection",
                upstream_role="selection-table",
            )
        ],
        outputs=[
            ProducerOutput(label="Hub", role="hub", filename="hub.txt", datatype="txt")
        ],
    )
    sel_file = sel_v1.files[0]
    hub_inputs = {
        "Selection table": RecipeInput(
            sha256=sel_file.sha256,
            size=sel_file.size,
            source=f"{BASE_URL}/api/datasets/{sel_file.dataset_id}/display",
            upstream_bundle_id=sel_v1.bundle_id,
        )
    }
    hub_hash = recipe_hash("panel-hub", 1, hub_inputs)
    hub_v1 = BundleManifest(
        schema_version=2,
        bundle_id=bundle_id(
            "panel-hub", 1, panel_v1.id, hub_hash, run_hash(BASE_URL, "7" * 16)
        ),
        published_at=datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc),
        producer=ManifestProducer(id="panel-hub", version=1),
        subject=Subject(panel=panel_v1.to_subject()),
        recipe=Recipe(inputs=hub_inputs, recipe_hash=hub_hash),
        galaxy=GalaxyRun(
            base_url=BASE_URL,
            invocation_id="7" * 16,
            history_id="8" * 16,
            workflow_id="9" * 16,
        ),
        files=[
            BundleFile(
                role="hub",
                filename="hub.txt",
                datatype="txt",
                dataset_id="c" * 16,
                url=f"{BASE_URL}/api/datasets/{'c' * 16}/display",
                size=10,
                sha256="e" * 64,
            )
        ],
        ro_crate=BundleFile(
            role="ro-crate",
            filename="ro-crate.zip",
            datatype="zip",
            dataset_id="d" * 16,
            url=f"{BASE_URL}/api/datasets/{'d' * 16}/display",
            size=10,
            sha256="f" * 64,
        ),
    )
    write_manifest(hub_v1, manifest_path(bundles_dir, hub_v1))
    # Delete upstream qc_v1 so sel_v1 drops on pass 1 and hub_v1 drops on pass 2.
    manifest_path(bundles_dir, qc_v1).unlink()
    reg3 = ProducerRegistry([_qc_producer(), _downstream_producer(), third_prod])
    transitive = AssetCatalog.load(
        bundles_dir, registry=reg3, panels=panels, strict=False
    )
    assert list(transitive._bundles) == [qc_v2.bundle_id]


# ---------- Panel API and resolver routes ----------


def test_panel_api_and_resolver_routes():
    panel_v1 = _panel_def()
    panel_v2 = _panel_def(
        members=[
            PanelMember(accession=PVP01, label="PvP01"),
            PanelMember(accession=SALI, label="Sal-I"),
            PanelMember(accession=PVW1, label="PvW1"),
        ]
    )
    qc_v1 = _qc_bundle(panel_v1, version=1, invocation_id="1" * 16)
    qc_v2 = _qc_bundle(
        panel_v2,
        version=2,
        invocation_id="2" * 16,
        published_at=datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc),
    )
    catalog = AssetCatalog([qc_v1, qc_v2], panels=PanelRegistry([panel_v2]))

    app = FastAPI()
    app.include_router(assets_api.router, prefix=PREFIX)
    app.dependency_overrides[get_asset_catalog] = lambda: catalog
    client = TestClient(app)

    # List panels and filter by member assembly.
    resp = client.get(f"{PREFIX}/panels")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["panels"]) == 1
    assert body["panels"][0]["panel_id"] == "p-vivax"
    assert body["panels"][0]["member_count"] == 3
    assert body["panels"][0]["producers"][0]["latest"] == qc_v2.bundle_id
    assert body["panels"][0]["producers"][0]["is_current_composition"] is True

    by_asm = client.get(f"{PREFIX}/panels", params={"assembly": PVW1})
    assert by_asm.status_code == 200
    assert [p["panel_id"] for p in by_asm.json()["panels"]] == ["p-vivax"]

    # Invalid assembly query param returns 404.
    assert client.get(f"{PREFIX}/panels", params={"assembly": "bad"}).status_code == 404

    # Assembly assets endpoint does NOT leak panel bundles into producers.
    asm_resp = client.get(f"{PREFIX}/assemblies/{PVP01}")
    assert asm_resp.status_code == 200
    assert asm_resp.json()["producers"] == []

    # Panel detail shows both versions with accurate is_current_composition flags.
    detail = client.get(f"{PREFIX}/panels/p-vivax")
    assert detail.status_code == 200
    d_body = detail.json()
    assert d_body["title"] == "Plasmodium vivax comparative panel"
    bundles = d_body["producers"][0]["bundles"]
    assert [b["bundle_id"] for b in bundles] == [qc_v2.bundle_id, qc_v1.bundle_id]
    assert [b["is_current_composition"] for b in bundles] == [True, False]
    assert "assembly" not in bundles[0]["subject"]
    assert bundles[0]["subject"]["panel"]["panel_id"] == "p-vivax"

    assert client.get(f"{PREFIX}/panels/no-such-panel").status_code == 404
    assert client.get(f"{PREFIX}/panels/INVALID_SLUG").status_code == 404

    # Panel file resolvers (GET & HEAD, latest + version + bundle_id).
    for method in ("GET", "HEAD"):
        r_latest = client.request(
            method,
            f"{PREFIX}/files/panels/p-vivax/comparative-panel-qc/latest/jaccard.csv",
            follow_redirects=False,
        )
        assert r_latest.status_code == 302
        assert r_latest.headers["location"] == qc_v2.files[0].url
        assert r_latest.headers["cache-control"] == "public, max-age=300"

        r_v1 = client.request(
            method,
            f"{PREFIX}/files/panels/p-vivax/comparative-panel-qc/v1/jaccard.csv",
            follow_redirects=False,
        )
        assert r_v1.status_code == 302
        assert r_v1.headers["location"] == qc_v1.files[0].url
        assert r_v1.headers["cache-control"] == "public, max-age=3600"

        r_bundle = client.request(
            method,
            f"{PREFIX}/files/bundles/{qc_v1.bundle_id}/jaccard.csv",
            follow_redirects=False,
        )
        assert r_bundle.status_code == 302
        assert r_bundle.headers["location"] == qc_v1.files[0].url


def test_model_and_panel_registry_edge_cases(tmp_path: Path):
    # Producer without dataset or collection inputs rejected; empty Recipe rejected.
    with pytest.raises(ValidationError, match="dataset or collection"):
        Producer(
            id="param-only",
            version=1,
            title="Param only",
            scope="panel",
            workflow=ProducerWorkflow(file="workflows/x.gxwf.yml"),
            inputs=[ParameterProducerInput(label="p", param_type="string", value="x")],
            outputs=[
                ProducerOutput(
                    label="o", role="o", filename="o.tsv", datatype="tabular"
                )
            ],
        )
    with pytest.raises(ValidationError, match="at least one dataset or collection"):
        Recipe(parameters={"p": "x"}, recipe_hash="a" * 64)
    # Duplicate label across disjoint Recipe fields rejected.
    with pytest.raises(ValidationError, match="recipe input labels"):
        Recipe(
            inputs={"x": RecipeInput(sha256="a" * 64, size=1, source="x.fa")},
            parameters={"x": "v"},
            recipe_hash="a" * 64,
        )
    # Parameter string hygiene (_check_clean_string) applies.
    with pytest.raises(ValidationError, match="HTML characters"):
        ParameterProducerInput(label="p", param_type="string", value="<bad>")

    # PanelRegistry.panels() sorts by id; load_panel rejects bad UTF-8 and YAML.
    _write_panel_yaml(tmp_path, _panel_def("p-zeta"))
    _write_panel_yaml(tmp_path, _panel_def("p-alpha"))
    reg = PanelRegistry.load(tmp_path)
    assert [p.id for p in reg.panels()] == ["p-alpha", "p-zeta"]
    (tmp_path / "panels" / "bad-utf8.yml").write_bytes(b"id: p\ntitle: caf\xe9\n")
    with pytest.raises(RegistryError, match="not UTF-8"):
        load_panel(tmp_path / "panels" / "bad-utf8.yml")
    (tmp_path / "panels" / "bad-yaml.yml").write_text("id: [unclosed", encoding="utf-8")
    with pytest.raises(RegistryError, match="not valid YAML"):
        load_panel(tmp_path / "panels" / "bad-yaml.yml")


def test_check_bundle_and_upstream_error_edges(tmp_path: Path):
    panel = _panel_def()
    qc_prod = _qc_producer()
    qc = _qc_bundle(panel)
    down_prod = _downstream_producer()
    sel = _downstream_bundle(panel, qc)

    # Scope mismatch between producer and manifest subject.
    asm_manifest = make_manifest(producer_id="comparative-panel-qc")
    with pytest.raises(RegistryError, match="comparative panel"):
        check_bundle(asm_manifest, qc_prod)
    asm_prod = make_registry(producer_id="comparative-panel-qc").get(
        "comparative-panel-qc", 1
    )
    with pytest.raises(RegistryError, match="works on an assembly"):
        check_bundle(qc, asm_prod)

    # panel_assembly_fastas URL / count mismatch.
    bad_url_cols = dict(qc.recipe.collections)
    el0 = bad_url_cols["Genome assemblies"].elements[0]
    bad_url_cols["Genome assemblies"] = RecipeCollectionInput(
        elements=[
            el0.model_copy(update={"source": "https://example.org/wrong.fa"}),
            bad_url_cols["Genome assemblies"].elements[1],
        ]
    )
    rh_bad_url = recipe_hash(
        "comparative-panel-qc",
        1,
        {},
        collections=bad_url_cols,
        parameters=qc.recipe.parameters,
        omitted_inputs=qc.recipe.omitted_inputs,
    )
    bad_url = qc.model_copy(
        update={
            "bundle_id": bundle_id(
                "comparative-panel-qc",
                1,
                panel.id,
                rh_bad_url,
                run_hash(BASE_URL, qc.galaxy.invocation_id),
            ),
            "recipe": qc.recipe.model_copy(
                update={"collections": bad_url_cols, "recipe_hash": rh_bad_url}
            ),
        }
    )
    with pytest.raises(RegistryError, match="doesn't match panel member"):
        check_bundle(bad_url, qc_prod)

    # match_panel_members="exact" enforces order and membership; "none" allows custom.
    exact_prod = qc_prod.model_copy(
        update={
            "inputs": [
                i.model_copy(update={"match_panel_members": "exact"})
                if i.label == "Annotated proteomes"
                else i
                for i in qc_prod.inputs
            ]
        }
    )
    with pytest.raises(RegistryError, match="must match panel members"):
        check_bundle(qc, exact_prod)
    check_bundle(_qc_bundle(panel, proteome_labels=["PvP01", "Sal-I"]), exact_prod)

    # Parameter type/value mismatch (bool vs int) and unset panel reference_assembly.
    bool_prod = down_prod.model_copy(
        update={
            "inputs": [
                down_prod.inputs[0],
                ParameterProducerInput(label="flag", param_type="integer", value=1),
            ]
        }
    )
    bad_param_rh = recipe_hash(
        "panel-selection", 1, sel.recipe.inputs, parameters={"flag": True}
    )
    bad_param = sel.model_copy(
        update={
            "bundle_id": bundle_id(
                "panel-selection",
                1,
                panel.id,
                bad_param_rh,
                run_hash(BASE_URL, sel.galaxy.invocation_id),
            ),
            "recipe": sel.recipe.model_copy(
                update={"parameters": {"flag": True}, "recipe_hash": bad_param_rh}
            ),
        }
    )
    with pytest.raises(RegistryError, match="producer pins"):
        check_bundle(bad_param, bool_prod)

    no_ref_panel = _panel_def(reference_assembly=None)
    no_ref_sel = _downstream_bundle(no_ref_panel, _qc_bundle(no_ref_panel))
    with pytest.raises(RegistryError, match="requires panel reference_assembly"):
        check_bundle(no_ref_sel, down_prod)

    # bundle_output missing upstream_bundle_id fails check_bundle; catalog checks
    # wrong upstream producer, cross-panel upstream, and missing upstream role.
    no_up_inputs = {
        "QC matrix": sel.recipe.inputs["QC matrix"].model_copy(
            update={"upstream_bundle_id": None}
        )
    }
    no_up_rh = recipe_hash(
        "panel-selection", 1, no_up_inputs, parameters=sel.recipe.parameters
    )
    no_up = sel.model_copy(
        update={
            "bundle_id": bundle_id(
                "panel-selection",
                1,
                panel.id,
                no_up_rh,
                run_hash(BASE_URL, sel.galaxy.invocation_id),
            ),
            "recipe": sel.recipe.model_copy(
                update={"inputs": no_up_inputs, "recipe_hash": no_up_rh}
            ),
        }
    )
    with pytest.raises(RegistryError, match="must record upstream_bundle_id"):
        check_bundle(no_up, down_prod)

    other_panel = _panel_def("p-other")
    other_qc = _qc_bundle(other_panel, invocation_id="e" * 16)
    cross_sel = _downstream_bundle(panel, other_qc, invocation_id="f" * 16)
    bundles_dir = tmp_path / "bundles"
    write_all(bundles_dir, other_qc, cross_sel)
    reg = ProducerRegistry([qc_prod, down_prod])
    panels = PanelRegistry([panel, other_panel])
    with pytest.raises(RegistryError, match="belongs to panel p-other"):
        AssetCatalog.load(bundles_dir, registry=reg, panels=panels, strict=True)


def test_panel_api_edge_cases_fallback_and_404s():
    # Snapshot fallback when panel_id is absent from PanelRegistry, plus
    # unpublished registered panel (omitted from /panels, 404 on /panels/{id}),
    # reference_assembly=None genus panel, mixed assembly+panel sharing producer id,
    # multiple producers with mixed composition, and multiple bundles per version.
    genus = _panel_def("plasmodium-genus", reference_assembly=None, rank="genus")
    unpublished = _panel_def("unpublished-panel")
    v1_panel = _panel_def("p-vivax")
    v2_panel = _panel_def(
        "p-vivax",
        members=[
            PanelMember(accession=PVP01, label="PvP01"),
            PanelMember(accession=SALI, label="Sal-I"),
            PanelMember(accession=PVW1, label="PvW1"),
        ],
    )
    qc_v1_old = _qc_bundle(
        v1_panel,
        invocation_id="1" * 16,
        published_at=datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc),
    )
    qc_v1_new = _qc_bundle(
        v1_panel,
        invocation_id="2" * 16,
        published_at=datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc),
    )
    sel_v2 = _downstream_bundle(
        v2_panel, _qc_bundle(v2_panel, invocation_id="3" * 16), invocation_id="4" * 16
    )
    genus_bundle = _qc_bundle(genus, invocation_id="5" * 16)
    # Assembly bundle reusing the same producer id must not bleed into panel routes.
    asm_same_prod = make_manifest(producer_id="comparative-panel-qc")

    catalog = AssetCatalog(
        [qc_v1_old, qc_v1_new, sel_v2, genus_bundle, asm_same_prod],
        # Intentionally omit "p-vivax" to test _panel_metadata snapshot fallback.
        panels=PanelRegistry([genus, unpublished]),
    )
    app = FastAPI()
    app.include_router(assets_api.router, prefix=PREFIX)
    app.dependency_overrides[get_asset_catalog] = lambda: catalog
    client = TestClient(app)

    listing = client.get(f"{PREFIX}/panels").json()["panels"]
    assert [p["panel_id"] for p in listing] == ["p-vivax", "plasmodium-genus"]
    assert listing[0]["title"] == "p-vivax"
    assert listing[1]["reference_assembly"] is None
    assert client.get(f"{PREFIX}/panels/unpublished-panel").status_code == 404

    # ?assembly= matches snapshot members even without PanelDefinition, or [].
    assert [
        p["panel_id"]
        for p in client.get(f"{PREFIX}/panels", params={"assembly": PVW1}).json()[
            "panels"
        ]
    ] == ["p-vivax"]
    assert (
        client.get(f"{PREFIX}/panels", params={"assembly": "GCF_000001405.40"}).json()[
            "panels"
        ]
        == []
    )

    # Assembly route returns only the assembly bundle, not the panel bundles.
    asm_prods = client.get(
        f"{PREFIX}/assemblies/{asm_same_prod.subject.assembly}"
    ).json()["producers"]
    assert [b["bundle_id"] for b in asm_prods[0]["bundles"]] == [
        asm_same_prod.bundle_id
    ]

    # /bundles/{panel_bundle_id} resolves panel bundle manifest.
    b_resp = client.get(f"{PREFIX}/bundles/{qc_v1_new.bundle_id}")
    assert b_resp.status_code == 200
    assert b_resp.json()["subject"]["panel"]["panel_id"] == "p-vivax"

    # ro-crate.zip panel redirect works, and malformed/missing panel paths 404.
    r_crate = client.get(
        f"{PREFIX}/files/panels/p-vivax/comparative-panel-qc/v1/ro-crate.zip",
        follow_redirects=False,
    )
    assert r_crate.status_code == 302
    assert r_crate.headers["location"] == qc_v1_new.ro_crate.url

    for bad_path in [
        "files/panels/no-such-panel/comparative-panel-qc/latest/jaccard.csv",
        "files/panels/p-vivax/no-such-producer/latest/jaccard.csv",
        "files/panels/p-vivax/comparative-panel-qc/v99/jaccard.csv",
        "files/panels/p-vivax/comparative-panel-qc/latest/nope.csv",
        "files/panels/BAD_SLUG/comparative-panel-qc/latest/jaccard.csv",
        "files/panels/p-vivax/comparative-panel-qc/v0/jaccard.csv",
        "files/panels/p-vivax/comparative-panel-qc/v01/jaccard.csv",
        "files/panels/p-vivax/comparative-panel-qc/latest/.hidden",
    ]:
        r = client.get(f"{PREFIX}/{bad_path}", follow_redirects=False)
        assert r.status_code == 404
        assert "location" not in r.headers
