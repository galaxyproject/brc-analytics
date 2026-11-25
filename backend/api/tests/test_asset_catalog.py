"""Tests for the asset catalog: loading manifests, skipping bad ones, and
picking a producer's latest and per-version bundles."""

import hashlib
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
from app.services.catalog_data import assembly_fasta_url
from tests.test_asset_models import (
    ACCESSION,
    comparison_producer_entry,
    manifest_entry,
    producer_entry,
)

OTHER_ACCESSION = "GCA_000001405.29"


def make_manifest(
    accession=ACCESSION,
    version=1,
    published_at="2026-11-23T12:00:00Z",
    reads_sha="b" * 64,
    producer_id=None,
    compared_to=None,
) -> BundleManifest:
    """A valid manifest; bundles differing in reads_sha get different ids.

    With compared_to, a bundle of comparison_producer_entry() (unless
    producer_id says otherwise) comparing accession with compared_to, its
    query genome's digest standing in for the reads'."""
    entry = manifest_entry()
    if producer_id is None:
        producer_id = "read-coverage" if compared_to is None else "synteny"
    if compared_to is not None:
        entry["subject"]["compared_to"] = compared_to
        entry["recipe"]["inputs"] = {
            "genome": {
                "sha256": hashlib.sha256(accession.encode()).hexdigest(),
                "size": 10,
                "source": assembly_fasta_url(accession),
            },
            "query": {
                "sha256": hashlib.sha256(
                    f"{compared_to} {reads_sha}".encode()
                ).hexdigest(),
                "size": 20,
                "source": assembly_fasta_url(compared_to),
            },
        }
    else:
        entry["recipe"]["inputs"]["reads"]["sha256"] = reads_sha
    entry["producer"] = {"id": producer_id, "version": version}
    entry["subject"]["assembly"] = accession
    entry["published_at"] = published_at
    inputs = entry["recipe"]["inputs"]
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


def comparison_registry(*versions) -> ProducerRegistry:
    """The pilot-shaped producer v1 and the comparison producer at each
    version."""
    producers = [Producer.model_validate(producer_entry())]
    for version in versions or (1,):
        entry = comparison_producer_entry()
        entry["version"] = version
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
    assert len(catalog) == 2
    assert catalog.producers("GCF_009858895.2") == ["read-coverage"]
    latest = catalog.latest("GCF_009858895.2", "read-coverage")
    assert latest is not None and latest.galaxy.invocation_id == "f09437b8822035f7"


PVP01 = "GCA_900093555.2"
SAL1 = "GCF_000002415.2"
PV_BUNDLE = "genome-alignment-v1-GCA_900093555.2-df573e0ac21c-5bd5133f"


def test_pv_genome_alignment_bundle_is_listed_under_both_assemblies():
    # A real genome-alignment run, P. vivax PvP01 against Sal-I, checked
    # against the shipped producer.
    catalog = AssetCatalog.load(PILOT_BUNDLES_DIR, strict=True)
    bundle = catalog.bundle(PV_BUNDLE)
    assert bundle is not None
    assert (bundle.subject.assembly, bundle.subject.compared_to) == (PVP01, SAL1)
    assert catalog.latest(PVP01, "genome-alignment", SAL1) == bundle
    assert catalog.latest(PVP01, "genome-alignment") is None
    for accession, side in [(PVP01, "assembly"), (SAL1, "compared_to")]:
        [group] = catalog.groups(accession)
        assert (group.producer, group.assembly, group.compared_to) == (
            "genome-alignment",
            PVP01,
            SAL1,
        )
        assert group.side(accession) == side
        assert group.bundles == [bundle]
    assert catalog.file_url(PV_BUNDLE, "alignment.paf") == bundle.files[0].url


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


# Comparisons

THIRD_ACCESSION = "GCA_900093555.2"


def test_a_comparison_is_listed_under_both_assemblies():
    bundle = make_manifest(compared_to=OTHER_ACCESSION)
    catalog = AssetCatalog([bundle])

    [mine] = catalog.groups(ACCESSION)
    assert (mine.producer, mine.assembly, mine.compared_to) == (
        "synteny",
        ACCESSION,
        OTHER_ACCESSION,
    )
    assert mine.side(ACCESSION) == "assembly"
    assert mine.bundles == [bundle]

    [theirs] = catalog.groups(OTHER_ACCESSION)
    assert theirs == mine
    assert theirs.side(OTHER_ACCESSION) == "compared_to"
    assert catalog.producers(ACCESSION) == ["synteny"]
    assert catalog.producers(OTHER_ACCESSION) == ["synteny"]
    assert catalog.groups(THIRD_ACCESSION) == []


def test_comparisons_are_never_mixed():
    vs_other_old = make_manifest(
        compared_to=OTHER_ACCESSION, published_at="2026-01-01T00:00:00Z"
    )
    vs_other_new = make_manifest(
        compared_to=OTHER_ACCESSION,
        published_at="2026-02-01T00:00:00Z",
        reads_sha="2" * 64,
    )
    # Newer than both, but another comparison.
    vs_third = make_manifest(
        compared_to=THIRD_ACCESSION, published_at="2026-03-01T00:00:00Z"
    )
    # The same two assemblies the other way round: its own comparison too.
    reversed_ = make_manifest(
        accession=OTHER_ACCESSION,
        compared_to=ACCESSION,
        published_at="2026-04-01T00:00:00Z",
    )
    catalog = AssetCatalog([vs_other_old, vs_other_new, vs_third, reversed_])

    assert catalog.latest(ACCESSION, "synteny", OTHER_ACCESSION) == vs_other_new
    assert catalog.bundles(ACCESSION, "synteny", OTHER_ACCESSION) == [
        vs_other_new,
        vs_other_old,
    ]
    assert catalog.version_bundles(ACCESSION, "synteny", 1, OTHER_ACCESSION) == [
        vs_other_new,
        vs_other_old,
    ]
    assert catalog.latest(ACCESSION, "synteny", THIRD_ACCESSION) == vs_third
    assert catalog.latest(OTHER_ACCESSION, "synteny", ACCESSION) == reversed_
    # A comparison has no latest that isn't a comparison.
    assert catalog.latest(ACCESSION, "synteny") is None
    assert catalog.version_bundles(ACCESSION, "synteny", 1) == []
    # Under ACCESSION: its own two comparisons, by the other accession,
    # then the one it's compared in.
    assert [
        (g.assembly, g.compared_to, g.side(ACCESSION))
        for g in catalog.groups(ACCESSION)
    ] == [
        (ACCESSION, OTHER_ACCESSION, "assembly"),
        (ACCESSION, THIRD_ACCESSION, "assembly"),
        (OTHER_ACCESSION, ACCESSION, "compared_to"),
    ]
    assert [
        (g.assembly, g.compared_to, g.side(OTHER_ACCESSION))
        for g in catalog.groups(OTHER_ACCESSION)
    ] == [
        (OTHER_ACCESSION, ACCESSION, "assembly"),
        (ACCESSION, OTHER_ACCESSION, "compared_to"),
    ]


def test_comparison_versions_stay_in_their_comparison():
    v1 = make_manifest(compared_to=OTHER_ACCESSION)
    v2 = make_manifest(compared_to=OTHER_ACCESSION, version=2)
    other_v3 = make_manifest(compared_to=THIRD_ACCESSION, version=3)
    catalog = AssetCatalog([v1, v2, other_v3])
    assert catalog.latest(ACCESSION, "synteny", OTHER_ACCESSION) == v2
    assert catalog.version_bundles(ACCESSION, "synteny", 1, OTHER_ACCESSION) == [v1]
    assert catalog.version_bundles(ACCESSION, "synteny", 3, OTHER_ACCESSION) == []


def test_a_comparison_beside_an_ordinary_producer():
    pilot = make_manifest()
    comparison = make_manifest(compared_to=OTHER_ACCESSION)
    catalog = AssetCatalog([pilot, comparison])
    assert catalog.producers(ACCESSION) == ["read-coverage", "synteny"]
    assert catalog.latest(ACCESSION, "read-coverage") == pilot
    assert [g.producer for g in catalog.groups(ACCESSION)] == [
        "read-coverage",
        "synteny",
    ]
    assert [g.producer for g in catalog.groups(OTHER_ACCESSION)] == ["synteny"]


def test_load_a_comparison(tmp_path):
    bundle = make_manifest(compared_to=OTHER_ACCESSION)
    write_all(tmp_path, bundle)
    # Filed under its assembly only.
    assert [p.parent.name for p in tmp_path.rglob("*.json")] == [ACCESSION]
    catalog = AssetCatalog.load(tmp_path, comparison_registry(), strict=True)
    assert catalog.latest(ACCESSION, "synteny", OTHER_ACCESSION) == bundle
    assert [g.compared_to for g in catalog.groups(OTHER_ACCESSION)] == [OTHER_ACCESSION]


def test_load_refuses_a_comparison_whose_producer_compares_nothing(tmp_path):
    bundle = make_manifest(compared_to=OTHER_ACCESSION, producer_id="read-coverage")
    write_all(tmp_path, bundle)
    with pytest.raises(RegistryError, match="doesn't compare assemblies"):
        AssetCatalog.load(tmp_path, make_registry(), strict=True)
