"""Tests for the asset catalog: loading manifests, skipping bad ones, and
picking a producer's latest and per-version bundles."""

import ipaddress
import json
import logging
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.models.assets import (
    BundleManifest,
    Producer,
    RecipeInput,
    bundle_id,
    recipe_hash,
    run_hash,
)
from app.services.asset_catalog import AssetCatalog
from app.services.asset_registry import ProducerRegistry, RegistryError
from app.services.asset_store import (
    BUNDLES_DIR,
    load_manifest,
    manifest_path,
    manifest_paths,
    write_manifest,
)
from tests.test_asset_models import ACCESSION, manifest_entry, producer_entry

OTHER_ACCESSION = "GCA_000001405.29"


def make_manifest(
    accession=ACCESSION,
    version=1,
    published_at="2026-11-23T12:00:00Z",
    reads_sha="b" * 64,
    producer_id="read-coverage",
) -> BundleManifest:
    """A valid manifest; bundles differing in reads_sha get different ids."""
    entry = manifest_entry()
    entry["producer"] = {"id": producer_id, "version": version}
    entry["subject"]["assembly"] = accession
    entry["published_at"] = published_at
    inputs = entry["recipe"]["inputs"]
    inputs["reads"]["sha256"] = reads_sha
    entry["recipe"]["recipe_hash"] = recipe_hash(
        producer_id, version, {k: RecipeInput(**v) for k, v in inputs.items()}
    )
    galaxy = entry["galaxy"]
    entry["bundle_id"] = bundle_id(
        producer_id,
        version,
        accession,
        entry["recipe"]["recipe_hash"],
        run_hash(galaxy["base_url"], galaxy["invocation_id"]),
    )
    return BundleManifest.model_validate(entry)


def make_registry(*versions, producer_id="read-coverage") -> ProducerRegistry:
    producers = []
    for version in versions or (1,):
        entry = producer_entry()
        entry.update(id=producer_id, version=version)
        producers.append(Producer.model_validate(entry))
    return ProducerRegistry(producers)


def write_all(bundles_dir, *manifests):
    for manifest in manifests:
        write_manifest(manifest, manifest_path(bundles_dir, manifest))
    return bundles_dir


# Loading


def test_shipped_manifests_are_all_valid():
    # Strict, so CI fails on any shipped manifest the API would skip.
    AssetCatalog.load(BUNDLES_DIR, strict=True)


PILOT_BUNDLES_DIR = Path(__file__).parent / "data" / "assets" / "bundles"


def _private_host(host: str) -> bool:
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return not address.is_global


def unservable_urls(bundles_dir):
    """Every URL in bundles_dir's manifests that a deployment's users can't
    fetch from an HTTPS page: plain http, or a local or private host."""
    found = []
    for path in manifest_paths(bundles_dir):
        manifest = load_manifest(path)
        urls = [manifest.galaxy.base_url, *(f.url for f in manifest.published())]
        for url in urls:
            parts = urlsplit(url)
            if parts.scheme != "https" or _private_host(parts.hostname or ""):
                found.append(f"{path.name}: {url}")
    return found


def test_shipped_manifests_point_at_a_public_https_galaxy():
    # A local run that forgot --bundles-dir writes here, and passes the
    # strict load above; the site would then link to it.
    assert unservable_urls(BUNDLES_DIR) == []


def test_a_local_run_is_unservable():
    # The pilot ran against a local Galaxy over http.
    assert unservable_urls(PILOT_BUNDLES_DIR) != []


def test_pilot_bundle_loads_against_the_shipped_registry():
    # A real publisher run against a local Galaxy, checked against the
    # shipped read-coverage producer, so the two can't drift apart.
    catalog = AssetCatalog.load(PILOT_BUNDLES_DIR, strict=True)
    assert len(catalog) == 1
    assert catalog.producers("GCF_009858895.2") == ["read-coverage"]
    latest = catalog.latest("GCF_009858895.2", "read-coverage")
    assert latest is not None and latest.galaxy.invocation_id == "f09437b8822035f7"


@pytest.mark.parametrize("strict", [False, True])
def test_missing_bundles_dir_is_empty(tmp_path, strict):
    catalog = AssetCatalog.load(tmp_path / "bundles", make_registry(), strict=strict)
    assert len(catalog) == 0
    assert catalog.producers(ACCESSION) == []


def test_load(tmp_path):
    manifest = make_manifest()
    write_all(tmp_path, manifest)
    catalog = AssetCatalog.load(tmp_path, make_registry())
    assert len(catalog) == 1
    assert catalog.bundle(manifest.bundle_id) == manifest
    assert catalog.producers(ACCESSION) == ["read-coverage"]
    assert catalog.producers(OTHER_ACCESSION) == []
    assert catalog.bundles(ACCESSION, "read-coverage") == [manifest]


def test_file_url_covers_files_indexes_and_ro_crate(tmp_path):
    manifest = make_manifest()
    catalog = AssetCatalog([manifest])
    files = {f.role: f for f in manifest.files}
    assert catalog.file_url(manifest.bundle_id, "coverage.bw") == files["coverage"].url
    assert (
        catalog.file_url(manifest.bundle_id, "alignments.bam.bai")
        == files["alignments"].index.url
    )
    assert catalog.file_url(manifest.bundle_id, "ro-crate.zip") == manifest.ro_crate.url
    assert catalog.file_url(manifest.bundle_id, "other.txt") is None
    assert catalog.file_url("no-such-bundle", "coverage.bw") is None


def bad_manifests(bundles_dir, good):
    """Write one manifest of each way to be invalid next to a good one."""
    accession_dir = bundles_dir / ACCESSION
    accession_dir.mkdir(parents=True, exist_ok=True)
    (accession_dir / "not-json.json").write_text("{")

    entry = json.loads(good.model_dump_json())
    entry["recipe"]["recipe_hash"] = "0" * 64
    (accession_dir / f"{good.bundle_id[:-12]}{'0' * 12}.json").write_text(
        json.dumps(entry)
    )

    # Valid, but under another assembly's directory.
    misplaced = make_manifest(reads_sha="1" * 64)
    misplaced_dir = bundles_dir / OTHER_ACCESSION
    misplaced_dir.mkdir()
    (misplaced_dir / f"{misplaced.bundle_id}.json").write_text(
        misplaced.model_dump_json()
    )

    # Valid, but by a producer version that isn't registered.
    unregistered = make_manifest(version=9, reads_sha="2" * 64)
    write_all(bundles_dir, unregistered)

    # Valid, but not what its producer publishes.
    entry = json.loads(make_manifest(reads_sha="3" * 64).model_dump_json())
    entry["files"].pop()
    mismatched = BundleManifest.model_validate(entry)
    write_all(bundles_dir, mismatched)
    return 5


def test_bad_manifests_are_logged_and_skipped(tmp_path, caplog):
    good = make_manifest()
    write_all(tmp_path, good)
    count = bad_manifests(tmp_path, good)
    with caplog.at_level(logging.ERROR, logger="app.services.asset_catalog"):
        catalog = AssetCatalog.load(tmp_path, make_registry())
    assert len(catalog) == 1
    assert catalog.bundle(good.bundle_id) == good
    skipped = [r for r in caplog.records if "Skipping" in r.getMessage()]
    assert len(skipped) == count
    text = caplog.text
    assert "not-json.json" in text
    assert "recipe_hash is" in text
    assert "should be at" in text
    assert "no producer read-coverage v9" in text
    assert "its roles are" in text


def test_strict_load_raises_naming_every_bad_manifest(tmp_path):
    good = make_manifest()
    write_all(tmp_path, good)
    count = bad_manifests(tmp_path, good)
    with pytest.raises(RegistryError, match=f"{count} invalid manifest") as info:
        AssetCatalog.load(tmp_path, make_registry(), strict=True)
    assert "not-json.json" in str(info.value)
    assert "no producer read-coverage v9" in str(info.value)


def test_broken_registry_leaves_catalog_empty(tmp_path, monkeypatch, caplog):
    def fail():
        raise RegistryError("bad producer")

    monkeypatch.setattr(ProducerRegistry, "load", staticmethod(fail))
    write_all(tmp_path, make_manifest())
    with caplog.at_level(logging.ERROR, logger="app.services.asset_catalog"):
        assert len(AssetCatalog.load(tmp_path)) == 0
    assert "bad producer" in caplog.text
    with pytest.raises(RegistryError, match="bad producer"):
        AssetCatalog.load(tmp_path, strict=True)


def test_registry_with_bad_utf8_leaves_catalog_empty(tmp_path, monkeypatch, caplog):
    assets = tmp_path / "assets"
    (assets / "producers").mkdir(parents=True)
    (assets / "producers" / "read-coverage-v1.yml").write_bytes(b"title: caf\xe9\n")
    real_load = ProducerRegistry.load.__func__
    monkeypatch.setattr(
        ProducerRegistry, "load", classmethod(lambda cls: real_load(cls, assets))
    )
    write_all(tmp_path / "bundles", make_manifest())
    with caplog.at_level(logging.ERROR, logger="app.services.asset_catalog"):
        assert len(AssetCatalog.load(tmp_path / "bundles")) == 0
    assert "not UTF-8" in caplog.text


def test_manifest_with_bad_utf8_is_skipped(tmp_path, caplog):
    good = make_manifest()
    write_all(tmp_path, good)
    bad = tmp_path / ACCESSION / "bad.json"
    bad.write_bytes(b'{"bundle_id": "caf\xe9"}')
    with caplog.at_level(logging.ERROR, logger="app.services.asset_catalog"):
        catalog = AssetCatalog.load(tmp_path, make_registry())
    assert len(catalog) == 1
    assert "bad.json" in caplog.text


def test_duplicate_bundle_ids_are_rejected():
    manifest = make_manifest()
    with pytest.raises(RegistryError, match="listed twice"):
        AssetCatalog([manifest, manifest])


# Latest and per-version selection


@pytest.fixture
def versions():
    """Two runs of v1 and two of v2, published out of version order."""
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
            version=2, published_at="2026-06-01T00:00:00+02:00", reads_sha="4" * 64
        ),
    }


@pytest.fixture
def catalog(tmp_path, versions):
    write_all(tmp_path, *versions.values())
    return AssetCatalog.load(tmp_path, make_registry(1, 2), strict=True)


def test_latest_is_highest_version_then_newest(catalog, versions):
    # v1-new is the newest overall, but v2 outranks it.
    assert catalog.latest(ACCESSION, "read-coverage") == versions["v2-new"]


def test_bundles_are_latest_first(catalog, versions):
    assert catalog.bundles(ACCESSION, "read-coverage") == [
        versions[name] for name in ("v2-new", "v2-old", "v1-new", "v1-old")
    ]


def test_version_bundles_are_newest_first(catalog, versions):
    assert catalog.version_bundles(ACCESSION, "read-coverage", 1) == [
        versions["v1-new"],
        versions["v1-old"],
    ]
    assert catalog.version_bundles(ACCESSION, "read-coverage", 2) == [
        versions["v2-new"],
        versions["v2-old"],
    ]
    assert catalog.version_bundles(ACCESSION, "read-coverage", 3) == []


def test_published_at_compares_across_time_zones():
    # 2026-06-01T01:00+02:00 is earlier than 2026-05-31T23:30Z.
    earlier = make_manifest(
        published_at="2026-06-01T01:00:00+02:00", reads_sha="1" * 64
    )
    later = make_manifest(published_at="2026-05-31T23:30:00Z", reads_sha="2" * 64)
    catalog = AssetCatalog([earlier, later])
    assert catalog.latest(ACCESSION, "read-coverage") == later


def test_same_published_at_orders_by_bundle_id():
    a = make_manifest(reads_sha="1" * 64)
    b = make_manifest(reads_sha="2" * 64)
    first = AssetCatalog([a, b]).bundles(ACCESSION, "read-coverage")
    second = AssetCatalog([b, a]).bundles(ACCESSION, "read-coverage")
    assert first == second


def test_unknown_lookups_are_empty(catalog):
    assert catalog.bundle("nope") is None
    assert catalog.latest(OTHER_ACCESSION, "read-coverage") is None
    assert catalog.latest(ACCESSION, "other") is None
    assert catalog.bundles(ACCESSION, "other") == []
    assert catalog.version_bundles(OTHER_ACCESSION, "read-coverage", 1) == []


def test_producers_are_kept_apart(tmp_path):
    pilot = make_manifest()
    other = make_manifest(producer_id="other-coverage")
    write_all(tmp_path, pilot, other)
    registry = ProducerRegistry(
        [
            *make_registry().producers(),
            *make_registry(producer_id="other-coverage").producers(),
        ]
    )
    catalog = AssetCatalog.load(tmp_path, registry, strict=True)
    assert catalog.producers(ACCESSION) == ["other-coverage", "read-coverage"]
    assert catalog.latest(ACCESSION, "other-coverage") == other
    assert catalog.latest(ACCESSION, "read-coverage") == pilot
