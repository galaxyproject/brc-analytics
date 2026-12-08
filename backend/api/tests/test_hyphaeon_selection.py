"""Tests for gene-scoped asset bundles and HyphAeon MEME selection reports."""

import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import assets as assets_api
from app.api.v1 import genes as genes_api
from app.core.dependencies import get_asset_catalog, get_hyphaeon_reports
from app.models.assets import (
    BundleFile,
    BundleManifest,
    GalaxyRun,
    GeneSubject,
    ManifestProducer,
    Recipe,
    RecipeInput,
    Subject,
    bundle_id,
    gene_uid,
    recipe_hash,
    run_hash,
)
from app.services.asset_catalog import AssetCatalog
from app.services.asset_properties import (
    PropertyExtractionError,
    extract_hyphaeon_meme_stats,
    hyphaeon_meme_stats,
)
from app.services.asset_registry import ProducerRegistry, RegistryError, check_bundle
from app.services.asset_store import load_manifest, manifest_path, write_manifest
from app.services.hyphaeon_reports import (
    HyphaeonReportStore,
    SelectionUnavailable,
)

FIXTURE_GZ = (
    Path(__file__).resolve().parent / "data" / "hyphaeon" / "pvp01_0104700-meme.json.gz"
)
PVP01 = "GCA_900093555.2"
LOCUS = "PVP01_0104700"
KELCH13_ACCESSION = "GCF_000002765.6"
KELCH13_LOCUS = "PF3D7_1343700"
KELCH13_UID = UUID("f0adadd3-973b-5c61-9e11-7c688b4e0895")


def _real_meme_bytes() -> bytes:
    with gzip.open(FIXTURE_GZ, "rb") as fh:
        return fh.read()


def _gene_bundle(
    raw_json: bytes,
    *,
    accession: str = PVP01,
    locus_tag: str = LOCUS,
    invocation_id: str = "1111111111111111",
    published_at: datetime = datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc),
    version: int = 1,
    properties: Dict[str, Any] | None = None,
) -> BundleManifest:
    digest = hashlib.sha256(raw_json).hexdigest()
    inputs = {
        "codon_alignment": RecipeInput(
            sha256="a" * 64, size=12000, source=f"{locus_tag}.codon.fa"
        )
    }
    r_hash = recipe_hash("hyphaeon-selection", version, inputs)
    base_url = "https://usegalaxy.org"
    b_id = bundle_id(
        "hyphaeon-selection",
        version,
        accession,
        r_hash,
        run_hash(base_url, invocation_id),
    )
    uid = gene_uid(accession, locus_tag)
    props = (
        properties
        if properties is not None
        else hyphaeon_meme_stats(json.loads(raw_json))
    )
    return BundleManifest(
        schema_version=1,
        bundle_id=b_id,
        published_at=published_at,
        producer=ManifestProducer(id="hyphaeon-selection", version=version),
        subject=Subject(
            assembly=accession,
            gene=GeneSubject(locus_tag=locus_tag, gene_uid=uid),
        ),
        recipe=Recipe(inputs=inputs, recipe_hash=r_hash),
        galaxy=GalaxyRun(
            base_url=base_url,
            invocation_id=invocation_id,
            history_id="2222222222222222",
            workflow_id="3333333333333333",
        ),
        files=[
            BundleFile(
                role="selection-report",
                filename="hyphaeon-meme.json",
                datatype="json",
                dataset_id="4444444444444444",
                url="https://usegalaxy.org/api/datasets/4444444444444444/display",
                size=len(raw_json),
                sha256=digest,
            ),
            BundleFile(
                role="selection-table",
                filename="hyphaeon-meme.csv",
                datatype="csv",
                dataset_id="5555555555555555",
                url="https://usegalaxy.org/api/datasets/5555555555555555/display",
                size=1024,
                sha256="b" * 64,
            ),
        ],
        ro_crate=BundleFile(
            role="ro-crate",
            filename="ro-crate.zip",
            datatype="zip",
            dataset_id="6666666666666666",
            url="https://usegalaxy.org/api/datasets/6666666666666666/display",
            size=2048,
            sha256="c" * 64,
        ),
        properties=props,
    )


class _FakeFetcher:
    def __init__(self, payloads: Dict[str, bytes], *, fail: str | None = None):
        self._payloads = payloads
        self._fail = fail
        self.calls: List[str] = []

    def fetch(self, url: str, size: int, sha256: str) -> bytes:
        self.calls.append(url)
        if self._fail is not None:
            raise SelectionUnavailable(self._fail)
        raw = self._payloads[url]
        if len(raw) != size:
            raise SelectionUnavailable("size mismatch")
        if hashlib.sha256(raw).hexdigest() != sha256:
            raise SelectionUnavailable("sha256 mismatch")
        return raw


def test_gene_uid_matches_pinned_kelch13_vector():
    assert gene_uid(KELCH13_ACCESSION, KELCH13_LOCUS) == KELCH13_UID


def test_subject_rejects_mismatched_gene_uid_and_comparison_mix():
    with pytest.raises(ValueError, match="has UID"):
        Subject(
            assembly=PVP01,
            gene=GeneSubject(locus_tag=LOCUS, gene_uid=KELCH13_UID),
        )
    with pytest.raises(ValueError, match="comparison or a gene"):
        Subject(
            assembly=PVP01,
            compared_to="GCA_000002415.2",
            gene=GeneSubject(locus_tag=LOCUS, gene_uid=gene_uid(PVP01, LOCUS)),
        )


def test_hyphaeon_selection_producer_loads_and_checks_bundle(tmp_path: Path):
    registry = ProducerRegistry.load()
    producer = registry.get("hyphaeon-selection", 1)
    assert producer.for_gene is True
    assert producer.compares is False
    assert producer.property_extractor == "hyphaeon-meme-stats"

    manifest = _gene_bundle(_real_meme_bytes())
    check_bundle(manifest, producer)

    # Round-trip through asset_store without losing gene subject or properties.
    out = manifest_path(tmp_path, manifest)
    write_manifest(manifest, out)
    loaded = load_manifest(out)
    assert loaded == manifest

    # Assembly-scoped producer rejects a gene subject.
    read_cov = registry.get("read-coverage", 1)
    with pytest.raises(RegistryError, match="doesn't work on genes"):
        check_bundle(
            manifest.model_copy(
                update={"producer": ManifestProducer(id="read-coverage", version=1)}
            ),
            read_cov,
        )


def test_hyphaeon_meme_stats_on_real_galaxy_fixture(tmp_path: Path):
    raw = _real_meme_bytes()
    report_path = tmp_path / "hyphaeon-meme.json"
    report_path.write_bytes(raw)

    stats = extract_hyphaeon_meme_stats({"selection-report": report_path})
    assert stats["outcome"] == "suggestive"
    assert stats["flags"] == []
    assert stats["taxa_count"] == 7
    assert stats["codon_count"] == 1251
    assert stats["variable_sites"] == 67
    assert stats["sites_p_lt_005"] == 0
    assert stats["sites_p_lt_010"] == 1
    assert stats["sites_q_lt_010"] == 0
    assert stats["attributed_sites"] == 1
    assert stats["artifacts_masked_count"] == 0
    assert stats["max_lrt"] == pytest.approx(3.3191, abs=1e-4)
    assert stats["min_p_value"] == pytest.approx(0.09029, abs=1e-4)


def test_hyphaeon_meme_stats_selected_and_flags():
    doc = {
        "taxa_count": 4,
        "codon_count": 3,
        "artifacts_masked": [{"site": 2}],
        "attributions": {"1": {}},
        "sites": [
            {
                "site": 1,
                "hyphaeon_lrt": 9.5,
                "p_value": 0.002,
                "q_value": 0.006,
                "is_invariable": False,
            },
            {
                "site": 2,
                "hyphaeon_lrt": 0.0,
                "p_value": 0.667,
                "q_value": 0.667,
                "is_invariable": True,
            },
            {
                "site": 3,
                "hyphaeon_lrt": 0.5,
                "p_value": 0.48,
                "q_value": 0.667,
                "is_invariable": False,
            },
        ],
    }
    stats = hyphaeon_meme_stats(doc)
    assert stats["outcome"] == "selected"
    assert stats["flags"] == ["artifacts_masked", "low_taxa", "low_variability"]
    assert stats["sites_p_lt_005"] == 1
    assert stats["sites_q_lt_010"] == 1
    assert stats["attributed_sites"] == 1
    assert stats["artifacts_masked_count"] == 1


def test_hyphaeon_meme_stats_rejects_malformed_document():
    with pytest.raises(PropertyExtractionError, match="codon_count"):
        hyphaeon_meme_stats({"taxa_count": 5, "codon_count": 2, "sites": []})
    with pytest.raises(PropertyExtractionError, match="out of range"):
        hyphaeon_meme_stats(
            {
                "taxa_count": 5,
                "codon_count": 1,
                "sites": [
                    {
                        "site": 1,
                        "hyphaeon_lrt": float("nan"),
                        "p_value": 0.5,
                        "q_value": 0.5,
                        "is_invariable": False,
                    }
                ],
            }
        )


def test_catalog_keeps_gene_bundles_out_of_assembly_groups():
    manifest = _gene_bundle(_real_meme_bytes())
    catalog = AssetCatalog([manifest])
    uid = gene_uid(PVP01, LOCUS)

    assert catalog.groups(PVP01) == []
    assert catalog.latest(PVP01, "hyphaeon-selection") is None
    assert catalog.gene_latest(uid, "hyphaeon-selection") == manifest
    assert [
        g.gene.locus_tag
        for g in catalog.assembly_gene_groups(PVP01, "hyphaeon-selection")
        if g.gene
    ] == [LOCUS]


def _make_client(catalog: AssetCatalog, store: HyphaeonReportStore) -> TestClient:
    test_app = FastAPI()
    test_app.include_router(assets_api.router, prefix=assets_api.ASSETS_PREFIX)
    test_app.include_router(genes_api.router, prefix="/api/v1/genes")
    test_app.dependency_overrides[get_asset_catalog] = lambda: catalog
    test_app.dependency_overrides[get_hyphaeon_reports] = lambda: store
    return TestClient(test_app)


def test_gene_assets_and_selection_api_end_to_end():
    raw = _real_meme_bytes()
    manifest = _gene_bundle(raw)
    catalog = AssetCatalog([manifest])
    fetcher = _FakeFetcher({manifest.files[0].url: raw})
    store = HyphaeonReportStore(catalog, fetcher=fetcher)
    uid = gene_uid(PVP01, LOCUS)

    client = _make_client(catalog, store)

    # /api/v1/assets/genes/{gene_uid}
    resp = client.get(f"/api/v1/assets/genes/{uid}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["gene_uid"] == str(uid)
    assert len(body["producers"]) == 1
    assert body["producers"][0]["producer"] == "hyphaeon-selection"
    assert body["producers"][0]["gene"]["locus_tag"] == LOCUS

    # Uppercase UUID rejected with 404 (canonical form only)
    assert client.get(f"/api/v1/assets/genes/{str(uid).upper()}").status_code == 404

    # Gene file resolver redirects
    redir = client.get(
        f"/api/v1/assets/files/genes/{uid}/hyphaeon-selection/latest/hyphaeon-meme.json",
        follow_redirects=False,
    )
    assert redir.status_code == 302
    assert redir.headers["location"] == manifest.files[0].url

    # /api/v1/genes/assemblies/{accession}/selection (manifest-only, no fetch!)
    asm_resp = client.get(f"/api/v1/genes/assemblies/{PVP01}/selection")
    assert asm_resp.status_code == 200
    asm_body = asm_resp.json()
    assert asm_body["accession"] == PVP01
    assert len(asm_body["genes"]) == 1
    assert asm_body["genes"][0]["locusTag"] == LOCUS
    assert asm_body["genes"][0]["properties"]["outcome"] == "suggestive"
    assert fetcher.calls == []

    # /api/v1/genes/{gene_uid}/selection fetches once and caches
    sel_resp = client.get(f"/api/v1/genes/{uid}/selection")
    assert sel_resp.status_code == 200
    sel = sel_resp.json()
    assert sel["locusTag"] == LOCUS
    assert sel["codonCount"] == 1251
    assert len(sel["sites"]) == 1251
    assert "951" in sel["attributions"]
    assert sel["attributions"]["951"]["site1Indexed"] == 951
    assert sel["attributions"]["951"]["site0Indexed"] == 950
    assert sel["attributions"]["951"]["drivingSpecies"][0]["taxon"] == "PvSY56"
    assert sel["downloads"]["reportJson"].endswith("/hyphaeon-meme.json")

    # Second call hits cache
    assert client.get(f"/api/v1/genes/{uid}/selection").status_code == 200
    assert len(fetcher.calls) == 1

    # Unknown gene -> 404; invalid accession -> 404
    assert client.get(f"/api/v1/genes/{KELCH13_UID}/selection").status_code == 404
    assert (
        client.get("/api/v1/genes/assemblies/not-an-acc/selection").status_code == 404
    )


def test_selection_api_returns_503_and_caches_failure():
    raw = _real_meme_bytes()
    manifest = _gene_bundle(raw)
    catalog = AssetCatalog([manifest])
    now = [100.0]
    fetcher = _FakeFetcher({}, fail="Galaxy unreachable")
    store = HyphaeonReportStore(
        catalog, fetcher=fetcher, failure_ttl=60.0, clock=lambda: now[0]
    )
    uid = gene_uid(PVP01, LOCUS)

    client = _make_client(catalog, store)
    assert client.get(f"/api/v1/genes/{uid}/selection").status_code == 503
    assert len(fetcher.calls) == 1
    # Within TTL -> remembered without hitting Galaxy again
    now[0] = 130.0
    assert client.get(f"/api/v1/genes/{uid}/selection").status_code == 503
    assert len(fetcher.calls) == 1
    # Past TTL -> retries
    now[0] = 165.0
    assert client.get(f"/api/v1/genes/{uid}/selection").status_code == 503
    assert len(fetcher.calls) == 2


def test_publisher_and_batch_accept_gene_scoped_producer(tmp_path: Path):
    from app.services.asset_batch import BatchError, load_batch
    from app.services.asset_publisher import InputError, check_run_request
    from scripts.publish_assets import build_parser

    registry = ProducerRegistry.load()
    producer = registry.get("hyphaeon-selection", 1)
    codon_fa = tmp_path / f"{LOCUS}.codon.fa"
    codon_fa.write_text(">PvP01\nATGGCC\n>Sal-I\nATGGCA\n>PvW1\nATGGCT\n")

    # check_run_request requires gene for a gene-scoped producer.
    with pytest.raises(InputError, match="works on one gene"):
        check_run_request(producer, {PVP01}, PVP01, {"codon_alignment": str(codon_fa)})

    subject = check_run_request(
        producer, {PVP01}, PVP01, {"codon_alignment": str(codon_fa)}, gene=LOCUS
    )
    assert subject.gene is not None
    assert subject.gene.locus_tag == LOCUS
    assert subject.gene.gene_uid == gene_uid(PVP01, LOCUS)

    # CLI parses --gene cleanly.
    args = build_parser().parse_args(
        [
            "run",
            "--producer",
            "hyphaeon-selection",
            "--version",
            "1",
            "--assembly",
            PVP01,
            "--gene",
            LOCUS,
            "--input",
            f"codon_alignment={codon_fa}",
        ]
    )
    assert args.gene == LOCUS

    # Batch file supports gene items and rejects duplicate gene subjects.
    batch_file = tmp_path / "batch.yml"
    batch_file.write_text(
        f"producer: hyphaeon-selection\n"
        f"version: 1\n"
        f"items:\n"
        f"  - assembly: {PVP01}\n"
        f"    gene: {LOCUS}\n"
        f"    inputs:\n"
        f"      codon_alignment: {codon_fa.name}\n"
    )
    loaded = load_batch(batch_file, registry, {PVP01})
    assert len(loaded.items) == 1
    assert loaded.items[0].subject.gene is not None
    assert loaded.items[0].subject.gene.locus_tag == LOCUS

    dup_batch = tmp_path / "dup.yml"
    dup_batch.write_text(
        f"producer: hyphaeon-selection\n"
        f"version: 1\n"
        f"items:\n"
        f"  - assembly: {PVP01}\n"
        f"    gene: {LOCUS}\n"
        f"    inputs:\n"
        f"      codon_alignment: {codon_fa.name}\n"
        f"  - assembly: {PVP01}\n"
        f"    gene: {LOCUS}\n"
        f"    inputs:\n"
        f"      codon_alignment: {codon_fa.name}\n"
    )
    with pytest.raises(BatchError, match="same subject"):
        load_batch(dup_batch, registry, {PVP01})


def test_identical_paralog_alignments_do_not_collide_in_recipe_store(tmp_path: Path):
    from app.services.asset_store import manifests_for_recipe, recipe_lock_path

    raw = _real_meme_bytes()
    gene_a = _gene_bundle(raw, locus_tag="PVP01_0104700", invocation_id="1" * 16)
    gene_b = _gene_bundle(raw, locus_tag="PVP01_0934200", invocation_id="2" * 16)
    # Same alignment digest -> same recipe_hash, different gene subjects.
    assert gene_a.recipe.recipe_hash == gene_b.recipe.recipe_hash

    write_manifest(gene_a, manifest_path(tmp_path, gene_a))
    # Subject-scoped lookup matches gene_a, not gene_b.
    assert (
        len(
            manifests_for_recipe(
                tmp_path,
                "hyphaeon-selection",
                1,
                PVP01,
                gene_a.recipe.recipe_hash,
                subject=gene_a.subject,
            )
        )
        == 1
    )
    assert (
        manifests_for_recipe(
            tmp_path,
            "hyphaeon-selection",
            1,
            PVP01,
            gene_b.recipe.recipe_hash,
            subject=gene_b.subject,
        )
        == []
    )
    # Lock paths for distinct genes don't collide either.
    assert recipe_lock_path(
        tmp_path,
        "hyphaeon-selection",
        1,
        PVP01,
        gene_a.recipe.recipe_hash,
        gene_a.subject,
    ) != recipe_lock_path(
        tmp_path,
        "hyphaeon-selection",
        1,
        PVP01,
        gene_b.recipe.recipe_hash,
        gene_b.subject,
    )


def test_report_store_handles_null_collections_rejects_nan_and_bounds_lru():
    null_doc = json.dumps(
        {
            "taxa_count": 6,
            "codon_count": 1,
            "artifacts_masked": None,
            "attributions": None,
            "sites": [
                {
                    "site": 1,
                    "hyphaeon_lrt": 1.2,
                    "p_value": 0.25,
                    "q_value": 0.5,
                    "is_invariable": False,
                }
            ],
        }
    ).encode()
    stats = hyphaeon_meme_stats(json.loads(null_doc))
    assert stats["artifacts_masked_count"] == 0
    assert stats["attributed_sites"] == 0

    m1 = _gene_bundle(null_doc, locus_tag="PVP01_0104700", invocation_id="1" * 16)
    m2 = _gene_bundle(null_doc, locus_tag="PVP01_0934200", invocation_id="2" * 16)
    nan_raw = (
        b'{"taxa_count":6,"codon_count":1,"runtime_sec":NaN,'
        b'"sites":[{"site":1,"hyphaeon_lrt":0.0,"p_value":0.5,'
        b'"q_value":0.5,"is_invariable":true}]}'
    )
    m_nan = _gene_bundle(
        nan_raw,
        locus_tag="PVP01_0526600",
        invocation_id="3" * 16,
        properties=stats,
    )
    # Distinct URLs so fake fetcher resolves each bundle cleanly.
    m2 = m2.model_copy(
        update={
            "files": [
                m2.files[0].model_copy(
                    update={
                        "url": "https://usegalaxy.org/api/datasets/9999999999999999/display"
                    }
                ),
                m2.files[1],
            ]
        }
    )
    m_nan = m_nan.model_copy(
        update={
            "files": [
                m_nan.files[0].model_copy(
                    update={
                        "url": "https://usegalaxy.org/api/datasets/8888888888888888/display"
                    }
                ),
                m_nan.files[1],
            ]
        }
    )
    catalog = AssetCatalog([m1, m2, m_nan])
    fetcher = _FakeFetcher(
        {
            m1.files[0].url: null_doc,
            m2.files[0].url: null_doc,
            m_nan.files[0].url: nan_raw,
        }
    )
    store = HyphaeonReportStore(catalog, fetcher=fetcher, max_cached=1)

    # Explicit nulls parse cleanly.
    r1 = store.get_report(gene_uid(PVP01, "PVP01_0104700"))
    assert r1 is not None
    assert r1.artifacts_masked == []
    assert r1.attributions == {}

    # LRU max_cached=1 evicts m1 when m2 loads, so re-requesting m1 fetches again.
    r2 = store.get_report(gene_uid(PVP01, "PVP01_0934200"))
    assert r2 is not None
    assert len(fetcher.calls) == 2
    store.get_report(gene_uid(PVP01, "PVP01_0104700"))
    assert len(fetcher.calls) == 3

    # NaN in optional runtime_sec raises SelectionUnavailable (503), never 500.
    with pytest.raises(SelectionUnavailable):
        store.get_report(gene_uid(PVP01, "PVP01_0526600"))


def test_selection_report_panel_orthogroup_context_and_msa_download():
    from app.models.selection import OrthogroupMemberGene
    from app.services.hyphaeon_reports import build_selection_report

    raw = _real_meme_bytes()
    base_manifest = _gene_bundle(raw)
    msa_file = BundleFile(
        role="codon-alignment",
        filename="OG0001234.codon.fa",
        datatype="fasta",
        dataset_id="7777777777777777",
        url="https://usegalaxy.org/api/datasets/7777777777777777/display",
        size=4096,
        sha256="d" * 64,
    )
    manifest = base_manifest.model_copy(
        update={"files": [*base_manifest.files, msa_file]}
    )

    report = build_selection_report(manifest, raw)
    assert report.panel_id is None
    assert report.orthogroup_id is None
    assert report.member_genes == []
    assert report.downloads.msa_fasta is not None
    assert report.downloads.msa_fasta.endswith("/OG0001234.codon.fa")

    enriched = report.model_copy(
        update={
            "panel_id": "p-vivax-8strain",
            "panel_title": "P. vivax 8-strain panel",
            "orthogroup_id": "OG0001234",
            "orthogroup_class": "CORE-1:1",
            "member_genes": [
                OrthogroupMemberGene(
                    assembly=PVP01,
                    locus_tag=LOCUS,
                    gene_uid=gene_uid(PVP01, LOCUS),
                    taxon="PvP01",
                    in_gene_catalog=True,
                ),
                OrthogroupMemberGene(
                    assembly="GCA_029691175.1",
                    locus_tag="PVSY56_0104700",
                    taxon="PvSY56",
                    in_gene_catalog=False,
                ),
            ],
        }
    )
    dumped = enriched.model_dump(by_alias=True, mode="json")
    assert dumped["panelId"] == "p-vivax-8strain"
    assert dumped["panelTitle"] == "P. vivax 8-strain panel"
    assert dumped["orthogroupId"] == "OG0001234"
    assert dumped["orthogroupClass"] == "CORE-1:1"
    assert dumped["downloads"]["msaFasta"].endswith("/OG0001234.codon.fa")
    assert dumped["memberGenes"] == [
        {
            "assembly": PVP01,
            "locusTag": LOCUS,
            "geneUid": str(gene_uid(PVP01, LOCUS)),
            "taxon": "PvP01",
            "inGeneCatalog": True,
        },
        {
            "assembly": "GCA_029691175.1",
            "locusTag": "PVSY56_0104700",
            "geneUid": None,
            "taxon": "PvSY56",
            "inGeneCatalog": False,
        },
    ]
