"""Tests for checking published bundles, against a fake public Galaxy served
through httpx.MockTransport."""

import functools
import hashlib
import json
from typing import Dict, List, Set

import httpx
import pytest

from app.models.assets import BundleManifest
from app.services.asset_catalog import load_bundle
from app.services.asset_check import check_bundles
from app.services.asset_galaxy import AnonymousClient
from app.services.asset_panels import PanelRegistry
from app.services.asset_registry import ProducerRegistry
from app.services.asset_store import manifest_path, write_manifest
from scripts import publish_assets
from tests.test_asset_catalog import PILOT_BUNDLES_DIR, make_registry
from tests.test_asset_models import manifest_entry
from tests.test_asset_panels import (
    _downstream_bundle,
    _downstream_producer,
    _panel_def,
    _qc_bundle,
    _qc_producer,
)

PILOT_BUNDLE = "read-coverage-v1-GCF_009858895.2-7de8c9abc64d-b70aae62"


def _with_real_content(entry: dict) -> tuple:
    """The entry with every file's size and sha256 those of some content,
    and that content by URL."""
    contents = {}

    def fill(file: dict) -> None:
        content = f"the bytes of {file['filename']}".encode()
        file["size"] = len(content)
        file["sha256"] = hashlib.sha256(content).hexdigest()
        contents[str(httpx.URL(file["url"]))] = content

    for file in [*entry["files"], entry["ro_crate"]]:
        fill(file)
        if file.get("index"):
            fill(file["index"])
    return entry, contents


class PublicGalaxy:
    """Serves each published file to anyone, with knobs for each way a file
    can stop being what its manifest says."""

    def __init__(self, contents: dict):
        self.contents: Dict[str, bytes] = dict(contents)
        self.status: Dict[str, int] = {}
        self.unreachable: Set[str] = set()
        self.requests: List[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert "x-api-key" not in request.headers
        self.requests.append(request)
        url = str(request.url)
        if url in self.unreachable:
            raise httpx.ConnectError("connection refused", request=request)
        if url in self.status:
            return httpx.Response(self.status[url], json={"err_msg": "no"})
        content = self.contents.get(url)
        if content is None:
            return httpx.Response(404, json={"err_msg": "no such dataset"})
        if request.method == "HEAD":
            return httpx.Response(200, headers={"content-length": str(len(content))})
        return httpx.Response(200, content=content)

    def client(self) -> AnonymousClient:
        return AnonymousClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def published(tmp_path):
    entry, contents = _with_real_content(manifest_entry())
    manifest = BundleManifest.model_validate(entry)
    bundles_dir = tmp_path / "bundles"
    write_manifest(manifest, manifest_path(bundles_dir, manifest))
    return manifest, bundles_dir, PublicGalaxy(contents)


def _check(galaxy, bundles_dir, **kwargs):
    with galaxy.client() as client:
        return check_bundles(
            client, bundles_dir=bundles_dir, registry=make_registry(), **kwargs
        )


def _url(manifest, filename):
    for file in [*manifest.files, manifest.ro_crate]:
        if file.filename == filename:
            return str(httpx.URL(file.url))
        if file.index is not None and file.index.filename == filename:
            return str(httpx.URL(file.index.url))
    raise KeyError(filename)


@pytest.mark.parametrize("deep", [False, True])
def test_all_good(published, deep):
    manifest, bundles_dir, galaxy = published
    report = _check(galaxy, bundles_dir, deep=deep)
    assert report.ok
    assert (report.bundles, report.files) == (1, 5)
    methods = {request.method for request in galaxy.requests}
    assert methods == ({"HEAD", "GET"} if deep else {"HEAD"})
    assert report.summary().endswith("1 bundle, 5 files: no problems")


def test_wrong_size(published):
    manifest, bundles_dir, galaxy = published
    galaxy.contents[_url(manifest, "coverage.bw")] += b" and then some"
    report = _check(galaxy, bundles_dir)
    [problem] = report.problems
    assert (problem.where, problem.filename) == (manifest.bundle_id, "coverage.bw")
    assert "the manifest says" in problem.message


@pytest.mark.parametrize("status", [403, 404])
def test_made_private_or_purged(published, status):
    manifest, bundles_dir, galaxy = published
    url = _url(manifest, "alignments.bam.bai")
    galaxy.status[url] = status
    report = _check(galaxy, bundles_dir, deep=True)
    [problem] = report.problems
    assert problem.filename == "alignments.bam.bai"
    assert problem.message == f"anonymous HEAD {url} -> {status}"
    assert str(problem) == f"{manifest.bundle_id} alignments.bam.bai: {problem.message}"
    # A file that failed its HEAD isn't downloaded too.
    assert not [r for r in galaxy.requests if r.method == "GET" and str(r.url) == url]


def test_changed_content_is_caught_only_by_a_deep_check(published):
    manifest, bundles_dir, galaxy = published
    url = _url(manifest, "ro-crate.zip")
    original = galaxy.contents[url]
    galaxy.contents[url] = bytes(reversed(original))
    assert len(galaxy.contents[url]) == len(original)

    assert _check(galaxy, bundles_dir).ok

    report = _check(galaxy, bundles_dir, deep=True)
    [problem] = report.problems
    assert problem.filename == "ro-crate.zip"
    assert problem.message.startswith("sha256 is ")


def test_network_error_is_a_problem_and_the_rest_are_still_checked(published):
    manifest, bundles_dir, galaxy = published
    galaxy.unreachable.add(_url(manifest, "alignments.bam"))
    galaxy.status[_url(manifest, "mapping-stats.txt")] = 403
    report = _check(galaxy, bundles_dir)
    assert report.files == 5
    assert [p.filename for p in report.problems] == [
        "alignments.bam",
        "mapping-stats.txt",
    ]
    assert "failed: connection refused" in report.problems[0].message


def test_missing_content_length(published):
    manifest, bundles_dir, galaxy = published

    def no_length(request):
        response = galaxy.handler(request)
        del response.headers["content-length"]
        return response

    with AnonymousClient(transport=httpx.MockTransport(no_length)) as client:
        report = check_bundles(client, bundles_dir, make_registry())
    assert len(report.problems) == 5
    assert all("no Content-Length" in p.message for p in report.problems)


@pytest.mark.parametrize(
    "respell",
    [
        lambda n: f"+{n}",
        lambda n: f"{n[0]}_{n[1:]}",
        lambda n: f" {n} ",
    ],
    ids=["plus", "underscore", "spaces"],
)
def test_a_content_length_the_publisher_refuses_is_a_problem(published, respell):
    """Only plain digits count, as when publishing: int() would also read
    "+25", "2_5" and " 25 " as 25."""
    manifest, bundles_dir, galaxy = published

    def respelled(request):
        response = galaxy.handler(request)
        length = response.headers["content-length"]
        response.headers["content-length"] = respell(length)
        return response

    with AnonymousClient(transport=httpx.MockTransport(respelled)) as client:
        report = check_bundles(client, bundles_dir, make_registry())
    assert len(report.problems) == 5
    assert all("gives Content-Length" in p.message for p in report.problems)


def test_invalid_manifest(published):
    manifest, bundles_dir, galaxy = published
    path = manifest_path(bundles_dir, manifest)
    entry = json.loads(path.read_text())
    entry["files"][0]["size"] = -1
    path.write_text(json.dumps(entry))
    report = _check(galaxy, bundles_dir)
    [problem] = report.problems
    assert problem.where == manifest.bundle_id
    assert problem.message.startswith("invalid manifest: ")
    assert "\n" not in str(problem)
    assert galaxy.requests == []


def test_manifest_that_no_longer_matches_its_producer(published):
    manifest, bundles_dir, galaxy = published
    # Registered, but as a later version only.
    with galaxy.client() as client:
        report = check_bundles(client, bundles_dir, make_registry(2))
    [problem] = report.problems
    assert "no producer read-coverage v1 is registered" in problem.message


def test_one_bundle(published):
    manifest, bundles_dir, galaxy = published
    assert _check(galaxy, bundles_dir, bundle_id=manifest.bundle_id).bundles == 1

    report = _check(galaxy, bundles_dir, bundle_id="nope")
    [problem] = report.problems
    assert problem.where == "nope"
    assert report.bundles == 0


def test_missing_bundles_dir(tmp_path, published):
    _, _, galaxy = published
    report = _check(galaxy, tmp_path / "nowhere")
    assert not report.ok


def test_empty_bundles_dir_is_fine(tmp_path, published):
    _, _, galaxy = published
    (tmp_path / "empty").mkdir()
    report = _check(galaxy, tmp_path / "empty")
    assert report.ok and report.bundles == 0


# CLI


@pytest.fixture
def cli_galaxy(published, monkeypatch):
    # No key or Galaxy URL: check must work without either.
    monkeypatch.delenv("GALAXY_URL", raising=False)
    monkeypatch.delenv("GALAXY_API_KEY", raising=False)
    manifest, bundles_dir, galaxy = published
    monkeypatch.setattr(
        publish_assets,
        "AnonymousClient",
        functools.partial(
            AnonymousClient, transport=httpx.MockTransport(galaxy.handler)
        ),
    )
    monkeypatch.setattr(
        "app.services.asset_check.ProducerRegistry.load",
        classmethod(lambda cls, *a, **k: make_registry()),
    )
    return manifest, bundles_dir, galaxy


def test_cli_check_passes_with_no_key(cli_galaxy, capsys):
    _, bundles_dir, _ = cli_galaxy
    argv = ["check", "--bundles-dir", str(bundles_dir), "--deep"]
    assert publish_assets.main(argv) == 0
    assert capsys.readouterr().out == ("deep-checked 1 bundle, 5 files: no problems\n")


def test_cli_check_reports_each_problem(cli_galaxy, capsys):
    manifest, bundles_dir, galaxy = cli_galaxy
    galaxy.status[_url(manifest, "coverage.bw")] = 403
    galaxy.status[_url(manifest, "ro-crate.zip")] = 404
    argv = ["check", "--bundles-dir", str(bundles_dir)]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith(f"{manifest.bundle_id} coverage.bw: ")
    assert lines[1].startswith(f"{manifest.bundle_id} ro-crate.zip: ")
    assert lines[2] == "checked 1 bundle, 5 files: 2 problems"


def test_pilot_bundle_passes_against_its_recorded_sizes():
    """The committed pilot bundle validates against the shipped registry;
    its files are served here from what the manifest records."""
    [path] = PILOT_BUNDLES_DIR.rglob(f"{PILOT_BUNDLE}.json")
    manifest = load_bundle(path, PILOT_BUNDLES_DIR, ProducerRegistry.load())

    def sized(request):
        for file in [*manifest.files, manifest.ro_crate]:
            for f in (file, file.index):
                if f is not None and str(httpx.URL(f.url)) == str(request.url):
                    return httpx.Response(200, headers={"content-length": str(f.size)})
        return httpx.Response(404)

    with AnonymousClient(transport=httpx.MockTransport(sized)) as client:
        report = check_bundles(client, PILOT_BUNDLES_DIR, bundle_id=PILOT_BUNDLE)
    assert report.ok, [str(p) for p in report.problems]
    assert report.files == 5


def test_check_bundles_validates_panels_and_upstream_links(tmp_path):
    panel = _panel_def()
    qc = _qc_bundle(panel)
    sel = _downstream_bundle(panel, qc)
    bundles_dir = tmp_path / "bundles"
    write_manifest(qc, manifest_path(bundles_dir, qc))
    write_manifest(sel, manifest_path(bundles_dir, sel))

    registry = ProducerRegistry([_qc_producer(), _downstream_producer()])
    panels = PanelRegistry([panel])
    contents = {}
    for manifest in (qc, sel):
        for f in manifest.published():
            contents[str(httpx.URL(f.url))] = b"x" * f.size
    galaxy = PublicGalaxy(contents)

    # Valid --bundle downstream check preserves upstream context in bundles_dir.
    with galaxy.client() as client:
        ok_report = check_bundles(
            client,
            bundles_dir=bundles_dir,
            registry=registry,
            panels=panels,
            bundle_id=sel.bundle_id,
        )
    assert ok_report.ok, [str(p) for p in ok_report.problems]
    assert ok_report.bundles == 1

    # Unregistered panel is rejected without hitting Galaxy.
    galaxy.requests.clear()
    with galaxy.client() as client:
        no_panel = check_bundles(
            client, bundles_dir=bundles_dir, registry=registry, panels=PanelRegistry([])
        )
    assert not no_panel.ok
    assert len(no_panel.problems) == 2
    assert all("no panel p-vivax" in p.message for p in no_panel.problems)
    assert galaxy.requests == []

    # Broken upstream link is rejected both for full dir and --bundle downstream.
    manifest_path(bundles_dir, qc).unlink()
    with galaxy.client() as client:
        bad_upstream = check_bundles(
            client,
            bundles_dir=bundles_dir,
            registry=registry,
            panels=panels,
            bundle_id=sel.bundle_id,
        )
    assert not bad_upstream.ok
    assert "unknown upstream bundle" in bad_upstream.problems[0].message
    assert galaxy.requests == []
