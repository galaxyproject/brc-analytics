"""Tests for comparative panel bundle indexing, drawer adaptation, ZIP member
downloads, and multi-panel gene selection endpoints."""

from __future__ import annotations

import gzip
import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import assets as assets_router
from app.api.v1 import genes as genes_router
from app.core.dependencies import (
    get_asset_catalog,
    get_comparative_bundles,
    get_gene_catalog_service,
)
from app.models.asset_manifests import (
    BundleFile,
    BundleManifest,
    GalaxyRun,
    ManifestProducer,
    Recipe,
    RecipeInput,
    Subject,
)
from app.models.asset_manifests import (
    bundle_id as make_bundle_id,
)
from app.models.asset_manifests import (
    recipe_hash as make_recipe_hash,
)
from app.models.asset_manifests import (
    run_hash as make_run_hash,
)
from app.models.asset_panels import (
    PanelDefinition,
    PanelMember,
    PanelSubject,
    membership_sha256,
)
from app.models.asset_primitives import gene_uid
from app.services.asset_catalog import AssetCatalog
from app.services.asset_panels import PanelRegistry
from app.services.comparative_bundles import ComparativeBundleStore
from app.services.comparative_tables import (
    COMPARATIVE_ARCHIVE_ROLE,
    COMPARATIVE_SELECTION_PRODUCER,
    GENE_SELECTION_TABLE_ROLE,
    ORTHOLOG_TABLE_ROLE,
    ComparativeBundleUnavailable,
    build_comparative_selection_report,
    build_panel_index,
)
from app.services.gene_catalog import GeneCatalogService
from app.services.remote_zip import RemoteZipReader
from tests.genes_helpers import altered_snapshot
from tests.test_remote_zip import MemoryRangeTransport, _build_zip

PVP01 = "GCA_900093555.2"
SALI = "GCA_000002415.2"
PKNOWLESI = "GCA_000006355.2"
PF3D7 = "GCF_000002765.6"
ZERO_SHA = "0" * 64


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeTableFetcher:
    def __init__(self, blobs: Dict[str, bytes]):
        self.blobs = dict(blobs)
        self.calls: List[str] = []
        self.broken: Set[str] = set()

    def fetch(self, url: str, size: int, sha256: str) -> bytes:
        self.calls.append(url)
        if url in self.broken:
            raise ComparativeBundleUnavailable(f"simulated outage for {url}")
        raw = self.blobs[url]
        if len(raw) != size:
            raise ComparativeBundleUnavailable(f"size mismatch {len(raw)} != {size}")
        if _sha256(raw) != sha256:
            raise ComparativeBundleUnavailable("sha256 mismatch")
        return raw


class FakeGeneCatalog:
    def __init__(self, present: Iterable[UUID] = ()):
        self.present = set(present)

    def existing_gene_uids(self, gene_uids: Iterable[UUID]) -> Set[UUID]:
        return {uid for uid in gene_uids if uid in self.present}


def _make_drawer_payload(
    og_id: str,
    ref_gene_id: Optional[str],
    *,
    focal_taxon: str = "PvP01",
    lrt_peak: float = 18.5,
    attributions: Optional[Dict[str, Any]] = None,
    attribution_enabled: Optional[bool] = None,
) -> bytes:
    payload: Dict[str, Any] = {
        "artifacts_masked": [{"site": 3, "reason": "gap_edge"}],
        "epistasis_edges": [{"site_a": 1, "site_b": 2, "score": 0.91}],
        "epistasis_sectors": [{"sector_id": 1, "sites": [1, 2]}],
        "focalTaxon": focal_taxon,
        "orthogroupId": og_id,
        "refGeneId": ref_gene_id,
        "sites": [
            {
                "site": 1,
                "hyphaeon_lrt": lrt_peak,
                "p_value": 0.0001,
                "q_value": 0.0003,
                "is_invariable": False,
            },
            {
                "site": 2,
                "hyphaeon_lrt": 4.2,
                "p_value": 0.04,
                "q_value": 0.06,
                "is_invariable": False,
            },
            {
                "site": 3,
                "hyphaeon_lrt": 0.0,
                "p_value": 1.0,
                "q_value": 1.0,
                "is_invariable": True,
            },
        ],
        "splits": {
            "newick": "(PvP01:0.1,SalI:0.1);",
            "clade_memberships": [
                {"taxon": "PvP01", "split_eigengap": "0.82"},
                {"taxon": "SalI", "split_eigengap": "0.82"},
            ],
        },
    }
    if attributions is not None:
        payload["attributions"] = attributions
    if attribution_enabled is not None:
        payload["attribution_enabled"] = attribution_enabled
    return gzip.compress(json.dumps(payload, sort_keys=True).encode("utf-8"))


def _make_panel_bundle(
    *,
    panel_id: str,
    members: List[PanelMember],
    reference_assembly: Optional[str],
    rank: str,
    version: int = 1,
    published_at: datetime = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
    archive_bytes: bytes,
    gene_sel_bytes: bytes,
    ortholog_bytes: bytes,
    ortholog_filename: str = "ortholog_table.tsv.gz",
    invocation_id: str = "0123456789abcdef",
) -> Tuple[BundleManifest, Dict[str, bytes]]:
    mem_sha = membership_sha256(members, reference_assembly)
    subject = Subject(
        panel=PanelSubject(
            panel_id=panel_id,
            members=members,
            reference_assembly=reference_assembly,
            rank=rank,  # type: ignore[arg-type]
            membership_sha256=mem_sha,
        )
    )
    inputs = {
        "Ortholog table": RecipeInput(
            sha256=_sha256(ortholog_bytes),
            size=len(ortholog_bytes),
            source="ortholog_table.tsv.gz",
        )
    }
    r_hash = make_recipe_hash(COMPARATIVE_SELECTION_PRODUCER, version, inputs)
    run_h = make_run_hash("https://usegalaxy.org", invocation_id)
    bid = make_bundle_id(
        COMPARATIVE_SELECTION_PRODUCER, version, panel_id, r_hash, run_h
    )

    base = f"https://usegalaxy.org/api/datasets/{invocation_id}"
    archive_url = f"{base}-zip/display"
    sel_url = f"{base}-sel/display"
    orth_url = f"{base}-orth/display"
    crate_url = f"{base}-crate/display"

    manifest = BundleManifest(
        schema_version=2,
        bundle_id=bid,
        producer=ManifestProducer(id=COMPARATIVE_SELECTION_PRODUCER, version=version),
        subject=subject,
        recipe=Recipe(inputs=inputs, recipe_hash=r_hash),
        galaxy=GalaxyRun(
            base_url="https://usegalaxy.org",
            invocation_id=invocation_id,
            history_id="fedcba9876543210",
            workflow_id="1122334455667788",
        ),
        published_at=published_at,
        files=[
            BundleFile(
                role=COMPARATIVE_ARCHIVE_ROLE,
                filename="tacc_comparative_bundle.zip",
                datatype="zip",
                dataset_id="aaaaaaaaaaaaaaaa",
                url=archive_url,
                size=len(archive_bytes),
                sha256=_sha256(archive_bytes),
            ),
            BundleFile(
                role=GENE_SELECTION_TABLE_ROLE,
                filename="gene_selection.tsv",
                datatype="tabular",
                dataset_id="bbbbbbbbbbbbbbbb",
                url=sel_url,
                size=len(gene_sel_bytes),
                sha256=_sha256(gene_sel_bytes),
            ),
            BundleFile(
                role=ORTHOLOG_TABLE_ROLE,
                filename=ortholog_filename,
                datatype="tabular",
                dataset_id="cccccccccccccccc",
                url=orth_url,
                size=len(ortholog_bytes),
                sha256=_sha256(ortholog_bytes),
            ),
        ],
        ro_crate=BundleFile(
            role="ro-crate",
            filename="ro-crate.zip",
            datatype="zip",
            dataset_id="dddddddddddddddd",
            url=crate_url,
            size=128,
            sha256=ZERO_SHA,
        ),
    )
    blobs = {
        archive_url: archive_bytes,
        sel_url: gene_sel_bytes,
        orth_url: ortholog_bytes,
    }
    return manifest, blobs


@dataclass(frozen=True)
class TwoPanelFixture:
    catalog: AssetCatalog
    store: ComparativeBundleStore
    fetcher: FakeTableFetcher
    range_transport: MemoryRangeTransport
    pv_manifest: BundleManifest
    genus_manifest: BundleManifest


@pytest.fixture
def two_panel() -> TwoPanelFixture:
    return _setup_two_panel_fixture()


def _setup_two_panel_fixture() -> TwoPanelFixture:
    """Create a P. vivax species panel + a Plasmodium genus panel sharing PvP01."""
    pv_members = [
        PanelMember(accession=PVP01, label="PvP01"),
        PanelMember(accession=SALI, label="SalI"),
    ]
    genus_members = [
        PanelMember(accession=PVP01, label="PvP01"),
        PanelMember(accession=PKNOWLESI, label="Pknowlesi"),
    ]

    pv_panel = PanelDefinition(
        id="p-vivax",
        title="P. vivax strain panel",
        description="Within-species strain panel",
        rank="species",
        taxon_id="5855",
        reference_assembly=PVP01,
        members=pv_members,
    )
    genus_panel = PanelDefinition(
        id="plasmodium-genus",
        title="Plasmodium genus panel",
        description="Cross-species genus panel",
        rank="genus",
        taxon_id="5820",
        reference_assembly=None,
        members=genus_members,
    )

    pv_sel_tsv = (
        "orthogroup_id\tlabel\tref_gene_id\tchrom\tstart\tend\tstrand\t"
        "n_strains\tmax_copies\tclique\tdensity\tcodon_count\t"
        "selected_sites_nominal05\tselected_sites_fdr10\t"
        "epistatic_sectors_count\tescape_hatch_codons_count\t"
        "mean_intrinsic_plasticity\tprimary_split_eigengap\tdominant_epoch\n"
        "OG000001\tCORE-1:1\tPVP01_0104700\tchr1\t100\t900\t+\t2\t1\t1.0\t1.0\t3\t2\t1\t1\t0\t0.15\t0.82\trecent\n"
        "OG000002\tFAMILY\tPVP01_0200100\tchr2\t200\t800\t-\t2\t2\t0.8\t0.7\t3\t2\t2\t1\t1\t0.42\t0.51\tancient\n"
    ).encode("utf-8")

    # Includes isoform suffix (.1), Liftoff extra-copy suffix (_2), composite cell,
    # and an unanalyzed OG000999 that is NOT in gene_selection.tsv.
    pv_orth_tsv = gzip.compress(
        (
            "orthogroup_id\tlabel\tn_strains\tmax_copies\tclique\tdensity\tPvP01\tSalI\n"
            "OG000001\tCORE-1:1\t2\t1\t1.0\t1.0\tPVP01_0104700.1\tPVX_001000_2\n"
            "OG000002\tFAMILY\t2\t2\t0.8\t0.7\tPVP01_0200100|PVP01_0104700\tPVX_002000,PVX_002001\n"
            "OG000999\tCORE-VAR\t2\t1\t1.0\t1.0\tPVP01_9999999\t-\n"
        ).encode("utf-8")
    )

    pv_zip = _build_zip(
        {
            "p-vivax_v1/manifest.json": (
                b'{"bundleId": "p-vivax", "bundleVersion": "v1"}'
            ),
            "p-vivax_v1/genes/OG000001.json.gz": _make_drawer_payload(
                "OG000001", "PVP01_0104700", lrt_peak=22.0
            ),
            "p-vivax_v1/genes/OG000002.json.gz": _make_drawer_payload(
                "OG000002", "PVP01_0200100", lrt_peak=31.5
            ),
            "p-vivax_v1/msa/OG000001.fa": b">PvP01\nATGAAATGA\n>SalI\nATGAAATGA\n",
        }
    )

    pv_manifest, pv_blobs = _make_panel_bundle(
        panel_id="p-vivax",
        members=pv_members,
        reference_assembly=PVP01,
        rank="species",
        archive_bytes=pv_zip,
        gene_sel_bytes=pv_sel_tsv,
        ortholog_bytes=pv_orth_tsv,
        invocation_id="1111111111111111",
    )

    genus_sel_tsv = (
        "orthogroup_id\tlabel\tref_gene_id\tchrom\tstart\tend\tstrand\t"
        "n_strains\tmax_copies\tclique\tdensity\tcodon_count\t"
        "selected_sites_nominal05\tselected_sites_fdr10\t"
        "epistatic_sectors_count\tescape_hatch_codons_count\t"
        "mean_intrinsic_plasticity\tprimary_split_eigengap\tdominant_epoch\n"
        "OG_GENUS_1\tCORE-1:1\t\t\t\t\t\t2\t1\t1.0\t1.0\t3\t1\t1\t1\t0\t0.2\t0.75\tdeep\n"
    ).encode("utf-8")
    genus_orth_tsv = (
        "orthogroup_id\tlabel\tn_strains\tmax_copies\tclique\tdensity\tPvP01\tPknowlesi\n"
        "OG_GENUS_1\tCORE-1:1\t2\t1\t1.0\t1.0\tPVP01_0104700\tPKNH_0101000\n"
    ).encode("utf-8")
    genus_zip = _build_zip(
        {
            "manifest.json": b'{"bundleId": "plasmodium-genus"}',
            "genes/OG_GENUS_1.json.gz": _make_drawer_payload(
                "OG_GENUS_1", None, focal_taxon="Pknowlesi", lrt_peak=14.0
            ),
        }
    )
    genus_manifest, genus_blobs = _make_panel_bundle(
        panel_id="plasmodium-genus",
        members=genus_members,
        reference_assembly=None,
        rank="genus",
        archive_bytes=genus_zip,
        gene_sel_bytes=genus_sel_tsv,
        ortholog_bytes=genus_orth_tsv,
        ortholog_filename="ortholog_table.tsv",
        invocation_id="2222222222222222",
    )

    all_blobs = {**pv_blobs, **genus_blobs}
    catalog = AssetCatalog(
        [pv_manifest, genus_manifest],
        panels=PanelRegistry([pv_panel, genus_panel]),
    )
    table_fetcher = FakeTableFetcher(all_blobs)
    range_transport = MemoryRangeTransport(all_blobs)
    zip_reader = RemoteZipReader(transport=range_transport)
    store = ComparativeBundleStore(
        catalog,
        table_fetcher=table_fetcher,
        zip_reader=zip_reader,
    )
    return TwoPanelFixture(
        catalog=catalog,
        store=store,
        fetcher=table_fetcher,
        range_transport=range_transport,
        pv_manifest=pv_manifest,
        genus_manifest=genus_manifest,
    )


def _make_client(
    catalog: AssetCatalog,
    store: ComparativeBundleStore,
    gene_catalog: FakeGeneCatalog,
) -> TestClient:
    app = FastAPI()
    app.include_router(assets_router.router, prefix=assets_router.ASSETS_PREFIX)
    app.include_router(genes_router.router, prefix="/api/v1/genes")
    app.dependency_overrides[get_asset_catalog] = lambda: catalog
    app.dependency_overrides[get_comparative_bundles] = lambda: store
    app.dependency_overrides[get_gene_catalog_service] = lambda: gene_catalog
    return TestClient(app)


class TestGeneUidAndTableIndexing:
    def test_gene_uid_matches_kelch13_catalog_build_vector(self) -> None:
        # Must stay byte-for-byte identical with catalog_build's gene_uid.
        assert str(gene_uid(PF3D7, "PF3D7_1343700")) == (
            "f0adadd3-973b-5c61-9e11-7c688b4e0895"
        )

    def test_build_panel_index_sorts_and_normalizes_paralog_cells(
        self, two_panel: TwoPanelFixture
    ) -> None:
        sel_f = next(
            f
            for f in two_panel.pv_manifest.files
            if f.role == GENE_SELECTION_TABLE_ROLE
        )
        orth_f = next(
            f for f in two_panel.pv_manifest.files if f.role == ORTHOLOG_TABLE_ROLE
        )
        index = build_panel_index(
            two_panel.pv_manifest,
            two_panel.fetcher.blobs[sel_f.url],
            sel_f.filename,
            two_panel.fetcher.blobs[orth_f.url],
            orth_f.filename,
        )
        # OG000002 has fdr10=2, OG000001 has fdr10=1 -> OG000002 sorts first.
        assert [og.orthogroup_id for og in index.orthogroups] == [
            "OG000002",
            "OG000001",
        ]
        assert index.available_classes == ("CORE-1:1", "FAMILY")
        # PVP01_0104700 appears in both OG000001 (.1 stripped) and OG000002 (composite).
        uid_0104700 = gene_uid(PVP01, "PVP01_0104700")
        hits = index.gene_to_hits[uid_0104700]
        assert [h.orthogroup_id for h in hits] == ["OG000001", "OG000002"]
        # PVX_001000_2 normalized to PVX_001000.
        assert gene_uid(SALI, "PVX_001000") in index.gene_to_hits
        # Unanalyzed OG000999 is excluded from gene_to_hits.
        assert gene_uid(PVP01, "PVP01_9999999") not in index.gene_to_hits

    def test_build_comparative_selection_report_rejects_nonfinite_and_og_mismatch(
        self, two_panel: TwoPanelFixture
    ) -> None:
        pv_manifest = two_panel.pv_manifest
        sel_f = next(
            f for f in pv_manifest.files if f.role == GENE_SELECTION_TABLE_ROLE
        )
        orth_f = next(f for f in pv_manifest.files if f.role == ORTHOLOG_TABLE_ROLE)
        index = build_panel_index(
            pv_manifest,
            two_panel.fetcher.blobs[sel_f.url],
            sel_f.filename,
            two_panel.fetcher.blobs[orth_f.url],
            orth_f.filename,
        )
        og = index.by_og_id["OG000001"]

        bad_nan = (
            b'{"orthogroupId": "OG000001", "sites": [{"site": 1, '
            b'"hyphaeon_lrt": NaN, "p_value": 0.1, "q_value": 0.1, '
            b'"is_invariable": false}]}'
        )
        with pytest.raises(ComparativeBundleUnavailable, match="non-finite"):
            build_comparative_selection_report(
                pv_manifest,
                "P. vivax",
                og,
                bad_nan,
                report_member_path="genes/OG000001.json.gz",
            )

        bad_og = b'{"orthogroupId": "OG_OTHER", "sites": []}'
        with pytest.raises(ComparativeBundleUnavailable, match="does not match"):
            build_comparative_selection_report(
                pv_manifest,
                "P. vivax",
                og,
                bad_og,
                report_member_path="genes/OG000001.json.gz",
            )

    def test_preserves_dotted_locus_tags_normalizes_liftoff_isoforms_and_ref_gene_id(
        self, two_panel: TwoPanelFixture
    ) -> None:
        pv_manifest = two_panel.pv_manifest
        sel_f = next(
            f for f in pv_manifest.files if f.role == GENE_SELECTION_TABLE_ROLE
        )

        sel_tsv = (
            "orthogroup_id\tlabel\tref_gene_id\n"
            "OG1\tFAMILY\tPVP01_0200100.1\n"
            "OG2\tCORE-1:1\tTb927.1.100\n"
        ).encode("utf-8")
        # PVP01_0104700 sits first so unnormalized ref_gene_id would pick it;
        # SalI covers Liftoff+isoform (_2.1) and dotted tags (Tb927 / LmjF).
        orth_tsv = (
            "orthogroup_id\tPvP01\tSalI\n"
            "OG1\tPVP01_0104700|PVP01_0200100\tPVX_002000_2.1\n"
            "OG2\tTb927.1.100|Tb927.10.200.1\tLmjF.01.0010|gene.A\n"
        ).encode("utf-8")
        index = build_panel_index(
            pv_manifest,
            sel_tsv,
            sel_f.filename,
            orth_tsv,
            "ortholog_table.tsv",
        )
        og1 = index.by_og_id["OG1"]
        assert {m.locus_tag for m in og1.members} == {
            "PVP01_0104700",
            "PVP01_0200100",
            "PVX_002000",
        }
        report = build_comparative_selection_report(
            pv_manifest,
            "P. vivax",
            og1,
            gzip.decompress(_make_drawer_payload("OG1", "PVP01_0200100.1")),
            report_member_path="genes/OG1.json.gz",
        )
        assert report.locus_tag == "PVP01_0200100"

        og2 = index.by_og_id["OG2"]
        assert [m.locus_tag for m in og2.members] == [
            "Tb927.1.100",
            "Tb927.10.200",
            "LmjF.01.0010",
            "gene.A",
        ]
        assert gene_uid(PVP01, "Tb927.1.100") in index.gene_to_hits
        assert gene_uid(SALI, "LmjF.01.0010") in index.gene_to_hits

    def test_csv_errors_and_oversized_fields_isolate_broken_panel_during_warm(
        self, two_panel: TwoPanelFixture
    ) -> None:
        from app.services.comparative_tables import MAX_TSV_FIELD_BYTES

        catalog = two_panel.catalog
        fetcher = two_panel.fetcher
        pv_manifest = two_panel.pv_manifest
        genus_manifest = two_panel.genus_manifest
        pv_orth_url = next(
            f.url for f in pv_manifest.files if f.role == ORTHOLOG_TABLE_ROLE
        )
        pv_sel_url = next(
            f.url for f in pv_manifest.files if f.role == GENE_SELECTION_TABLE_ROLE
        )
        # NUL byte inside ortholog TSV raises csv.Error in Python's csv module.
        nul_blobs = dict(fetcher.blobs)
        bad_nul = b"orthogroup_id\tPvP01\tSalI\nOG1\tA\x00B\tC\n"
        nul_blobs[pv_orth_url] = bad_nul
        broken_pv = pv_manifest.model_copy(
            update={
                "files": [
                    f.model_copy(
                        update={"size": len(bad_nul), "sha256": _sha256(bad_nul)}
                    )
                    if f.role == ORTHOLOG_TABLE_ROLE
                    else f
                    for f in pv_manifest.files
                ]
            }
        )
        bad_catalog = AssetCatalog(
            [broken_pv, genus_manifest],
            panels=catalog._panels,
        )
        isolated_store = ComparativeBundleStore(
            bad_catalog,
            table_fetcher=FakeTableFetcher(nul_blobs),
            zip_reader=RemoteZipReader(transport=MemoryRangeTransport(nul_blobs)),
        )
        # Warming must isolate the malformed first panel and still warm genus panel.
        isolated_store._warm_all_panels()
        assert isolated_store.list_orthogroups("plasmodium-genus") is not None
        client = _make_client(bad_catalog, isolated_store, FakeGeneCatalog())
        assert (
            client.get("/api/v1/assets/panels/p-vivax/orthogroups").status_code == 503
        )

        # Oversized field past MAX_TSV_FIELD_BYTES converts to
        # ComparativeBundleUnavailable.
        huge_orth = (
            "orthogroup_id\tPvP01\tSalI\nOG000001\t"
            + ("A" * (MAX_TSV_FIELD_BYTES + 1))
            + "\tB\n"
        ).encode("utf-8")
        with pytest.raises(ComparativeBundleUnavailable, match="TSV"):
            build_panel_index(
                pv_manifest,
                fetcher.blobs[pv_sel_url],
                "gene_selection.tsv",
                huge_orth,
                "ortholog_table.tsv",
            )

    def test_flat_archive_without_manifest_resolves_genes_directly(
        self, two_panel: TwoPanelFixture
    ) -> None:
        catalog = two_panel.catalog
        fetcher = two_panel.fetcher
        pv_manifest = two_panel.pv_manifest
        flat_zip = _build_zip(
            {
                "genes/OG000001.json.gz": _make_drawer_payload(
                    "OG000001", "PVP01_0104700", lrt_peak=22.0
                ),
            }
        )
        archive_file = next(
            f for f in pv_manifest.files if f.role == COMPARATIVE_ARCHIVE_ROLE
        )
        updated_blobs = dict(fetcher.blobs)
        updated_blobs[archive_file.url] = flat_zip
        updated_manifest = pv_manifest.model_copy(
            update={
                "files": [
                    f.model_copy(
                        update={"size": len(flat_zip), "sha256": _sha256(flat_zip)}
                    )
                    if f.role == COMPARATIVE_ARCHIVE_ROLE
                    else f
                    for f in pv_manifest.files
                ]
            }
        )
        flat_catalog = AssetCatalog([updated_manifest], panels=catalog._panels)
        flat_store = ComparativeBundleStore(
            flat_catalog,
            table_fetcher=FakeTableFetcher(updated_blobs),
            zip_reader=RemoteZipReader(transport=MemoryRangeTransport(updated_blobs)),
        )
        report = flat_store.get_orthogroup_selection("p-vivax", "OG000001")
        assert report is not None
        assert report.orthogroup_id == "OG000001"
        member = flat_store.get_bundle_member(
            updated_manifest.bundle_id, "genes/OG000001.json.gz"
        )
        assert member is not None
        assert member.filename == "OG000001.json.gz"


class TestComparativePanelEndpoints:
    def test_list_orthogroups_filters_paginates_and_hydrates_gene_catalog(
        self, two_panel: TwoPanelFixture
    ) -> None:
        uid_0104700 = gene_uid(PVP01, "PVP01_0104700")
        client = _make_client(
            two_panel.catalog, two_panel.store, FakeGeneCatalog([uid_0104700])
        )
        pv_manifest = two_panel.pv_manifest
        range_transport = two_panel.range_transport

        resp = client.get("/api/v1/assets/panels/p-vivax/orthogroups")
        assert resp.status_code == 200
        body = resp.json()
        assert body["panelId"] == "p-vivax"
        assert body["panelTitle"] == "P. vivax strain panel"
        assert body["bundleId"] == pv_manifest.bundle_id
        assert body["isCurrentComposition"] is True
        assert body["total"] == 2
        assert body["availableClasses"] == ["CORE-1:1", "FAMILY"]
        assert [o["orthogroupId"] for o in body["orthogroups"]] == [
            "OG000002",
            "OG000001",
        ]
        # Listing orthogroups must NEVER touch the ZIP archive.
        assert range_transport.calls == []

        # inGeneCatalog is True for uid_0104700 and False for SalI copy.
        og1 = body["orthogroups"][1]
        by_tag = {m["locusTag"]: m for m in og1["memberGenes"]}
        assert by_tag["PVP01_0104700"]["inGeneCatalog"] is True
        assert by_tag["PVX_001000"]["inGeneCatalog"] is False

        # Filter by class
        resp_cls = client.get(
            "/api/v1/assets/panels/p-vivax/orthogroups", params={"og_class": "CORE-1:1"}
        )
        assert resp_cls.status_code == 200
        assert [o["orthogroupId"] for o in resp_cls.json()["orthogroups"]] == [
            "OG000001"
        ]

        # Search by non-reference member locus tag
        resp_q = client.get(
            "/api/v1/assets/panels/p-vivax/orthogroups", params={"q": "pvx_002001"}
        )
        assert resp_q.status_code == 200
        assert [o["orthogroupId"] for o in resp_q.json()["orthogroups"]] == ["OG000002"]

        # Pagination
        resp_page = client.get(
            "/api/v1/assets/panels/p-vivax/orthogroups",
            params={"offset": 1, "limit": 1},
        )
        assert resp_page.status_code == 200
        assert resp_page.json()["total"] == 2
        assert [o["orthogroupId"] for o in resp_page.json()["orthogroups"]] == [
            "OG000001"
        ]

    def test_orthogroup_selection_report_and_member_downloads(
        self, two_panel: TwoPanelFixture
    ) -> None:
        uid_0104700 = gene_uid(PVP01, "PVP01_0104700")
        client = _make_client(
            two_panel.catalog, two_panel.store, FakeGeneCatalog([uid_0104700])
        )
        pv_manifest = two_panel.pv_manifest
        genus_manifest = two_panel.genus_manifest

        # Reference-anchored species panel OG with MSA present in ZIP
        resp = client.get(
            "/api/v1/assets/panels/p-vivax/orthogroups/OG000001/selection"
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["bundleId"] == pv_manifest.bundle_id
        assert data["panelId"] == "p-vivax"
        assert data["panelTitle"] == "P. vivax strain panel"
        assert data["orthogroupId"] == "OG000001"
        assert data["orthogroupClass"] == "CORE-1:1"
        assert data["assembly"] == PVP01
        assert data["locusTag"] == "PVP01_0104700"
        assert data["geneUid"] == str(uid_0104700)
        assert data["codonCount"] == 3
        assert data["taxaCount"] == 2
        assert data["focalTaxon"] == "PvP01"
        assert len(data["epistasisEdges"]) == 1
        assert len(data["epistasisSectors"]) == 1
        assert data["splits"]["newick"] == "(PvP01:0.1,SalI:0.1);"
        assert data["downloads"]["reportJson"] == (
            f"/api/v1/assets/files/bundles/{pv_manifest.bundle_id}/members/genes/OG000001.json.gz"
        )
        assert data["downloads"]["msaFasta"] == (
            f"/api/v1/assets/files/bundles/{pv_manifest.bundle_id}/members/msa/OG000001.fa"
        )
        assert data["downloads"]["reportCsv"] == (
            f"/api/v1/assets/files/bundles/{pv_manifest.bundle_id}/gene_selection.tsv"
        )

        # Download the MSA via the proxied member endpoint
        msa_resp = client.get(data["downloads"]["msaFasta"])
        assert msa_resp.status_code == 200
        assert b">PvP01\nATGAAATGA" in msa_resp.content
        assert msa_resp.headers["x-content-type-options"] == "nosniff"
        assert 'filename="OG000001.fa"' in msa_resp.headers["content-disposition"]

        # Download the drawer JSON.gz via the proxied member endpoint
        gz_resp = client.get(data["downloads"]["reportJson"])
        assert gz_resp.status_code == 200
        assert gz_resp.headers["content-type"] == "application/gzip"
        assert (
            json.loads(gzip.decompress(gz_resp.content))["orthogroupId"] == "OG000001"
        )

        # Disallowed or missing member paths -> 404
        assert (
            client.get(
                f"/api/v1/assets/files/bundles/{pv_manifest.bundle_id}/members/../../etc/passwd"
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/v1/assets/files/bundles/{pv_manifest.bundle_id}/members/genes/NOPE.json.gz"
            ).status_code
            == 404
        )

        # Genus panel with no reference_assembly -> assembly/locusTag/geneUid are None
        g_resp = client.get(
            "/api/v1/assets/panels/plasmodium-genus/orthogroups/OG_GENUS_1/selection"
        )
        assert g_resp.status_code == 200
        g_data = g_resp.json()
        assert g_data["bundleId"] == genus_manifest.bundle_id
        assert g_data["assembly"] is None
        assert g_data["locusTag"] is None
        assert g_data["geneUid"] is None
        assert g_data["downloads"]["msaFasta"] is None

    def test_multi_panel_gene_selection_precedence_switching_and_fault_isolation(
        self, two_panel: TwoPanelFixture
    ) -> None:
        catalog = two_panel.catalog
        store = two_panel.store
        fetcher = two_panel.fetcher
        pv_manifest = two_panel.pv_manifest
        genus_manifest = two_panel.genus_manifest
        uid_shared = gene_uid(PVP01, "PVP01_0104700")
        uid_sali = gene_uid(SALI, "PVX_001000")
        uid_pk = gene_uid(PKNOWLESI, "PKNH_0101000")
        client = _make_client(catalog, store, FakeGeneCatalog([uid_shared]))

        # Default precedence picks narrower rank (species p-vivax before genus)
        # and returns all 3 analyses (p-vivax OG000001/OG000002, genus OG_GENUS_1).
        resp = client.get(f"/api/v1/genes/{uid_shared}/selection")
        assert resp.status_code == 200
        body = resp.json()
        assert body["panelId"] == "p-vivax"
        assert body["orthogroupId"] == "OG000001"
        assert body["geneUid"] == str(uid_shared)
        assert [(a["panelId"], a["orthogroupId"]) for a in body["alternatives"]] == [
            ("p-vivax", "OG000001"),
            ("p-vivax", "OG000002"),
            ("plasmodium-genus", "OG_GENUS_1"),
        ]

        # Switch to genus panel explicitly via ?panel=
        resp_genus = client.get(
            f"/api/v1/genes/{uid_shared}/selection",
            params={"panel": "plasmodium-genus"},
        )
        assert resp_genus.status_code == 200
        gbody = resp_genus.json()
        assert gbody["panelId"] == "plasmodium-genus"
        assert gbody["bundleId"] == genus_manifest.bundle_id
        assert gbody["orthogroupId"] == "OG_GENUS_1"
        # Even though genus panel has no reference_assembly, the gene route fills
        # the requested focal gene's assembly/locusTag/geneUid.
        assert gbody["assembly"] == PVP01
        assert gbody["locusTag"] == "PVP01_0104700"
        assert gbody["geneUid"] == str(uid_shared)
        assert len(gbody["alternatives"]) == 3

        # Switch to second paralog OG inside same panel via ?orthogroup=
        resp_og2 = client.get(
            f"/api/v1/genes/{uid_shared}/selection",
            params={"panel": "p-vivax", "orthogroup": "OG000002"},
        )
        assert resp_og2.status_code == 200
        assert resp_og2.json()["orthogroupId"] == "OG000002"

        # Non-reference member gene (SalI) gets the exact same OG report framed for SalI
        resp_sali = client.get(f"/api/v1/genes/{uid_sali}/selection")
        assert resp_sali.status_code == 200
        assert resp_sali.json()["assembly"] == SALI
        assert resp_sali.json()["locusTag"] == "PVX_001000"
        assert resp_sali.json()["orthogroupId"] == "OG000001"

        # Unknown gene -> 404
        missing_uid = gene_uid(PVP01, "PVP01_DOES_NOT_EXIST")
        assert client.get(f"/api/v1/genes/{missing_uid}/selection").status_code == 404

        # Per-panel fault isolation: break p-vivax table fetch on a fresh store.
        broken_fetcher = FakeTableFetcher(fetcher.blobs)
        pv_sel_url = next(
            f.url for f in pv_manifest.files if f.role == GENE_SELECTION_TABLE_ROLE
        )
        broken_fetcher.broken.add(pv_sel_url)
        isolated_store = ComparativeBundleStore(
            catalog,
            table_fetcher=broken_fetcher,
            zip_reader=RemoteZipReader(transport=MemoryRangeTransport(fetcher.blobs)),
        )
        iso_client = _make_client(catalog, isolated_store, FakeGeneCatalog())

        # Genus-only gene still returns 200 even though p-vivax is down!
        pk_resp = iso_client.get(f"/api/v1/genes/{uid_pk}/selection")
        assert pk_resp.status_code == 200
        assert pk_resp.json()["panelId"] == "plasmodium-genus"

        # Explicitly asking for the broken panel returns 503.
        assert (
            iso_client.get(
                f"/api/v1/genes/{uid_shared}/selection", params={"panel": "p-vivax"}
            ).status_code
            == 503
        )
        # Asking for a gene only in the broken panel returns 503 (not false 404).
        assert iso_client.get(f"/api/v1/genes/{uid_sali}/selection").status_code == 503

    def test_background_warmer_loads_tables_without_touching_zips(
        self, two_panel: TwoPanelFixture
    ) -> None:
        import threading

        catalog = two_panel.catalog
        fetcher = two_panel.fetcher
        range_transport = two_panel.range_transport
        pv_manifest = two_panel.pv_manifest
        done = threading.Event()
        calls: List[str] = []

        class CountingFetcher(FakeTableFetcher):
            def fetch(self, url: str, size: int, sha256: str) -> bytes:
                calls.append(url)
                if len(calls) == 4:
                    done.set()
                return super().fetch(url, size, sha256)

        bg_store = ComparativeBundleStore(
            catalog,
            table_fetcher=CountingFetcher(fetcher.blobs),
            zip_reader=RemoteZipReader(transport=range_transport),
        )
        bg_store.start()
        try:
            assert done.wait(timeout=5)
            # Idempotent repeated start() spawns no duplicate thread.
            warmer = bg_store._warmer
            bg_store.start()
            assert bg_store._warmer is warmer
            assert warmer is not None
            warmer.join(timeout=5)
            assert len(calls) == 4
            assert range_transport.calls == []
        finally:
            bg_store.close()

        # Partial failure in one panel does not stop warming remaining panels.
        pv_sel_url = next(
            f.url for f in pv_manifest.files if f.role == GENE_SELECTION_TABLE_ROLE
        )
        fail_fetcher = FakeTableFetcher(fetcher.blobs)
        fail_fetcher.broken.add(pv_sel_url)
        iso_store = ComparativeBundleStore(
            catalog,
            table_fetcher=fail_fetcher,
            zip_reader=RemoteZipReader(transport=range_transport),
        )
        iso_store.start()
        try:
            assert iso_store._warmer is not None
            iso_store._warmer.join(timeout=5)
            # plasmodium-genus still warmed cleanly despite p-vivax failing.
            assert iso_store.list_orthogroups("plasmodium-genus") is not None
        finally:
            iso_store.close()

    def test_gene_catalog_existing_gene_uids_with_duckdb(
        self, tmp_path: Path, gene_snapshot_path: Path
    ) -> None:
        uid_present = gene_uid(PF3D7, "PF3D7_1133400")
        uid_dropped = gene_uid(PF3D7, "PF3D7_0105400")
        uid_absent = gene_uid(PVP01, "PVP01_9999999")

        svc = altered_snapshot(
            tmp_path,
            gene_snapshot_path,
            "UPDATE gene SET present = FALSE WHERE locus_tag = 'PF3D7_0105400'",
        )
        try:
            # Exceed batch limit (500) to verify chunked IN (...) querying.
            filler = [uuid.uuid4() for _ in range(1100)]
            assert svc.existing_gene_uids(
                [*filler, uid_present, uid_dropped, uid_absent]
            ) == {uid_present}
            assert svc.existing_gene_uids([]) == set()

            # Query exception degrades cleanly to empty set.
            class _BrokenCon:
                def cursor(self):
                    raise RuntimeError("duckdb error")

                def close(self):
                    pass

            real_con = svc._con
            try:
                svc._con = _BrokenCon()  # type: ignore[assignment]
                assert svc.existing_gene_uids([uid_present]) == set()
            finally:
                svc._con = real_con
        finally:
            svc.close()

        # Closed service and loading service (_con is None) both return empty set.
        assert svc.existing_gene_uids([uid_present]) == set()
        loading = GeneCatalogService.pinned(
            tmp_path / "missing-pin.json", tmp_path, "https://brc-analytics.org"
        )
        assert loading.existing_gene_uids([uid_present]) == set()

    def test_member_download_returns_503_on_zip_error(
        self, two_panel: TwoPanelFixture
    ) -> None:
        two_panel.range_transport.fail_next = "corral4 timeout"
        client = _make_client(two_panel.catalog, two_panel.store, FakeGeneCatalog())
        resp = client.get(
            f"/api/v1/assets/files/bundles/{two_panel.pv_manifest.bundle_id}"
            "/members/genes/OG000001.json.gz"
        )
        assert resp.status_code == 503
        assert "corral4" not in resp.json()["detail"]

    def test_sibling_gene_reuses_cached_report_and_cross_panel_bundle_id_404s(
        self, two_panel: TwoPanelFixture
    ) -> None:
        catalog = two_panel.catalog
        store = two_panel.store
        range_transport = two_panel.range_transport
        genus_manifest = two_panel.genus_manifest
        uid_ref = gene_uid(PVP01, "PVP01_0104700")
        uid_sali = gene_uid(SALI, "PVX_001000")
        client = _make_client(catalog, store, FakeGeneCatalog([uid_ref]))

        r1 = client.get(f"/api/v1/genes/{uid_ref}/selection")
        assert r1.status_code == 200
        zip_calls_after_first = len(range_transport.calls)
        assert zip_calls_after_first > 0

        # Sibling gene in the same OG reuses the cached drawer report (0 new ZIP reads)
        # while framing assembly/locusTag/geneUid for the sibling.
        r2 = client.get(f"/api/v1/genes/{uid_sali}/selection")
        assert r2.status_code == 200
        assert len(range_transport.calls) == zip_calls_after_first
        assert r2.json()["assembly"] == SALI
        assert r2.json()["locusTag"] == "PVX_001000"
        assert r2.json()["geneUid"] == str(uid_sali)

        # Passing genus panel's bundle_id to p-vivax orthogroups -> 404
        assert (
            client.get(
                "/api/v1/assets/panels/p-vivax/orthogroups",
                params={"bundle_id": genus_manifest.bundle_id},
            ).status_code
            == 404
        )
        # Explicit bundle_id on gene selection pins the requested panel bundle.
        r_pin = client.get(
            f"/api/v1/genes/{uid_ref}/selection",
            params={"bundle_id": genus_manifest.bundle_id},
        )
        assert r_pin.status_code == 200
        assert r_pin.json()["bundleId"] == genus_manifest.bundle_id
        assert r_pin.json()["panelId"] == "plasmodium-genus"

        # Invalid panel / orthogroup identifiers -> 404 (not 422 echoing input)
        assert (
            client.get("/api/v1/assets/panels/BAD_SLUG/orthogroups").status_code == 404
        )
        assert (
            client.get(
                "/api/v1/assets/panels/p-vivax/orthogroups/bad og/selection"
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/v1/genes/{uid_ref}/selection", params={"panel": "BAD_SLUG"}
            ).status_code
            == 404
        )

    def test_stale_composition_panel_bundle_still_serves_using_manifest_snapshot(
        self, two_panel: TwoPanelFixture
    ) -> None:
        fetcher = two_panel.fetcher
        range_transport = two_panel.range_transport
        pv_manifest = two_panel.pv_manifest
        # Panel YAML evolves to add a 3rd member after pv_manifest was published.
        evolved_panel = PanelDefinition(
            id="p-vivax",
            title="P. vivax strain panel (expanded)",
            rank="species",
            reference_assembly=PVP01,
            members=[
                PanelMember(accession=PVP01, label="PvP01"),
                PanelMember(accession=SALI, label="SalI"),
                PanelMember(accession=PKNOWLESI, label="Pknowlesi"),
            ],
        )
        catalog = AssetCatalog([pv_manifest], panels=PanelRegistry([evolved_panel]))
        store = ComparativeBundleStore(
            catalog,
            table_fetcher=FakeTableFetcher(fetcher.blobs),
            zip_reader=RemoteZipReader(transport=range_transport),
        )
        client = _make_client(catalog, store, FakeGeneCatalog())
        resp = client.get("/api/v1/assets/panels/p-vivax/orthogroups")
        assert resp.status_code == 200
        body = resp.json()
        assert body["isCurrentComposition"] is False
        assert body["total"] == 2

    def test_store_report_byte_budget_eviction_and_admission_limit(
        self, two_panel: TwoPanelFixture
    ) -> None:
        from app.services.comparative_tables import estimate_report_memory_bytes

        catalog = two_panel.catalog
        base_store = two_panel.store
        fetcher = two_panel.fetcher
        report_1 = base_store.get_orthogroup_selection("p-vivax", "OG000001")
        report_2 = base_store.get_orthogroup_selection("p-vivax", "OG000002")
        assert report_1 is not None and report_2 is not None
        weight_1 = estimate_report_memory_bytes(report_1)
        weight_2 = estimate_report_memory_bytes(report_2)

        # Capacity fits either report alone, not both together -> OG000002 evicts OG1.
        range_transport = MemoryRangeTransport(fetcher.blobs)
        budgeted = ComparativeBundleStore(
            catalog,
            table_fetcher=FakeTableFetcher(fetcher.blobs),
            zip_reader=RemoteZipReader(transport=range_transport),
            max_cached_reports=256,
            max_cached_report_bytes=max(weight_1, weight_2) + 128,
        )
        assert budgeted.get_orthogroup_selection("p-vivax", "OG000001") is not None
        assert budgeted._report_cache.cached_count == 1
        assert budgeted._report_cache.inflight_count == 0
        calls_after_og1 = len(range_transport.calls)

        assert budgeted.get_orthogroup_selection("p-vivax", "OG000002") is not None
        assert budgeted._report_cache.cached_count == 1
        assert len(range_transport.calls) > calls_after_og1

        # OG000001 was evicted by byte budget, so requesting it reloads from ZIP.
        calls_before_reload = len(range_transport.calls)
        assert budgeted.get_orthogroup_selection("p-vivax", "OG000001") is not None
        assert len(range_transport.calls) > calls_before_reload
        assert budgeted._report_cache.inflight_count == 0

        # Admission cap rejects oversized parsed reports.
        strict_store = ComparativeBundleStore(
            catalog,
            table_fetcher=FakeTableFetcher(fetcher.blobs),
            zip_reader=RemoteZipReader(transport=MemoryRangeTransport(fetcher.blobs)),
            max_report_entry_bytes=512,
        )
        with pytest.raises(ComparativeBundleUnavailable, match="admission limit"):
            strict_store.get_orthogroup_selection("p-vivax", "OG000001")

    def test_store_index_lru_failure_ttl_single_flight_and_cache_immutability(
        self, two_panel: TwoPanelFixture
    ) -> None:
        import threading

        now = [50.0]
        catalog = two_panel.catalog
        fetcher = two_panel.fetcher
        pv_manifest = two_panel.pv_manifest
        tf = FakeTableFetcher(fetcher.blobs)
        pv_sel_url = next(
            f.url for f in pv_manifest.files if f.role == GENE_SELECTION_TABLE_ROLE
        )
        tf.broken.add(pv_sel_url)

        store = ComparativeBundleStore(
            catalog,
            table_fetcher=tf,
            zip_reader=RemoteZipReader(transport=MemoryRangeTransport(fetcher.blobs)),
            max_cached_indexes=1,
            failure_ttl=30.0,
            clock=lambda: now[0],
        )

        # Index failure caches within TTL, then recovers after TTL expiry.
        with pytest.raises(ComparativeBundleUnavailable):
            store.list_orthogroups("p-vivax")
        calls_after_fail = len(tf.calls)
        with pytest.raises(ComparativeBundleUnavailable):
            store.list_orthogroups("p-vivax")
        assert len(tf.calls) == calls_after_fail

        tf.broken.clear()
        now[0] += 31.0
        assert store.list_orthogroups("p-vivax") is not None

        # 1-slot index LRU evicts p-vivax when plasmodium-genus loads.
        assert store.list_orthogroups("plasmodium-genus") is not None
        calls_before_evict_reload = len(tf.calls)
        assert store.list_orthogroups("p-vivax") is not None
        assert len(tf.calls) == calls_before_evict_reload + 2

        # Concurrent single-flight report load runs ZIP read once.
        gate = threading.Barrier(4)
        results: List[str] = []
        rt = MemoryRangeTransport(fetcher.blobs)
        conc_store = ComparativeBundleStore(
            catalog,
            table_fetcher=FakeTableFetcher(fetcher.blobs),
            zip_reader=RemoteZipReader(transport=rt),
        )

        def worker() -> None:
            gate.wait()
            rep = conc_store.get_orthogroup_selection("p-vivax", "OG000001")
            assert rep is not None
            results.append(rep.bundle_id)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        assert len(results) == 4
        # 1 tail/CD fetch + 1 entry fetch across all 4 concurrent callers.
        assert len(rt.calls) == 2

        # Cross-request cache immutability on no-reference genus panel:
        # gene selection sets focal gene + alternatives without mutating base report.
        uid_shared = gene_uid(PVP01, "PVP01_0104700")
        gene_rep = conc_store.get_gene_selection(
            uid_shared, panel_id="plasmodium-genus"
        )
        assert gene_rep is not None
        assert gene_rep.assembly == PVP01
        assert gene_rep.locus_tag == "PVP01_0104700"
        assert gene_rep.alternatives

        og_rep = conc_store.get_orthogroup_selection("plasmodium-genus", "OG_GENUS_1")
        assert og_rep is not None
        assert og_rep.assembly is None
        assert og_rep.locus_tag is None
        assert og_rep.gene_uid is None
        assert og_rep.alternatives == []

    def test_pinned_gene_selection_avoids_scanning_other_panels_and_thrashing(
        self, two_panel: TwoPanelFixture
    ) -> None:
        import threading

        catalog = two_panel.catalog
        fetcher = two_panel.fetcher
        pv_manifest = two_panel.pv_manifest
        genus_manifest = two_panel.genus_manifest
        uid_shared = gene_uid(PVP01, "PVP01_0104700")

        # Two panels with max_cached_indexes=1: each pinned request must only fetch
        # the pinned panel's two tables, never the unpinned panel's tables.
        tf = FakeTableFetcher(fetcher.blobs)
        store = ComparativeBundleStore(
            catalog,
            table_fetcher=tf,
            zip_reader=RemoteZipReader(transport=MemoryRangeTransport(fetcher.blobs)),
            max_cached_indexes=1,
        )
        r1 = store.get_gene_selection(uid_shared, panel_id="p-vivax")
        assert r1 is not None and r1.panel_id == "p-vivax"
        assert len(tf.calls) == 2

        r2 = store.get_gene_selection(uid_shared, panel_id="plasmodium-genus")
        assert r2 is not None and r2.panel_id == "plasmodium-genus"
        assert len(tf.calls) == 4  # 2 + 2 (never 4 + 4)

        # After warming, unpinned lookups resolve alternatives via lightweight lookup
        # without re-fetching evicted full indexes for non-selected panels.
        store._warm_all_panels()
        calls_after_warm = len(tf.calls)
        r_unpinned = store.get_gene_selection(uid_shared)
        assert r_unpinned is not None and r_unpinned.panel_id == "p-vivax"
        assert len(r_unpinned.alternatives) == 3
        # Only p-vivax (the selected evicted winner) reloaded; genus stayed in lookup.
        assert len(tf.calls) == calls_after_warm + 2

        # Slow unrelated panel must not delay pinned ?panel= or ?bundle_id= requests.
        pv_sel_url = next(
            f.url for f in pv_manifest.files if f.role == GENE_SELECTION_TABLE_ROLE
        )
        gate = threading.Event()

        class SlowUnrelatedFetcher(FakeTableFetcher):
            def fetch(self, url: str, size: int, sha256: str) -> bytes:
                if url == pv_sel_url:
                    assert gate.wait(timeout=5)
                return super().fetch(url, size, sha256)

        slow_store = ComparativeBundleStore(
            catalog,
            table_fetcher=SlowUnrelatedFetcher(fetcher.blobs),
            zip_reader=RemoteZipReader(transport=MemoryRangeTransport(fetcher.blobs)),
        )
        res_pinned = slow_store.get_gene_selection(
            uid_shared, bundle_id=genus_manifest.bundle_id
        )
        assert res_pinned is not None
        assert res_pinned.panel_id == "plasmodium-genus"
        gate.set()

    def test_rejects_dotdot_orthogroup_id_and_non_comparative_member_404(
        self, two_panel: TwoPanelFixture
    ) -> None:
        catalog = two_panel.catalog
        store = two_panel.store
        pv_manifest = two_panel.pv_manifest
        gene_catalog = FakeGeneCatalog(set())
        client = _make_client(catalog, store, gene_catalog)
        uid_pvp = gene_uid(PVP01, "PVP01_0104700")

        r_og = client.get("/api/v1/assets/panels/p-vivax/orthogroups/OG..1/selection")
        assert r_og.status_code == 404
        assert r_og.json()["detail"] == "Not an orthogroup id"

        r_gene = client.get(f"/api/v1/genes/{uid_pvp}/selection?orthogroup=OG..1")
        assert r_gene.status_code == 404
        assert r_gene.json()["detail"] == "Not an orthogroup id"

        # Existing panel bundle missing a comparative-bundle ZIP reports
        # missing archive member rather than falsely claiming no such bundle.
        no_zip = pv_manifest.model_copy(
            update={
                "bundle_id": "nozip-bundle-v1",
                "files": [
                    f for f in pv_manifest.files if f.role != COMPARATIVE_ARCHIVE_ROLE
                ],
            }
        )
        asm_bundle = pv_manifest.model_copy(
            update={
                "bundle_id": "asm-bundle-v1",
                "subject": Subject(assembly=PVP01),
            }
        )
        pv_panel = catalog.panel_definition("p-vivax")
        assert pv_panel is not None
        mixed_catalog = AssetCatalog(
            [pv_manifest, no_zip, asm_bundle],
            panels=PanelRegistry([pv_panel]),
        )
        mixed_client = _make_client(
            mixed_catalog,
            ComparativeBundleStore(
                mixed_catalog,
                table_fetcher=store._table_fetcher,
                zip_reader=store._zip_reader,
            ),
            gene_catalog,
        )

        for bid in (no_zip.bundle_id, asm_bundle.bundle_id):
            resp = mixed_client.get(
                f"/api/v1/assets/files/bundles/{bid}/members/genes/OG000001.json.gz"
            )
            assert resp.status_code == 404
            assert resp.json()["detail"] == "No such archive member"

        unknown = mixed_client.get(
            "/api/v1/assets/files/bundles/does-not-exist/members/genes/OG000001.json.gz"
        )
        assert unknown.status_code == 404
        assert unknown.json()["detail"] == "No such bundle"

    def test_galaxy_table_fetcher_verifies_bytes_and_wraps_errors(self) -> None:
        from app.services.comparative_tables import GalaxyTableFetcher

        body = b"orthogroup_id\tlabel\nOG1\tCORE\n"
        digest = _sha256(body)
        mode = ["ok"]

        def handler(request: httpx.Request) -> httpx.Response:
            if mode[0] == "ok":
                return httpx.Response(200, stream=httpx.ByteStream(body))
            if mode[0] == "short":
                return httpx.Response(200, stream=httpx.ByteStream(body[:-3]))
            if mode[0] == "wrong":
                return httpx.Response(200, stream=httpx.ByteStream(b"X" * len(body)))
            if mode[0] == "404":
                return httpx.Response(404, stream=httpx.ByteStream(b"missing"))
            raise httpx.ConnectError("offline")

        fetcher = GalaxyTableFetcher(
            max_bytes=64, transport=httpx.MockTransport(handler)
        )
        url = "https://usegalaxy.org/api/datasets/table/display"
        assert fetcher.fetch(url, len(body), digest) == body

        with pytest.raises(ComparativeBundleUnavailable, match="exceeds limit"):
            fetcher.fetch(url, 65, digest)

        for bad_mode, msg in (
            ("short", "downloaded"),
            ("wrong", "sha256 mismatch"),
            ("404", "404"),
            ("err", "offline"),
        ):
            mode[0] = bad_mode
            with pytest.raises(ComparativeBundleUnavailable, match=msg):
                fetcher.fetch(url, len(body), digest)

    def test_drawer_attributions_adaptation(self, two_panel: TwoPanelFixture) -> None:
        fetcher = two_panel.fetcher
        pv_manifest = two_panel.pv_manifest
        fetcher.blobs["https://example.org/attr.json.gz"] = _make_drawer_payload(
            "OG000001",
            "PVP01_0104700",
            attributions={
                "1": {
                    "site_0indexed": 0,
                    "site_1indexed": 1,
                    "predicted_lrt": 17.8,
                    "consensus_codon": "ATG",
                    "consensus_aa": "M",
                    "num_mutated_taxa": 2,
                    "driving_species": [
                        {
                            "taxon": "PvP01",
                            "taxon_index": 0,
                            "observed_codon": "ACG",
                            "observed_aa": "T",
                            "consensus_codon": "ATG",
                            "consensus_aa": "M",
                            "delta_lrt": 11.4,
                            "pct_signal_explained": 64.0,
                            "mean_patristic_depth": 0.125,
                        }
                    ],
                    "when_selection_occurred": {
                        "evolutionary_epoch": "recent",
                        "mode_of_adaptation": "tip",
                        "weighted_patristic_depth": 0.125,
                        "tree_depth_ratio": 0.35,
                    },
                },
                "2": {
                    "site_0indexed": 1,
                    "site_1indexed": 2,
                    "predicted_lrt": 3.5,
                    "consensus_codon": "GGT",
                    "consensus_aa": "G",
                    "num_mutated_taxa": 1,
                    "driving_species": None,
                },
            },
        )
        index = build_panel_index(
            pv_manifest,
            fetcher.blobs[
                next(
                    f.url
                    for f in pv_manifest.files
                    if f.role == GENE_SELECTION_TABLE_ROLE
                )
            ],
            "gene_selection.tsv",
            fetcher.blobs[
                next(f.url for f in pv_manifest.files if f.role == ORTHOLOG_TABLE_ROLE)
            ],
            "ortholog_table.tsv.gz",
        )
        og = index.by_og_id["OG000001"]
        drawer_gz = fetcher.blobs["https://example.org/attr.json.gz"]
        report = build_comparative_selection_report(
            pv_manifest,
            "P. vivax strain panel",
            og,
            gzip.decompress(drawer_gz),
            report_member_path="genes/OG000001.json.gz",
        )
        assert report.attribution_enabled is True
        assert set(report.attributions.keys()) == {"1", "2"}
        site1 = report.attributions["1"]
        assert site1.driving_species[0].taxon == "PvP01"
        assert site1.driving_species[0].mean_patristic_depth == 0.125
        assert site1.when_selection_occurred is not None
        assert site1.when_selection_occurred.evolutionary_epoch == "recent"
        assert site1.when_selection_occurred.tree_depth_ratio == 0.35
        assert report.attributions["2"].driving_species == []

        # Explicit attribution_enabled=False overrides inferred presence.
        disabled_gz = _make_drawer_payload(
            "OG000001",
            "PVP01_0104700",
            attributions={
                "1": json.loads(gzip.decompress(drawer_gz))["attributions"]["1"]
            },
            attribution_enabled=False,
        )
        disabled = build_comparative_selection_report(
            pv_manifest,
            "P. vivax strain panel",
            og,
            gzip.decompress(disabled_gz),
            report_member_path="genes/OG000001.json.gz",
        )
        assert disabled.attribution_enabled is False

    def test_comparative_bundle_dependency_singleton_and_lifespan_nonblocking(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        import threading
        from unittest.mock import AsyncMock, MagicMock

        from app import main
        from app.core import dependencies
        from app.core.config import get_settings

        get_settings.cache_clear()
        dependencies.reset_all_services()
        try:
            a = dependencies.get_comparative_bundles()
            b = dependencies.get_comparative_bundles()
            assert a is b
            dependencies.reset_all_services()
            assert dependencies.get_comparative_bundles() is not a
        finally:
            dependencies.reset_all_services()

        for name in ("assemblies.json", "organisms.json", "workflows.json"):
            (tmp_path / name).write_text("[]")
        monkeypatch.setenv("CATALOG_PATH", str(tmp_path))

        fake_cache = MagicMock()
        fake_cache.clear_caches = AsyncMock(return_value=0)
        fake_cache.close = AsyncMock()
        fake_auth = MagicMock()
        fake_auth.close = AsyncMock()
        monkeypatch.setattr(
            main, "get_cache_service", MagicMock(return_value=fake_cache)
        )
        monkeypatch.setattr(main, "get_auth_service", MagicMock(return_value=fake_auth))

        async def noop_kmindex() -> None:
            return None

        monkeypatch.setattr(main, "warm_kmindex_indexes", noop_kmindex)

        warm_started = threading.Event()
        release_warm = threading.Event()
        fx = _setup_two_panel_fixture()

        class BlockingFetcher(FakeTableFetcher):
            def fetch(self, url: str, size: int, sha256: str) -> bytes:
                warm_started.set()
                release_warm.wait(timeout=5)
                return super().fetch(url, size, sha256)

        blocking_store = ComparativeBundleStore(
            fx.catalog,
            table_fetcher=BlockingFetcher(fx.fetcher.blobs),
            zip_reader=RemoteZipReader(transport=fx.range_transport),
        )
        monkeypatch.setattr(main, "get_comparative_bundles", lambda: blocking_store)

        try:
            app = main.create_app()
            with TestClient(app) as client:
                assert warm_started.wait(timeout=5)
                assert client.get("/api/v1/version").status_code == 200
            assert blocking_store._stop.is_set()
        finally:
            release_warm.set()
            if blocking_store._warmer is not None:
                blocking_store._warmer.join(timeout=5)
            get_settings.cache_clear()
            dependencies.reset_all_services()

    def test_table_parsing_edges_and_drawer_json_validation(
        self, two_panel: TwoPanelFixture
    ) -> None:
        from app.services.comparative_tables import (
            _opt_float,
            _opt_int,
            normalize_gene_id,
        )

        pv_manifest = two_panel.pv_manifest
        sel_url = next(
            f.url for f in pv_manifest.files if f.role == GENE_SELECTION_TABLE_ROLE
        )
        sel_bytes = two_panel.fetcher.blobs[sel_url]

        # Numeric parsing and double-underscore Liftoff guard.
        assert _opt_int(" 12.0 ", "codon_count") == 12
        assert _opt_int("-", "codon_count") is None
        assert _opt_float("  ", "clique") is None
        with pytest.raises(ComparativeBundleUnavailable, match="invalid integer"):
            _opt_int("12.5", "codon_count")
        for bad in ("NaN", "inf", "-inf"):
            with pytest.raises(ComparativeBundleUnavailable, match="invalid integer"):
                _opt_int(bad, "codon_count")
            with pytest.raises(ComparativeBundleUnavailable, match="non-finite"):
                _opt_float(bad, "clique")
        assert normalize_gene_id("gene__1") == "gene__1"

        # BOM, lowercase/uppercase `og`/`OG` aliases, and collapsed duplicate pairs.
        bom_orth = (
            "\ufeffOG\tPvP01\tSalI\nOG000001\tPVP01_0104700|PVP01_0104700.1\t-\n"
        ).encode("utf-8")
        idx_bom = build_panel_index(
            pv_manifest,
            sel_bytes,
            "gene_selection.tsv",
            bom_orth,
            "ortholog_table.tsv",
        )
        assert [m.locus_tag for m in idx_bom.by_og_id["OG000001"].members] == [
            "PVP01_0104700"
        ]

        # OG lowercase alias also works.
        og_lower = "og\tPvP01\nOG000001\tPVP01_0104700\n".encode("utf-8")
        idx_lower = build_panel_index(
            pv_manifest,
            sel_bytes,
            "gene_selection.tsv",
            og_lower,
            "ortholog_table.tsv",
        )
        assert len(idx_lower.by_og_id["OG000001"].members) == 1

        # Zero matching panel columns, duplicate OG, invalid gzip, invalid UTF-8,
        # and max_rows limit.
        with pytest.raises(ComparativeBundleUnavailable, match="match none"):
            build_panel_index(
                pv_manifest,
                sel_bytes,
                "gene_selection.tsv",
                b"orthogroup_id\tOtherSpecies\nOG000001\tg1\n",
                "ortholog_table.tsv",
            )
        with pytest.raises(
            ComparativeBundleUnavailable, match="duplicate orthogroup_id"
        ):
            build_panel_index(
                pv_manifest,
                sel_bytes,
                "gene_selection.tsv",
                b"orthogroup_id\tPvP01\nOG000001\tA\nOG000001\tB\n",
                "ortholog_table.tsv",
            )
        with pytest.raises(ComparativeBundleUnavailable, match="invalid gzip"):
            build_panel_index(
                pv_manifest,
                sel_bytes,
                "gene_selection.tsv",
                b"not-gzip",
                "ortholog_table.tsv.gz",
            )
        with pytest.raises(ComparativeBundleUnavailable, match="UTF-8"):
            build_panel_index(
                pv_manifest,
                sel_bytes,
                "gene_selection.tsv",
                b"\xff\xfeorthogroup_id\tPvP01\n",
                "ortholog_table.tsv",
            )
        with pytest.raises(ComparativeBundleUnavailable, match="exceeds 1 rows"):
            build_panel_index(
                pv_manifest,
                sel_bytes,
                "gene_selection.tsv",
                b"orthogroup_id\tPvP01\nOG000001\tA\n",
                "ortholog_table.tsv",
                max_rows=1,
            )

        # Drawer JSON adaptation edges: codon_count mismatch, Infinity/-Infinity,
        # non-dict, schema-invalid, bool->float rejection, focal & filter fallback.
        og_no_ref = idx_bom.by_og_id["OG000001"]
        no_ref_og = type(og_no_ref)(
            **{
                **{
                    k: getattr(og_no_ref, k)
                    for k in og_no_ref.__dataclass_fields__
                    if k != "ref_gene_id"
                },
                "ref_gene_id": None,
            }
        )
        rep = build_comparative_selection_report(
            pv_manifest,
            "P. vivax strain panel",
            no_ref_og,
            gzip.decompress(_make_drawer_payload("OG000001", None)),
            report_member_path="genes/OG000001.json.gz",
        )
        assert rep.locus_tag == "PVP01_0104700"
        assert rep.filter_enabled is True

        no_mask = json.loads(
            gzip.decompress(_make_drawer_payload("OG000001", None)).decode("utf-8")
        )
        no_mask["artifacts_masked"] = []
        rep_clean = build_comparative_selection_report(
            pv_manifest,
            "P. vivax strain panel",
            no_ref_og,
            json.dumps(no_mask).encode("utf-8"),
            report_member_path="genes/OG000001.json.gz",
        )
        assert rep_clean.filter_enabled is False

        bad_drawer_cases = [
            (
                b'{"orthogroupId": "OG000001", "codon_count": 5, "sites": []}',
                "codon_count",
            ),
            (
                b'{"sites": [{"site": 1, "hyphaeon_lrt": Infinity,'
                b' "p_value": 0.1, "q_value": 0.1}]}',
                "non-finite",
            ),
            (
                b'{"sites": [{"site": 1, "hyphaeon_lrt": -Infinity,'
                b' "p_value": 0.1, "q_value": 0.1}]}',
                "non-finite",
            ),
            (b"[]", "must be a JSON object"),
            (b'{"sites": [{"site": 0}]}', "failed validation"),
            (
                b'{"sites": [{"site": 1, "hyphaeon_lrt": true,'
                b' "p_value": 0.1, "q_value": 0.1}]}',
                "failed validation",
            ),
            (
                b'{"runtime_sec": true, "sites": []}',
                "failed validation",
            ),
        ]
        for raw_json, msg in bad_drawer_cases:
            with pytest.raises(ComparativeBundleUnavailable, match=msg):
                build_comparative_selection_report(
                    pv_manifest,
                    "P. vivax strain panel",
                    og_no_ref,
                    raw_json,
                    report_member_path="genes/OG000001.json.gz",
                )

    def test_orthogroup_query_pagination_msa_archive_and_member_path_edges(
        self, two_panel: TwoPanelFixture
    ) -> None:
        from app.services.comparative_bundles import (
            ComparativeMemberNotFound,
            _detect_archive_prefix,
            _validate_logical_member_path,
        )
        from app.services.remote_zip import RemoteZipIndex, ZipEntry

        client = _make_client(two_panel.catalog, two_panel.store, FakeGeneCatalog())

        # Search by orthogroup_id, ref_gene_id, whitespace q, offset >= total, and 422.
        assert [
            o["orthogroupId"]
            for o in client.get(
                "/api/v1/assets/panels/p-vivax/orthogroups", params={"q": "OG000001"}
            ).json()["orthogroups"]
        ] == ["OG000001"]
        assert [
            o["orthogroupId"]
            for o in client.get(
                "/api/v1/assets/panels/p-vivax/orthogroups", params={"q": "PVP01_0200"}
            ).json()["orthogroups"]
        ] == ["OG000002"]
        assert (
            client.get(
                "/api/v1/assets/panels/p-vivax/orthogroups", params={"q": "   "}
            ).json()["total"]
            == 2
        )
        past = client.get(
            "/api/v1/assets/panels/p-vivax/orthogroups", params={"offset": 99}
        )
        assert past.status_code == 200
        assert past.json()["orthogroups"] == []
        assert past.json()["total"] == 2
        for bad_params in ({"offset": -1}, {"limit": 0}, {"limit": 201}):
            assert (
                client.get(
                    "/api/v1/assets/panels/p-vivax/orthogroups", params=bad_params
                ).status_code
                == 422
            )

        # Member path validation edge cases and valid manifest.json / tables/ TSV.
        for bad_path in (
            "genes/a\x00b.json",
            "genes\\a.json",
            "/genes/a.json",
            "genes//a.json",
            "genes/.hidden",
            "genes/sub/a.json",
            "scripts/a.sh",
        ):
            with pytest.raises(ComparativeMemberNotFound):
                _validate_logical_member_path(bad_path)

        m_resp = client.get(
            f"/api/v1/assets/files/bundles/{two_panel.pv_manifest.bundle_id}/members/manifest.json"
        )
        assert m_resp.status_code == 200
        assert m_resp.headers["content-type"].startswith("application/json")

        # Single-root archive prefix without manifest.json vs flat/multi-root.
        def _fake_index(names: Iterable[str]) -> RemoteZipIndex:
            return RemoteZipIndex(
                bundle_id="b1",
                total_size=100,
                etag='"e"',
                last_modified=None,
                cd_offset=50,
                entries={
                    n: ZipEntry(
                        name=n,
                        compression=0,
                        compressed_size=0,
                        uncompressed_size=0,
                        crc32=0,
                        flags=0,
                        local_header_offset=0,
                    )
                    for n in names
                },
            )

        assert (
            _detect_archive_prefix(
                _fake_index(["bundle_v1/genes/OG1.json.gz", "bundle_v1/msa/OG1.fa"])
            )
            == "bundle_v1/"
        )
        assert (
            _detect_archive_prefix(_fake_index(["genes/OG1.json.gz", "msa/OG1.fa"]))
            == ""
        )
        assert (
            _detect_archive_prefix(
                _fake_index(["root_a/genes/OG1.json.gz", "root_b/msa/OG1.fa"])
            )
            == ""
        )

        # MSA suffix resolution (.fasta, .fa.gz, .fasta.gz), tables TSV, and non-ZIP.
        pv_manifest = two_panel.pv_manifest
        pv_panel = two_panel.catalog.panel_definition("p-vivax")
        assert pv_panel is not None
        for suffix in (".fasta", ".fa.gz", ".fasta.gz"):
            alt_zip = _build_zip(
                {
                    "genes/OG000001.json.gz": _make_drawer_payload(
                        "OG000001", "PVP01_0104700"
                    ),
                    f"msa/OG000001{suffix}": b">PvP01\nATG\n",
                    "tables/summary.tsv": b"og\tscore\nOG000001\t1.0\n",
                }
            )
            blobs = dict(two_panel.fetcher.blobs)
            arch = next(
                f for f in pv_manifest.files if f.role == COMPARATIVE_ARCHIVE_ROLE
            )
            blobs[arch.url] = alt_zip
            m_alt = pv_manifest.model_copy(
                update={
                    "bundle_id": f"pv-{suffix.strip('.')}",
                    "files": [
                        f.model_copy(
                            update={"size": len(alt_zip), "sha256": _sha256(alt_zip)}
                        )
                        if f.role == COMPARATIVE_ARCHIVE_ROLE
                        else f
                        for f in pv_manifest.files
                    ],
                }
            )
            cat_alt = AssetCatalog([m_alt], panels=PanelRegistry([pv_panel]))
            st_alt = ComparativeBundleStore(
                cat_alt,
                table_fetcher=FakeTableFetcher(blobs),
                zip_reader=RemoteZipReader(transport=MemoryRangeTransport(blobs)),
            )
            alt_client = _make_client(cat_alt, st_alt, FakeGeneCatalog())
            sel = alt_client.get(
                "/api/v1/assets/panels/p-vivax/orthogroups/OG000001/selection"
            )
            assert sel.status_code == 200
            assert sel.json()["downloads"]["msaFasta"].endswith(
                f"/members/msa/OG000001{suffix}"
            )
            tsv_resp = alt_client.get(
                f"/api/v1/assets/files/bundles/{m_alt.bundle_id}/members/tables/summary.tsv"
            )
            assert tsv_resp.status_code == 200
            assert "text/tab-separated-values" in tsv_resp.headers["content-type"]

        non_zip_m = pv_manifest.model_copy(
            update={
                "bundle_id": "tarball-bundle",
                "files": [
                    f.model_copy(
                        update={"filename": "bundle.tar.gz", "datatype": "tabular"}
                    )
                    if f.role == COMPARATIVE_ARCHIVE_ROLE
                    else f
                    for f in pv_manifest.files
                ],
            }
        )
        nz_cat = AssetCatalog([non_zip_m], panels=PanelRegistry([pv_panel]))
        nz_client = _make_client(
            nz_cat,
            ComparativeBundleStore(
                nz_cat,
                table_fetcher=FakeTableFetcher(two_panel.fetcher.blobs),
                zip_reader=RemoteZipReader(transport=two_panel.range_transport),
            ),
            FakeGeneCatalog(),
        )
        assert (
            nz_client.get(
                "/api/v1/assets/panels/p-vivax/orthogroups/OG000001/selection"
            ).status_code
            == 503
        )
        assert (
            nz_client.get(
                f"/api/v1/assets/files/bundles/{non_zip_m.bundle_id}/members/genes/OG000001.json.gz"
            ).status_code
            == 503
        )

    def test_multi_panel_selector_precedence_and_pinning_edges(
        self, two_panel: TwoPanelFixture
    ) -> None:
        from app.models.selection import SelectionAlternative

        uid_shared = gene_uid(PVP01, "PVP01_0104700")
        pv_manifest = two_panel.pv_manifest
        genus_manifest = two_panel.genus_manifest

        # Broken narrower species panel falls back to healthy genus panel.
        broken_fetcher = FakeTableFetcher(two_panel.fetcher.blobs)
        pv_sel_url = next(
            f.url for f in pv_manifest.files if f.role == GENE_SELECTION_TABLE_ROLE
        )
        broken_fetcher.broken.add(pv_sel_url)
        fallback_store = ComparativeBundleStore(
            two_panel.catalog,
            table_fetcher=broken_fetcher,
            zip_reader=RemoteZipReader(
                transport=MemoryRangeTransport(two_panel.fetcher.blobs)
            ),
        )
        fb_client = _make_client(two_panel.catalog, fallback_store, FakeGeneCatalog())
        fb_resp = fb_client.get(f"/api/v1/genes/{uid_shared}/selection")
        assert fb_resp.status_code == 200
        assert fb_resp.json()["panelId"] == "plasmodium-genus"

        # Pinning a historical non-latest v1 ?bundle_id= keeps latest v2 and pinned v1
        # distinct in alternatives[], without duplicating v2.
        pv_panel = two_panel.catalog.panel_definition("p-vivax")
        genus_panel = two_panel.catalog.panel_definition("plasmodium-genus")
        assert pv_panel is not None and genus_panel is not None
        pv_v2_zip = _build_zip(
            {
                "genes/OG000001.json.gz": _make_drawer_payload(
                    "OG000001", "PVP01_0104700", lrt_peak=99.0
                ),
                "genes/OG000002.json.gz": _make_drawer_payload(
                    "OG000002", "PVP01_0200100"
                ),
            }
        )
        pv_v2, pv_v2_blobs = _make_panel_bundle(
            panel_id="p-vivax",
            members=pv_panel.members,
            reference_assembly=PVP01,
            rank="species",
            version=2,
            published_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
            archive_bytes=pv_v2_zip,
            gene_sel_bytes=two_panel.fetcher.blobs[pv_sel_url],
            ortholog_bytes=two_panel.fetcher.blobs[
                next(f.url for f in pv_manifest.files if f.role == ORTHOLOG_TABLE_ROLE)
            ],
            invocation_id="3333333333333333",
        )
        all_blobs = {**two_panel.fetcher.blobs, **pv_v2_blobs}
        v_cat = AssetCatalog(
            [pv_manifest, pv_v2, genus_manifest],
            panels=PanelRegistry([pv_panel, genus_panel]),
        )
        v_store = ComparativeBundleStore(
            v_cat,
            table_fetcher=FakeTableFetcher(all_blobs),
            zip_reader=RemoteZipReader(transport=MemoryRangeTransport(all_blobs)),
        )
        v_client = _make_client(v_cat, v_store, FakeGeneCatalog())
        # Warm first so _gene_lookup contains latest panels (v2 + genus).
        v_store.list_orthogroups("p-vivax")
        v_store.list_orthogroups("plasmodium-genus")
        r_old = v_client.get(
            f"/api/v1/genes/{uid_shared}/selection",
            params={"bundle_id": pv_manifest.bundle_id},
        )
        assert r_old.status_code == 200
        old_data = r_old.json()
        assert old_data["bundleId"] == pv_manifest.bundle_id
        alt_ids = [
            (a["panelId"], a["orthogroupId"], a["bundleId"])
            for a in old_data["alternatives"]
        ]
        assert len(alt_ids) == len(set(alt_ids))
        assert ("p-vivax", "OG000001", pv_v2.bundle_id) in alt_ids
        assert ("p-vivax", "OG000001", pv_manifest.bundle_id) in alt_ids

        # Conflicting ?panel= + ?bundle_id=, wrong producer, bad/missing ?orthogroup=.
        assert (
            v_client.get(
                f"/api/v1/genes/{uid_shared}/selection",
                params={"panel": "p-vivax", "bundle_id": genus_manifest.bundle_id},
            ).status_code
            == 404
        )
        wrong_prod = pv_manifest.model_copy(
            update={
                "bundle_id": "other-prod-v1",
                "producer": ManifestProducer(id="other-producer", version=1),
            }
        )
        wp_cat = AssetCatalog([wrong_prod], panels=PanelRegistry([pv_panel]))
        wp_client = _make_client(
            wp_cat,
            ComparativeBundleStore(
                wp_cat,
                table_fetcher=FakeTableFetcher(all_blobs),
                zip_reader=RemoteZipReader(transport=MemoryRangeTransport(all_blobs)),
            ),
            FakeGeneCatalog(),
        )
        assert (
            wp_client.get(
                f"/api/v1/genes/{uid_shared}/selection",
                params={"bundle_id": wrong_prod.bundle_id},
            ).status_code
            == 404
        )
        assert (
            v_client.get(
                f"/api/v1/genes/{uid_shared}/selection",
                params={"orthogroup": "BAD OG"},
            ).status_code
            == 404
        )
        assert (
            v_client.get(
                f"/api/v1/genes/{uid_shared}/selection",
                params={"orthogroup": "OG_NONEXISTENT"},
            ).status_code
            == 404
        )

        # Equal-rank tie-breaking and rank ordering (species > clade > custom > None).
        ranked_manifests: List[BundleManifest] = []
        ranked_panels: List[PanelDefinition] = []
        ranked_blobs: Dict[str, bytes] = {}
        for idx_i, (pid, rank) in enumerate(
            [
                ("zeta-none", None),
                ("delta-custom", "custom"),
                ("gamma-clade", "clade"),
                ("beta-species", "species"),
                ("alpha-species", "species"),
            ]
        ):
            pdef = PanelDefinition(
                id=pid,
                title=pid,
                rank=rank,  # type: ignore[arg-type]
                reference_assembly=None,
                members=[
                    PanelMember(accession=PVP01, label="PvP01"),
                    PanelMember(accession=SALI, label="SalI"),
                ],
            )
            ranked_panels.append(pdef)
            zbytes = _build_zip(
                {"genes/OG1.json.gz": _make_drawer_payload("OG1", "PVP01_0104700")}
            )
            m, b = _make_panel_bundle(
                panel_id=pid,
                members=pdef.members,
                reference_assembly=None,
                rank=rank,  # type: ignore[arg-type]
                archive_bytes=zbytes,
                gene_sel_bytes=b"orthogroup_id\tlabel\nOG1\tCORE\n",
                ortholog_bytes=b"orthogroup_id\tPvP01\tSalI\nOG1\tPVP01_0104700\t-\n",
                ortholog_filename="ortholog_table.tsv",
                invocation_id=f"{idx_i + 1:016d}",
            )
            ranked_manifests.append(m)
            ranked_blobs.update(b)
        rk_cat = AssetCatalog(ranked_manifests, panels=PanelRegistry(ranked_panels))
        rk_store = ComparativeBundleStore(
            rk_cat,
            table_fetcher=FakeTableFetcher(ranked_blobs),
            zip_reader=RemoteZipReader(transport=MemoryRangeTransport(ranked_blobs)),
        )
        extra = SelectionAlternative(panel_id=None, bundle_id="single-gene-v1")
        rk_rep = rk_store.get_gene_selection(uid_shared, extra_alternatives=[extra])
        assert rk_rep is not None
        assert [a.panel_id for a in rk_rep.alternatives] == [
            "alpha-species",
            "beta-species",
            "gamma-clade",
            "delta-custom",
            "zeta-none",
            None,
        ]
        assert rk_rep.panel_id == "alpha-species"

        # ZIP error (503) and missing drawer entry (404) on /genes/{uid}/selection.
        two_panel.range_transport.fail_next = "corral4 timeout"
        err_client = _make_client(two_panel.catalog, two_panel.store, FakeGeneCatalog())
        assert (
            err_client.get(
                f"/api/v1/genes/{uid_shared}/selection", params={"panel": "p-vivax"}
            ).status_code
            == 503
        )
        missing_zip = _build_zip({"manifest.json": b"{}"})
        pv_arch = next(
            f for f in pv_manifest.files if f.role == COMPARATIVE_ARCHIVE_ROLE
        )
        miss_blobs = {**two_panel.fetcher.blobs, pv_arch.url: missing_zip}
        miss_pv = pv_manifest.model_copy(
            update={
                "files": [
                    f.model_copy(
                        update={
                            "size": len(missing_zip),
                            "sha256": _sha256(missing_zip),
                        }
                    )
                    if f.role == COMPARATIVE_ARCHIVE_ROLE
                    else f
                    for f in pv_manifest.files
                ]
            }
        )
        miss_cat = AssetCatalog([miss_pv], panels=PanelRegistry([pv_panel]))
        miss_client = _make_client(
            miss_cat,
            ComparativeBundleStore(
                miss_cat,
                table_fetcher=FakeTableFetcher(miss_blobs),
                zip_reader=RemoteZipReader(transport=MemoryRangeTransport(miss_blobs)),
            ),
            FakeGeneCatalog(),
        )
        assert (
            miss_client.get(f"/api/v1/genes/{uid_shared}/selection").status_code == 404
        )
