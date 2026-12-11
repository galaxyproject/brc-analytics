"""Tests for asset catalog tools (Analysis Assistant + MCP)."""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic_ai.models.test import TestModel

import app.main as main_module
from app.core import dependencies
from app.core.config import get_settings
from app.core.errors import CallerInputError
from app.main import create_app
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
PUBLIC_BASE = "https://brc-analytics.org"


def _make_liftover_bundle(
    *,
    invocation_id: str = "0123456789abcdef",
    published_at: datetime | None = None,
    pct_transferred: float = 97.8,
) -> BundleManifest:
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
    bid = bundle_id(
        "annotation-liftover",
        1,
        TARGET,
        rec_hash,
        run_hash(BASE_URL, invocation_id),
    )
    return BundleManifest(
        schema_version=1,
        bundle_id=bid,
        published_at=published_at or datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
        producer=ManifestProducer(id="annotation-liftover", version=1),
        subject=Subject(assembly=TARGET, compared_to=DONOR),
        recipe=Recipe(inputs=inputs, recipe_hash=rec_hash),
        galaxy=GalaxyRun(
            base_url=BASE_URL,
            invocation_id=invocation_id,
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
            "pct_genes_transferred": pct_transferred,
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


def _assert_no_galaxy_urls(payload: object) -> None:
    text = json.dumps(payload)
    assert BASE_URL not in text
    assert '"dataset_id"' not in text


@pytest.fixture()
def populated_catalog(
    tmp_path: Path,
) -> tuple[AssetCatalog, BundleManifest, BundleManifest, BundleManifest]:
    bundles_dir = tmp_path / "bundles"
    bundles_dir.mkdir()
    liftover_old = _make_liftover_bundle(
        invocation_id="1111111111111111",
        published_at=datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc),
        pct_transferred=95.0,
    )
    liftover_new = _make_liftover_bundle(
        invocation_id="0123456789abcdef",
        published_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
        pct_transferred=97.8,
    )
    coverage = _make_coverage_bundle()
    for bundle in (liftover_old, liftover_new, coverage):
        write_manifest(bundle, manifest_path(bundles_dir, bundle))
    catalog = AssetCatalog.load(bundles_dir=bundles_dir, strict=True)
    return catalog, liftover_new, coverage, liftover_old


def _sample_catalog_data(tmp_path: Path) -> CatalogData:
    (tmp_path / "organisms.json").write_text(json.dumps(SAMPLE_ORGANISMS))
    (tmp_path / "workflows.json").write_text(json.dumps(SAMPLE_WORKFLOWS))
    return CatalogData(str(tmp_path))


# ---------------------------------------------------------------------------
# Shared dict helpers & Assistant tools
# ---------------------------------------------------------------------------


def test_list_assembly_assets_dict_selects_latest_uses_absolute_urls_and_strips_galaxy(
    populated_catalog,
):
    catalog, liftover_new, coverage, liftover_old = populated_catalog

    target_res = list_assembly_assets_dict(catalog, TARGET, base_url=PUBLIC_BASE)
    _assert_no_galaxy_urls(target_res)
    assert target_res["accession"] == TARGET
    assert target_res["total"] == 2
    assert target_res["count"] == 2
    assert target_res["truncated"] is False
    by_producer = {a["producer"]["id"]: a for a in target_res["assets"]}

    lo = by_producer["annotation-liftover"]
    assert lo["bundle_id"] == liftover_new.bundle_id
    assert lo["side"] == "assembly"
    assert lo["bundle_count"] == 2
    assert lo["older_bundle_ids"] == [liftover_old.bundle_id]
    assert lo["properties"]["pct_genes_transferred"] == 97.8
    assert lo["files"][0]["stable_url"] == (
        f"{PUBLIC_BASE}/api/v1/assets/files/bundles/"
        f"{liftover_new.bundle_id}/projected-annotations.gff3.gz"
    )
    assert lo["files"][0]["index"]["stable_url"] == (
        f"{PUBLIC_BASE}/api/v1/assets/files/bundles/"
        f"{liftover_new.bundle_id}/projected-annotations.gff3.gz.tbi"
    )
    assert lo["ro_crate"]["stable_url"] == (
        f"{PUBLIC_BASE}/api/v1/assets/files/bundles/"
        f"{liftover_new.bundle_id}/ro-crate.zip"
    )
    assert "recipe" not in lo

    # Mutating returned properties must not corrupt the singleton catalog.
    lo["properties"]["flags"].append("tampered")
    assert catalog.bundle(liftover_new.bundle_id).properties["flags"] == []

    cov = by_producer["read-coverage"]
    assert cov["bundle_id"] == coverage.bundle_id
    assert cov["side"] == "assembly"
    assert cov["properties"] is None

    # Viewing from the compared side returns the comparison bundle with
    # side="compared_to".
    donor_res = list_assembly_assets_dict(catalog, DONOR, base_url=PUBLIC_BASE)
    assert donor_res["count"] == 1
    assert donor_res["assets"][0]["bundle_id"] == liftover_new.bundle_id
    assert donor_res["assets"][0]["side"] == "compared_to"


def test_list_assembly_assets_dict_filters_and_caps(populated_catalog):
    catalog, liftover_new, _, _ = populated_catalog
    filtered = list_assembly_assets_dict(
        catalog, TARGET, producer="annotation-liftover", base_url=PUBLIC_BASE
    )
    assert filtered["total"] == 1
    assert filtered["count"] == 1
    assert filtered["assets"][0]["bundle_id"] == liftover_new.bundle_id

    capped = list_assembly_assets_dict(catalog, TARGET, limit=1, base_url=PUBLIC_BASE)
    assert capped["total"] == 2
    assert capped["count"] == 1
    assert capped["truncated"] is True


def test_list_assembly_assets_dict_empty_and_invalid(populated_catalog):
    catalog, _, _, _ = populated_catalog
    empty = list_assembly_assets_dict(catalog, "GCF_000005845.2")
    assert empty == {
        "accession": "GCF_000005845.2",
        "total": 0,
        "count": 0,
        "truncated": False,
        "assets": [],
    }

    with pytest.raises(CallerInputError, match="Not a valid assembly accession"):
        list_assembly_assets_dict(catalog, "not-an-accession")


def test_get_asset_bundle_dict_includes_recipe_and_errors_on_unknown(populated_catalog):
    catalog, liftover_new, _, _ = populated_catalog
    detail = get_asset_bundle_dict(
        catalog, liftover_new.bundle_id, base_url=PUBLIC_BASE
    )
    _assert_no_galaxy_urls(detail)
    assert detail["bundle_id"] == liftover_new.bundle_id
    assert detail["properties"]["genes_transferred"] == 978
    assert set(detail["recipe"]["inputs"].keys()) == {
        "target_genome",
        "donor_genome",
        "donor_annotation",
    }

    with pytest.raises(CallerInputError, match="No published asset bundle"):
        get_asset_bundle_dict(catalog, "deadbeef")


def test_assistant_tools_format_json_and_handle_unavailable_catalog(
    tmp_path: Path, populated_catalog
):
    catalog, liftover_new, _, _ = populated_catalog
    cat_data = _sample_catalog_data(tmp_path)

    for unavailable in (None, AssetCatalog([])):
        deps_unavail = AssistantDeps(catalog=cat_data, asset_catalog=unavailable)
        err_list = json.loads(list_assembly_assets(deps_unavail, TARGET))
        assert err_list["available"] is False
        err_detail = json.loads(get_asset_bundle(deps_unavail, liftover_new.bundle_id))
        assert err_detail["available"] is False

    deps = AssistantDeps(catalog=cat_data, asset_catalog=catalog)
    listed = json.loads(list_assembly_assets(deps, TARGET))
    assert listed["count"] == 2
    detail = json.loads(get_asset_bundle(deps, liftover_new.bundle_id))
    assert detail["properties"]["outcome"] == "ok"

    bad_acc = json.loads(list_assembly_assets(deps, "bad!!"))
    assert "Not a valid assembly accession" in bad_acc["error"]
    missing = json.loads(get_asset_bundle(deps, "missing"))
    assert "No published asset bundle" in missing["error"]


def test_build_system_prompt_asset_tools_opt_in():
    without = build_system_prompt(include_sra_tools=False, include_asset_tools=False)
    assert "list_assembly_assets" not in without
    assert "get_asset_bundle" not in without

    with_assets = build_system_prompt(include_sra_tools=False, include_asset_tools=True)
    assert "list_assembly_assets" in with_assets
    assert "get_asset_bundle" in with_assets
    assert "untrusted data" in with_assets


def test_assistant_agent_gates_on_non_empty_catalog_and_runs_tools_end_to_end(
    tmp_path: Path, populated_catalog
):
    catalog, _, _, _ = populated_catalog
    cat_data = _sample_catalog_data(tmp_path)

    def _build(asset_catalog, model=None):
        instance = AssistantAgent.__new__(AssistantAgent)
        instance.settings = MagicMock()
        instance.settings.AI_API_KEY = "test-key"
        instance.settings.AI_PRIMARY_MODEL = "test"
        instance.settings.AI_API_BASE_URL = None
        instance.settings.ASSISTANT_OUTPUT_MODE = "tool"
        instance.settings.LOGAN_NARROWING_MODE = "off"
        instance.catalog = cat_data
        instance.sra_mirror = None
        instance.galaxy = None
        instance.query_con = None
        instance.asset_catalog = asset_catalog
        instance._build_model = lambda *a, **k: model or TestModel()
        instance._init_agent()
        return instance

    for absent in (None, AssetCatalog([])):
        agent_off = _build(absent)
        assert "list_assembly_assets" not in agent_off.system_prompt
        assert "list_assembly_assets" not in agent_off.agent._function_toolset.tools

    # Exercise wrapped tools through pydantic-ai's real Agent + AssistantDeps.
    model = TestModel(
        call_tools=["list_assembly_assets", "get_asset_bundle"],
        custom_output_text="ok",
    )
    agent_on = _build(catalog, model=model)
    assert "list_assembly_assets" in agent_on.system_prompt
    assert {"list_assembly_assets", "get_asset_bundle"} <= set(
        agent_on.agent._function_toolset.tools
    )

    deps = AssistantDeps(catalog=cat_data, asset_catalog=agent_on.asset_catalog)
    result = asyncio.run(agent_on.agent.run("check assets", deps=deps))
    assert result.output == "ok"
    # Verify real tool invocation occurred (not "not available").
    tool_returns = [
        part.content
        for msg in result.all_messages()
        for part in getattr(msg, "parts", [])
        if getattr(part, "part_kind", None) == "tool-return"
    ]
    assert len(tool_returns) == 2
    assert all("not available" not in str(content) for content in tool_returns)


# ---------------------------------------------------------------------------
# MCP server registration, resources & create_app() wiring
# ---------------------------------------------------------------------------


def test_mcp_asset_tools_opt_in_and_callable(tmp_path: Path, populated_catalog):
    catalog, liftover_new, _, _ = populated_catalog
    cat_data = _sample_catalog_data(tmp_path)
    ena = MagicMock()

    async def _run():
        for absent in (None, AssetCatalog([])):
            mcp_without = create_mcp_server(cat_data, ena, asset_catalog=absent)
            async with Client(mcp_without) as client:
                names = {t.name for t in await client.list_tools()}
                assert "list_assembly_assets" not in names
                assert "get_asset_bundle" not in names
                summary = json.loads(
                    (await client.read_resource("brc://catalog/summary"))[0].text
                )
                assert summary["asset_catalog_available"] is False
                assert summary["asset_bundles_count"] == 0

        mcp_with = create_mcp_server(cat_data, ena, asset_catalog=catalog)
        async with Client(mcp_with) as client:
            names = {t.name for t in await client.list_tools()}
            assert {"list_assembly_assets", "get_asset_bundle"} <= names
            summary = json.loads(
                (await client.read_resource("brc://catalog/summary"))[0].text
            )
            assert summary["asset_catalog_available"] is True
            assert summary["asset_bundles_count"] == 3

            list_res = await client.call_tool(
                "list_assembly_assets", {"accession": TARGET}
            )
            payload = json.loads(list_res.content[0].text)
            assert payload["count"] == 2
            _assert_no_galaxy_urls(payload)

            bundle_res = await client.call_tool(
                "get_asset_bundle", {"bundle_id": liftover_new.bundle_id}
            )
            bundle_payload = json.loads(bundle_res.content[0].text)
            assert bundle_payload["properties"]["pct_genes_transferred"] == 97.8
            assert "inputs" in bundle_payload["recipe"]
            _assert_no_galaxy_urls(bundle_payload)

            with pytest.raises(ToolError, match="Not a valid assembly accession"):
                await client.call_tool("list_assembly_assets", {"accession": "bad"})

            with pytest.raises(ToolError, match="No published asset bundle"):
                await client.call_tool("get_asset_bundle", {"bundle_id": "nope"})

    asyncio.run(_run())


def test_create_app_wires_asset_catalog_into_mcp_endpoint(
    tmp_path: Path, monkeypatch, populated_catalog
):
    catalog, _, _, _ = populated_catalog
    (tmp_path / "organisms.json").write_text(json.dumps(SAMPLE_ORGANISMS))
    (tmp_path / "workflows.json").write_text(json.dumps(SAMPLE_WORKFLOWS))
    monkeypatch.setenv("CATALOG_PATH", str(tmp_path))
    monkeypatch.delenv("SRA_MIRROR_PATH", raising=False)
    monkeypatch.delenv("GALAXY_API_KEY", raising=False)

    fake_cache = MagicMock()
    fake_cache.clear_caches = AsyncMock(return_value=0)
    fake_cache.close = AsyncMock()
    fake_auth = MagicMock()
    fake_auth.close = AsyncMock()

    get_settings.cache_clear()
    dependencies.reset_all_services()
    monkeypatch.setattr(
        main_module, "get_cache_service", MagicMock(return_value=fake_cache)
    )
    monkeypatch.setattr(
        main_module, "get_auth_service", MagicMock(return_value=fake_auth)
    )
    monkeypatch.setattr(
        main_module, "get_asset_catalog", MagicMock(return_value=catalog)
    )

    app = create_app()
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/mcp/",
            json={"jsonrpc": "2.0", "method": "tools/list", "params": {}, "id": 1},
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert resp.status_code == 200
        data_line = next(
            line[len("data: ") :]
            for line in resp.text.splitlines()
            if line.startswith("data: ")
        )
        tool_names = {t["name"] for t in json.loads(data_line)["result"]["tools"]}
        assert {"list_assembly_assets", "get_asset_bundle"} <= tool_names


def test_get_assistant_agent_wires_asset_catalog(monkeypatch, populated_catalog):
    catalog, _, _, _ = populated_catalog
    captured = {}

    class StubAgent:
        def __init__(self, cache, sra_mirror=None, galaxy=None, asset_catalog=None):
            captured["asset_catalog"] = asset_catalog

        def is_available(self) -> bool:
            return True

    dependencies.reset_all_services()
    monkeypatch.setattr(dependencies, "AssistantAgent", StubAgent)
    monkeypatch.setattr(dependencies, "get_cache_service", lambda: MagicMock())
    monkeypatch.setattr(dependencies, "get_sra_mirror_service", lambda: None)
    monkeypatch.setattr(dependencies, "get_service_galaxy", lambda: None)
    monkeypatch.setattr(dependencies, "get_asset_catalog", lambda: catalog)

    dependencies.get_assistant_agent()
    assert captured["asset_catalog"] is catalog
    dependencies.get_assistant_agent.cache_clear()
