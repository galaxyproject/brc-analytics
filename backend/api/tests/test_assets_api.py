"""Tests for the asset API: the assembly and bundle routes, and the
resolver's three URL forms."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import main
from app.api.v1 import assets
from app.core import dependencies
from app.core.config import get_settings
from app.core.dependencies import get_asset_catalog, get_catalog_data
from app.services.asset_catalog import AssetCatalog
from app.services.catalog_data import CatalogData
from tests.test_asset_catalog import OTHER_ACCESSION, make_manifest
from tests.test_asset_models import ACCESSION

PREFIX = "/api/v1/assets"


@pytest.fixture
def versions():
    """Two runs of v1 and two of v2, published out of version order, so
    ranking by date alone would put v1-new first."""
    return {
        "v1-old": make_manifest(
            published_at="2026-01-01T00:00:00Z", reads_sha="1" * 64
        ),
        "v1-new": make_manifest(
            published_at="2026-12-01T00:00:00Z", reads_sha="2" * 64
        ),
        "v2-old": make_manifest(
            version=2, published_at="2026-03-01T00:00:00Z", reads_sha="3" * 64
        ),
        "v2-new": make_manifest(
            version=2, published_at="2026-04-01T00:00:00Z", reads_sha="4" * 64
        ),
    }


@pytest.fixture
def empty_catalog_data(tmp_path):
    for name in ("assemblies.json", "organisms.json", "workflows.json"):
        (tmp_path / name).write_text("[]")
    return CatalogData(str(tmp_path))


def _make_client(catalog: AssetCatalog, catalog_data: CatalogData) -> TestClient:
    app = FastAPI()
    app.include_router(assets.router, prefix=assets.ASSETS_PREFIX)
    app.dependency_overrides[get_asset_catalog] = lambda: catalog
    app.dependency_overrides[get_catalog_data] = lambda: catalog_data
    return TestClient(app)


@pytest.fixture
def client(versions, empty_catalog_data):
    return _make_client(AssetCatalog(versions.values()), empty_catalog_data)


def url_of(manifest, filename):
    for file in [*manifest.files, manifest.ro_crate]:
        if file.filename == filename:
            return file.url
        if file.index is not None and file.index.filename == filename:
            return file.index.url
    raise KeyError(filename)


def stable(manifest, filename):
    return f"{PREFIX}/files/bundles/{manifest.bundle_id}/{filename}"


# The assembly and bundle routes


def test_assembly(client, versions):
    response = client.get(f"{PREFIX}/assemblies/{ACCESSION}")
    assert response.status_code == 200
    body = response.json()
    assert body["accession"] == ACCESSION
    [producer] = body["producers"]
    assert producer["producer"] == "read-coverage"
    assert producer["latest"] == versions["v2-new"].bundle_id
    assert [b["bundle_id"] for b in producer["bundles"]] == [
        versions[name].bundle_id for name in ("v2-new", "v2-old", "v1-new", "v1-old")
    ]


def test_assembly_files_carry_both_urls(client, versions):
    body = client.get(f"{PREFIX}/assemblies/{ACCESSION}").json()
    latest = versions["v2-new"]
    bundle = body["producers"][0]["bundles"][0]
    files = {f["role"]: f for f in bundle["files"]}
    alignments = files["alignments"]
    assert alignments["url"] == url_of(latest, "alignments.bam")
    assert alignments["stable_url"] == stable(latest, "alignments.bam")
    assert alignments["index"]["url"] == url_of(latest, "alignments.bam.bai")
    assert alignments["index"]["stable_url"] == stable(latest, "alignments.bam.bai")
    assert files["coverage"]["index"] is None
    assert bundle["ro_crate"]["url"] == url_of(latest, "ro-crate.zip")
    assert bundle["ro_crate"]["stable_url"] == stable(latest, "ro-crate.zip")


def test_assembly_with_nothing_published(client):
    response = client.get(f"{PREFIX}/assemblies/{OTHER_ACCESSION}")
    assert response.status_code == 200
    assert response.json() == {
        "accession": OTHER_ACCESSION,
        "assembly_names": {},
        "producers": [],
    }


@pytest.mark.parametrize(
    "accession",
    ["GCF_12345.1", "gcf_009858895.2", "GCF_009858895.2%0A", "<script>"],
)
def test_assembly_malformed_accession(client, accession):
    response = client.get(f"{PREFIX}/assemblies/{accession}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not an assembly accession"}


def test_bundle(client, versions):
    manifest = versions["v1-old"]
    response = client.get(f"{PREFIX}/bundles/{manifest.bundle_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["bundle_id"] == manifest.bundle_id
    assert body["recipe"] == manifest.model_dump(mode="json")["recipe"]
    assert body["galaxy"] == manifest.model_dump(mode="json")["galaxy"]
    coverage = next(f for f in body["files"] if f["role"] == "coverage")
    assert coverage["url"] == url_of(manifest, "coverage.bw")
    assert coverage["stable_url"] == stable(manifest, "coverage.bw")
    assert body["ro_crate"]["stable_url"] == stable(manifest, "ro-crate.zip")


def test_bundle_without_stable_urls_is_the_manifest(client, versions):
    manifest = versions["v1-old"]
    body = client.get(f"{PREFIX}/bundles/{manifest.bundle_id}").json()
    for file in [*body["files"], body["ro_crate"]]:
        file.pop("stable_url")
        if file["index"] is not None:
            file["index"].pop("stable_url")
    assert body == manifest.model_dump(mode="json")


def test_unknown_bundle(client):
    response = client.get(
        f"{PREFIX}/bundles/read-coverage-v1-{ACCESSION}-000000000000-00000000"
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "No such bundle"}


# The resolver


def resolver_cases(versions):
    """(path, manifest it should resolve to, Cache-Control) for each form."""
    pinned = versions["v1-old"]
    return [
        (
            f"files/bundles/{pinned.bundle_id}",
            pinned,
            "public, max-age=86400",
        ),
        (
            f"files/{ACCESSION}/read-coverage/v1",
            versions["v1-new"],
            "public, max-age=3600",
        ),
        (
            f"files/{ACCESSION}/read-coverage/v2",
            versions["v2-new"],
            "public, max-age=3600",
        ),
        (
            f"files/{ACCESSION}/read-coverage/latest",
            versions["v2-new"],
            "public, max-age=300",
        ),
    ]


@pytest.mark.parametrize("case", range(4))
@pytest.mark.parametrize(
    "filename", ["alignments.bam", "alignments.bam.bai", "coverage.bw", "ro-crate.zip"]
)
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_resolver_redirects(client, versions, case, filename, method):
    path, manifest, cache_control = resolver_cases(versions)[case]
    response = client.request(
        method, f"{PREFIX}/{path}/{filename}", follow_redirects=False
    )
    assert response.status_code == 302
    assert response.headers["location"] == url_of(manifest, filename)
    assert response.headers["cache-control"] == cache_control


@pytest.mark.parametrize(
    "path",
    [
        # Unknown bundle, file, assembly, producer or version.
        f"files/bundles/read-coverage-v1-{ACCESSION}-000000000000-00000000/coverage.bw",
        "files/bundles/{bundle}/other.bw",
        "files/bundles/{bundle}/mapping_stats",
        f"files/{OTHER_ACCESSION}/read-coverage/latest/coverage.bw",
        f"files/{ACCESSION}/other/latest/coverage.bw",
        f"files/{ACCESSION}/read-coverage/v3/coverage.bw",
        f"files/{ACCESSION}/read-coverage/latest/other.bw",
        # Malformed.
        "files/GCF_1.1/read-coverage/latest/coverage.bw",
        f"files/{ACCESSION}/Phix/latest/coverage.bw",
        f"files/{ACCESSION}/read-coverage/v0/coverage.bw",
        f"files/{ACCESSION}/read-coverage/v01/coverage.bw",
        f"files/{ACCESSION}/read-coverage/vx/coverage.bw",
        f"files/{ACCESSION}/read-coverage/v1234567890/coverage.bw",
        f"files/{ACCESSION}/read-coverage/latest/.coverage.bw",
        "files/bundles/{bundle}/coverage.bw%0A",
    ],
)
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_resolver_not_found(client, versions, path, method):
    path = path.format(bundle=versions["v1-old"].bundle_id)
    response = client.request(method, f"{PREFIX}/{path}", follow_redirects=False)
    assert response.status_code == 404
    if method == "GET":
        assert response.json() == {"detail": "No such file"}
    assert "location" not in response.headers


def test_resolver_routes_are_in_the_schema_once(client):
    paths = client.get("/openapi.json").json()["paths"]
    resolver = [p for p in paths if p.startswith(f"{PREFIX}/files/")]
    # Three forms, and the comparison versions of the version and latest ones.
    assert len(resolver) == 5
    for path in resolver:
        assert list(paths[path]) == ["get"]


# Comparisons

THIRD_ACCESSION = "GCA_900093555.2"


@pytest.fixture
def comparisons():
    return {
        "vs-other-v1": make_manifest(
            compared_to=OTHER_ACCESSION, published_at="2026-01-01T00:00:00Z"
        ),
        "vs-other-v2": make_manifest(
            compared_to=OTHER_ACCESSION,
            version=2,
            published_at="2026-02-01T00:00:00Z",
        ),
        # Newer than both, but another comparison.
        "vs-third": make_manifest(
            compared_to=THIRD_ACCESSION, published_at="2026-03-01T00:00:00Z"
        ),
        # The same two assemblies the other way round.
        "reversed": make_manifest(
            accession=OTHER_ACCESSION,
            compared_to=ACCESSION,
            published_at="2026-04-01T00:00:00Z",
        ),
    }


@pytest.fixture
def comparison_client(versions, comparisons, empty_catalog_data):
    catalog = AssetCatalog([*versions.values(), *comparisons.values()])
    return _make_client(catalog, empty_catalog_data)


def test_assembly_returns_display_names_for_referenced_assemblies(
    tmp_path, comparisons
):
    unnamed_accession = "GCA_000009995.1"
    (tmp_path / "organisms.json").write_text("[]")
    (tmp_path / "workflows.json").write_text("[]")
    (tmp_path / "assemblies.json").write_text(
        json.dumps(
            [
                {"accession": ACCESSION, "strainName": "Raw Strain"},
                {"accession": OTHER_ACCESSION, "strainName": "Salvador I"},
                {"accession": unnamed_accession, "strainName": None},
                {"accession": "GCF_999999999.1", "strainName": "Unrelated"},
            ]
        )
    )
    (tmp_path / "pangenomes.json").write_text(
        json.dumps(
            [
                {
                    "speciesTaxonomyId": "5855",
                    "members": [
                        {"accession": ACCESSION, "name": "PvP01"},
                        {"accession": THIRD_ACCESSION, "name": "Pangenome Only"},
                    ],
                }
            ]
        )
    )
    catalog_data = CatalogData(str(tmp_path))
    catalog = AssetCatalog(
        [
            *comparisons.values(),
            make_manifest(
                compared_to=unnamed_accession, published_at="2026-05-01T00:00:00Z"
            ),
        ]
    )
    api = _make_client(catalog, catalog_data)

    # Pangenome name overrides strainName, pangenome-only member is named, and
    # both unnamed referenced accessions and unrelated assemblies are omitted.
    body = api.get(f"{PREFIX}/assemblies/{ACCESSION}").json()
    assert body["assembly_names"] == {
        ACCESSION: "PvP01",
        OTHER_ACCESSION: "Salvador I",
        THIRD_ACCESSION: "Pangenome Only",
    }

    # Compared side gets only the names referenced in its own comparisons.
    other_body = api.get(f"{PREFIX}/assemblies/{OTHER_ACCESSION}").json()
    assert other_body["assembly_names"] == {
        ACCESSION: "PvP01",
        OTHER_ACCESSION: "Salvador I",
    }

    # One-way comparison: THIRD_ACCESSION only appears on the compared_to side
    # and must still receive ACCESSION's display name from the assembly side.
    third_body = api.get(f"{PREFIX}/assemblies/{THIRD_ACCESSION}").json()
    assert third_body["assembly_names"] == {
        ACCESSION: "PvP01",
        THIRD_ACCESSION: "Pangenome Only",
    }


def listing(client, accession):
    body = client.get(f"{PREFIX}/assemblies/{accession}").json()
    return [
        (
            p["producer"],
            p["assembly"],
            p["compared_to"],
            p["side"],
            p["latest"],
            [b["bundle_id"] for b in p["bundles"]],
        )
        for p in body["producers"]
    ]


def test_assembly_lists_each_comparison_and_its_side(
    comparison_client, versions, comparisons
):
    ids = {name: m.bundle_id for name, m in {**versions, **comparisons}.items()}
    pilot = [ids[n] for n in ("v2-new", "v2-old", "v1-new", "v1-old")]
    assert listing(comparison_client, ACCESSION) == [
        ("read-coverage", ACCESSION, None, "assembly", pilot[0], pilot),
        (
            "synteny",
            ACCESSION,
            OTHER_ACCESSION,
            "assembly",
            ids["vs-other-v2"],
            [ids["vs-other-v2"], ids["vs-other-v1"]],
        ),
        (
            "synteny",
            ACCESSION,
            THIRD_ACCESSION,
            "assembly",
            ids["vs-third"],
            [ids["vs-third"]],
        ),
        (
            "synteny",
            OTHER_ACCESSION,
            ACCESSION,
            "compared_to",
            ids["reversed"],
            [ids["reversed"]],
        ),
    ]
    # The compared side sees the comparison too.
    assert listing(comparison_client, THIRD_ACCESSION) == [
        (
            "synteny",
            ACCESSION,
            THIRD_ACCESSION,
            "compared_to",
            ids["vs-third"],
            [ids["vs-third"]],
        ),
    ]


def test_comparison_bundle_carries_its_subject(comparison_client, comparisons):
    manifest = comparisons["vs-third"]
    body = comparison_client.get(f"{PREFIX}/bundles/{manifest.bundle_id}").json()
    assert body["subject"] == {"assembly": ACCESSION, "compared_to": THIRD_ACCESSION}


VS_OTHER = f"files/{ACCESSION}/synteny/vs/{OTHER_ACCESSION}"

# (path, the comparison it should resolve to, Cache-Control). A path's
# {name} is that comparison's bundle id.
COMPARISON_CASES = [
    (f"{VS_OTHER}/v1", "vs-other-v1", "public, max-age=3600"),
    (f"{VS_OTHER}/v2", "vs-other-v2", "public, max-age=3600"),
    (f"{VS_OTHER}/latest", "vs-other-v2", "public, max-age=300"),
    (
        f"files/{ACCESSION}/synteny/vs/{THIRD_ACCESSION}/latest",
        "vs-third",
        "public, max-age=300",
    ),
    (
        f"files/{OTHER_ACCESSION}/synteny/vs/{ACCESSION}/latest",
        "reversed",
        "public, max-age=300",
    ),
    ("files/bundles/{vs-third}", "vs-third", "public, max-age=86400"),
]


@pytest.mark.parametrize(
    "path, expected, cache_control",
    COMPARISON_CASES,
    ids=[path for path, _, _ in COMPARISON_CASES],
)
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_comparison_resolver_redirects(
    comparison_client, comparisons, path, expected, cache_control, method
):
    bundle_ids = {name: m.bundle_id for name, m in comparisons.items()}
    path = path.format_map(bundle_ids)
    manifest = comparisons[expected]
    response = comparison_client.request(
        method, f"{PREFIX}/{path}/coverage.bw", follow_redirects=False
    )
    assert response.status_code == 302
    assert response.headers["location"] == url_of(manifest, "coverage.bw")
    assert response.headers["cache-control"] == cache_control


@pytest.mark.parametrize(
    "path",
    [
        # A comparison has no plain version or latest form.
        f"files/{ACCESSION}/synteny/latest/coverage.bw",
        f"files/{ACCESSION}/synteny/v1/coverage.bw",
        # Nor does an ordinary producer have a comparison form.
        f"files/{ACCESSION}/read-coverage/vs/{OTHER_ACCESSION}/latest/coverage.bw",
        # A comparison nobody published, or that's only the other way round.
        f"files/{THIRD_ACCESSION}/synteny/vs/{ACCESSION}/latest/coverage.bw",
        f"files/{ACCESSION}/synteny/vs/{OTHER_ACCESSION}/v3/coverage.bw",
        f"files/{ACCESSION}/synteny/vs/{OTHER_ACCESSION}/latest/other.bw",
        # Malformed.
        f"files/{ACCESSION}/synteny/vs/GCA_1.1/latest/coverage.bw",
        f"files/{ACCESSION}/synteny/vs/{OTHER_ACCESSION}/v01/coverage.bw",
        f"files/{ACCESSION}/synteny/vs/{OTHER_ACCESSION}/vx/coverage.bw",
    ],
)
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_comparison_resolver_not_found(comparison_client, path, method):
    response = comparison_client.request(
        method, f"{PREFIX}/{path}", follow_redirects=False
    )
    assert response.status_code == 404
    if method == "GET":
        assert response.json() == {"detail": "No such file"}


# Wiring into the app


@pytest.fixture
def real_app(tmp_path, monkeypatch):
    """The app as main builds it, on an empty site catalog."""
    for name in ("assemblies.json", "organisms.json", "workflows.json"):
        (tmp_path / name).write_text("[]")
    monkeypatch.setenv("CATALOG_PATH", str(tmp_path))
    get_settings.cache_clear()
    dependencies.reset_all_services()
    yield main.create_app()
    get_settings.cache_clear()
    dependencies.reset_all_services()


def test_app_serves_the_shipped_catalog(real_app):
    response = TestClient(real_app).get(f"{PREFIX}/assemblies/{ACCESSION}")
    assert response.status_code == 200
    assert response.json()["accession"] == ACCESSION


def test_app_resolves_through_its_catalog(real_app, versions):
    manifest = versions["v1-old"]
    real_app.dependency_overrides[get_asset_catalog] = lambda: AssetCatalog([manifest])
    response = TestClient(real_app).get(
        stable(manifest, "coverage.bw"), follow_redirects=False
    )
    assert response.status_code == 302
    assert response.headers["location"] == url_of(manifest, "coverage.bw")


def test_asset_catalog_is_a_singleton_until_reset():
    dependencies.reset_all_services()
    catalog = dependencies.get_asset_catalog()
    assert dependencies.get_asset_catalog() is catalog
    dependencies.reset_all_services()
    assert dependencies.get_asset_catalog() is not catalog
