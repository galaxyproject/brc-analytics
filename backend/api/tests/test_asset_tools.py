"""Tests for asset catalog tools (Analysis Assistant + MCP)."""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from app.core.errors import CallerInputError
from app.models.assets import (
    BundleFile,
    BundleIndexFile,
    BundleManifest,
    GalaxyRun,
    ManifestProducer,
    Recipe,
    RecipeInput,
    Subject,
    bundle_id,
    recipe_hash,
    run_hash,
)
from app.services.asset_catalog import AssetCatalog
from app.services.asset_store import manifest_path, write_manifest
from app.services.assistant_agent import AssistantAgent, build_system_prompt
from app.services.catalog_data import CatalogData, assembly_fasta_url
from app.services.mcp_server import create_mcp_server
from app.services.tools.asset_tools import (
    get_asset_bundle,
    get_asset_bundle_dict,
    list_assembly_assets,
    list_assembly_assets_dict,
)
from app.services.tools.catalog_tools import AssistantDeps
from tests.test_catalog_data import SAMPLE_ORGANISMS, SAMPLE_WORKFLOWS

SHA = "a" * 64
TARGET = "GCA_001599455.1"
DONOR = "GCF_000002655.1"
DONOR_GTF = (
    "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/655/"
    "GCF_000002655.1/genes/GCF_000002655.1_ASM265v1.ncbiRefSeq.gtf.gz"
)
BASE_URL = "https://usegalaxy.org"


def _make_liftover_bundle() -> BundleManifest:
    inputs = {
        "target_genome": RecipeInput(
            sha256="1" * 64, size=1000, source=assembly_fasta_url(TARGET)
        ),
        "donor_genome": RecipeInput(
            sha256="2" * 64, size=2000, source=assembly_fasta_url(DONOR)
        ),
        "donor_annotation": RecipeInput(sha256="3" * 64, size=500, source=DONOR_GTF),
    }
    rec_hash = recipe_hash("annotation-liftover", 1, inputs)
    inv_id = "0123456789abcdef"
    bid = bundle_id(
        "annotation-liftover",
        1,
        TARGET,
        rec_hash,
        run_hash(BASE_URL, inv_id),
    )
    return BundleManifest(
        schema_version=1,
        bundle_id=bid,
        published_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
        producer=ManifestProducer(id="annotation-liftover", version=1),
        subject=Subject(assembly=TARGET, compared_to=DONOR),
        recipe=Recipe(inputs=inputs, recipe_hash=rec_hash),
        galaxy=GalaxyRun(
            base_url=BASE_URL,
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
                url=f"{BASE_URL}/api/datasets/aaaa1111bbbb2222/display?to_ext=gff_tabix.gz",
                size=123456,
                sha256=SHA,
                index=BundleIndexFile(
                    filename="projected-annotations.gff3.gz.tbi",
                    url=f"{BASE_URL}/api/datasets/aaaa1111bbbb2222/metadata_file?metadata_file=tabix_index",
                    size=4096,
                    sha256=SHA,
                ),
            ),
            BundleFile(
                role="unmapped",
                filename="unmapped-genes.txt",
                datatype="txt",
                dataset_id="cccc3333dddd4444",
                url=f"{BASE_URL}/api/datasets/cccc3333dddd4444/display?to_ext=txt",
                size=512,
                sha256=SHA,
            ),
        ],
        ro_crate=BundleFile(
            role="ro-crate",
            filename="ro-crate.zip",
            datatype="zip",
            dataset_id="eeee5555ffff6666",
            url=f"{BASE_URL}/api/datasets/eeee5555ffff6666/display?to_ext=zip",
            size=8192,
            sha256=SHA,
        ),
        properties={
            "outcome": "ok",
            "flags": [],
            "donor_genes_total": 1000,
            "genes_transferred": 978,
            "genes_unmapped": 22,
            "genes_partial": 15,
            "pct_genes_transferred": 97.8,
            "median_coverage": 0.995,
            "median_sequence_identity": 0.988,
        },
    )


def _make_coverage_bundle() -> BundleManifest:
    inputs = {
        "genome": RecipeInput(
            sha256="4" * 64, size=1000, source=assembly_fasta_url(TARGET)
        ),
        "reads": RecipeInput(
            sha256="5" * 64, size=5000, source="https://example.org/SRR123.fastq.gz"
        ),
    }
    rec_hash = recipe_hash("read-coverage", 1, inputs)
    inv_id = "abcdef0123456789"
    bid = bundle_id(
        "read-coverage",
        1,
        TARGET,
        rec_hash,
        run_hash(BASE_URL, inv_id),
    )
    return BundleManifest(
        schema_version=1,
        bundle_id=bid,
        published_at=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
        producer=ManifestProducer(id="read-coverage", version=1),
        subject=Subject(assembly=TARGET),
        recipe=Recipe(inputs=inputs, recipe_hash=rec_hash),
        galaxy=GalaxyRun(
            base_url=BASE_URL,
            invocation_id=inv_id,
            history_id="0123456789abcdef",
            workflow_id="5555666677778888",
        ),
        files=[
            BundleFile(
                role="alignments",
                filename="alignments.bam",
                datatype="bam",
                dataset_id="1111aaaa2222bbbb",
                url=f"{BASE_URL}/api/datasets/1111aaaa2222bbbb/display?to_ext=bam",
                size=90000,
                sha256=SHA,
                index=BundleIndexFile(
                    filename="alignments.bam.bai",
                    url=f"{BASE_URL}/api/datasets/1111aaaa2222bbbb/metadata_file?metadata_file=bam_index",
                    size=2048,
                    sha256=SHA,
                ),
            ),
            BundleFile(
                role="coverage",
                filename="coverage.bw",
                datatype="bigwig",
                dataset_id="3333cccc4444dddd",
                url=f"{BASE_URL}/api/datasets/3333cccc4444dddd/display?to_ext=bigwig",
                size=12345,
                sha256=SHA,
            ),
            BundleFile(
                role="mapping-stats",
                filename="mapping-stats.tsv",
                datatype="tabular",
                dataset_id="5555eeee6666ffff",
                url=f"{BASE_URL}/api/datasets/5555eeee6666ffff/display?to_ext=tabular",
                size=256,
                sha256=SHA,
            ),
        ],
        ro_crate=BundleFile(
            role="ro-crate",
            filename="ro-crate.zip",
            datatype="zip",
            dataset_id="7777aaaa8888bbbb",
            url=f"{BASE_URL}/api/datasets/7777aaaa8888bbbb/display?to_ext=zip",
            size=4096,
            sha256=SHA,
        ),
    )


@pytest.fixture()
def populated_catalog(
    tmp_path: Path,
) -> tuple[AssetCatalog, BundleManifest, BundleManifest]:
    bundles_dir = tmp_path / "bundles"
    bundles_dir.mkdir()
    liftover = _make_liftover_bundle()
    coverage = _make_coverage_bundle()
    write_manifest(liftover, manifest_path(bundles_dir, liftover))
    write_manifest(coverage, manifest_path(bundles_dir, coverage))
    catalog = AssetCatalog.load(bundles_dir=bundles_dir, strict=True)
    return catalog, liftover, coverage


def _sample_catalog_data(tmp_path: Path) -> CatalogData:
    (tmp_path / "organisms.json").write_text(json.dumps(SAMPLE_ORGANISMS))
    (tmp_path / "workflows.json").write_text(json.dumps(SAMPLE_WORKFLOWS))
    return CatalogData(str(tmp_path))


# ---------------------------------------------------------------------------
# Shared dict helpers & Assistant tools
# ---------------------------------------------------------------------------


def test_list_assembly_assets_dict_returns_both_sides_and_properties(populated_catalog):
    catalog, liftover, coverage = populated_catalog

    target_res = list_assembly_assets_dict(catalog, TARGET)
    assert target_res["accession"] == TARGET
    assert target_res["count"] == 2
    by_producer = {a["producer"]["id"]: a for a in target_res["assets"]}

    lo = by_producer["annotation-liftover"]
    assert lo["bundle_id"] == liftover.bundle_id
    assert lo["side"] == "assembly"
    assert lo["bundle_count"] == 1
    assert lo["properties"]["pct_genes_transferred"] == 97.8
    assert lo["files"][0]["stable_url"].endswith(
        f"/{liftover.bundle_id}/projected-annotations.gff3.gz"
    )
    assert lo["files"][0]["index"]["stable_url"].endswith(
        f"/{liftover.bundle_id}/projected-annotations.gff3.gz.tbi"
    )
    assert lo["ro_crate"]["stable_url"].endswith(f"/{liftover.bundle_id}/ro-crate.zip")
    assert "inputs" not in lo

    cov = by_producer["read-coverage"]
    assert cov["bundle_id"] == coverage.bundle_id
    assert cov["side"] == "assembly"
    assert cov["properties"] is None

    # Viewing from the compared side returns the comparison bundle with
    # side="compared_to"
    donor_res = list_assembly_assets_dict(catalog, DONOR)
    assert donor_res["count"] == 1
    assert donor_res["assets"][0]["bundle_id"] == liftover.bundle_id
    assert donor_res["assets"][0]["side"] == "compared_to"


def test_list_assembly_assets_dict_empty_and_invalid(populated_catalog):
    catalog, _, _ = populated_catalog
    empty = list_assembly_assets_dict(catalog, "GCF_000005845.2")
    assert empty == {"accession": "GCF_000005845.2", "count": 0, "assets": []}

    with pytest.raises(CallerInputError, match="Not a valid assembly accession"):
        list_assembly_assets_dict(catalog, "not-an-accession")


def test_get_asset_bundle_dict_includes_inputs_and_errors_on_unknown(populated_catalog):
    catalog, liftover, _ = populated_catalog
    detail = get_asset_bundle_dict(catalog, liftover.bundle_id)
    assert detail["bundle_id"] == liftover.bundle_id
    assert detail["properties"]["genes_transferred"] == 978
    assert set(detail["inputs"].keys()) == {
        "target_genome",
        "donor_genome",
        "donor_annotation",
    }

    with pytest.raises(CallerInputError, match="No published asset bundle"):
        get_asset_bundle_dict(catalog, "deadbeef")


def test_assistant_tools_format_json_and_handle_missing_catalog(
    tmp_path: Path, populated_catalog
):
    catalog, liftover, _ = populated_catalog
    cat_data = _sample_catalog_data(tmp_path)

    deps_missing = AssistantDeps(catalog=cat_data, asset_catalog=None)
    assert "not available" in list_assembly_assets(deps_missing, TARGET)
    assert "not available" in get_asset_bundle(deps_missing, liftover.bundle_id)

    deps = AssistantDeps(catalog=cat_data, asset_catalog=catalog)
    listed = json.loads(list_assembly_assets(deps, TARGET))
    assert listed["count"] == 2
    detail = json.loads(get_asset_bundle(deps, liftover.bundle_id))
    assert detail["properties"]["outcome"] == "ok"

    assert "Not a valid assembly accession" in list_assembly_assets(deps, "bad!!")
    assert "No published asset bundle" in get_asset_bundle(deps, "missing")


def test_build_system_prompt_asset_tools_opt_in():
    without = build_system_prompt(include_sra_tools=False, include_asset_tools=False)
    assert "list_assembly_assets" not in without
    assert "get_asset_bundle" not in without

    with_assets = build_system_prompt(include_sra_tools=False, include_asset_tools=True)
    assert "list_assembly_assets" in with_assets
    assert "get_asset_bundle" in with_assets
    assert "`properties`" in with_assets


def test_assistant_agent_init_gates_asset_tools_and_prompt(populated_catalog):
    from pydantic_ai.models.test import TestModel

    catalog, _, _ = populated_catalog

    def _build(asset_catalog):
        instance = AssistantAgent.__new__(AssistantAgent)
        instance.settings = MagicMock()
        instance.settings.AI_API_KEY = "test-key"
        instance.settings.AI_PRIMARY_MODEL = "test"
        instance.settings.AI_API_BASE_URL = None
        instance.settings.ASSISTANT_OUTPUT_MODE = "tool"
        instance.settings.LOGAN_NARROWING_MODE = "off"
        instance.sra_mirror = None
        instance.galaxy = None
        instance.asset_catalog = asset_catalog
        instance._build_model = lambda *a, **k: TestModel()
        instance._init_agent()
        return instance

    without = _build(None)
    assert "list_assembly_assets" not in without.system_prompt
    assert "list_assembly_assets" not in without.agent._function_toolset.tools

    with_assets = _build(catalog)
    assert "list_assembly_assets" in with_assets.system_prompt
    assert "list_assembly_assets" in with_assets.agent._function_toolset.tools
    assert "get_asset_bundle" in with_assets.agent._function_toolset.tools


# ---------------------------------------------------------------------------
# MCP server registration & invocation
# ---------------------------------------------------------------------------


def test_mcp_asset_tools_opt_in_and_callable(tmp_path: Path, populated_catalog):
    catalog, liftover, _ = populated_catalog
    cat_data = _sample_catalog_data(tmp_path)
    ena = MagicMock()

    async def _run():
        mcp_without = create_mcp_server(cat_data, ena, asset_catalog=None)
        async with Client(mcp_without) as client:
            names = {t.name for t in await client.list_tools()}
            assert "list_assembly_assets" not in names
            assert "get_asset_bundle" not in names

        mcp_with = create_mcp_server(cat_data, ena, asset_catalog=catalog)
        async with Client(mcp_with) as client:
            names = {t.name for t in await client.list_tools()}
            assert {"list_assembly_assets", "get_asset_bundle"} <= names

            list_res = await client.call_tool(
                "list_assembly_assets", {"accession": TARGET}
            )
            payload = json.loads(list_res.content[0].text)
            assert payload["count"] == 2

            bundle_res = await client.call_tool(
                "get_asset_bundle", {"bundle_id": liftover.bundle_id}
            )
            bundle_payload = json.loads(bundle_res.content[0].text)
            assert bundle_payload["properties"]["pct_genes_transferred"] == 97.8
            assert "inputs" in bundle_payload

            with pytest.raises(ToolError, match="Not a valid assembly accession"):
                await client.call_tool("list_assembly_assets", {"accession": "bad"})

            with pytest.raises(ToolError, match="No published asset bundle"):
                await client.call_tool("get_asset_bundle", {"bundle_id": "nope"})

    asyncio.run(_run())
