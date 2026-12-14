"""Tests for batches: a producer run on a list of subjects, against the
publisher's fake Galaxy."""

import functools
import json
import os
import re

import httpx
import pytest
import yaml

from app.models.assets import Producer, Subject
from app.services import asset_batch
from app.services.asset_batch import (
    FAILED,
    PUBLISHED,
    SKIPPED,
    WOULD_RUN,
    BatchError,
    load_batch,
    plan_batch,
    run_batch,
)
from app.services.asset_galaxy import GalaxyClient
from app.services.asset_publisher import AssetPublisher
from app.services.asset_registry import ASSETS_DIR, ProducerRegistry, RegistryError
from app.services.asset_store import load_manifest, manifests_for_subject
from scripts import publish_assets
from tests.test_asset_publisher import (
    ACCESSION,
    CATALOG,
    GALAXY,
    KEY,
    OTHER_ACCESSION,
    READS,
    FakeGalaxy,
)

BAD_READS = b"@bad\nNNNNNNNNNN\n+\nIIIIIIIIII\n"
THIRD_ACCESSION = "GCA_900093555.2"


class BatchGalaxy(FakeGalaxy):
    """The publisher's fake Galaxy, with the jobs of any run on BAD_READS
    erroring, and a hook called on every request."""

    def __init__(self):
        super().__init__()
        self.before = None

    def invoke(self, workflow_instance, payload):
        invocation = super().invoke(workflow_instance, payload)
        contents = {
            self.datasets[r["id"]]["content"] for r in payload["inputs"].values()
        }
        if BAD_READS in contents:
            for job in self.jobs[invocation["id"]]:
                job["state"] = "error"
        return invocation

    def handler(self, request):
        if self.before is not None:
            self.before(request)
        return super().handler(request)


@pytest.fixture
def galaxy():
    return BatchGalaxy()


@pytest.fixture
def producer():
    return ProducerRegistry.load().get("read-coverage", 1)


@pytest.fixture
def comparison_producer(producer):
    """A comparison producer backed by genome-alignment's two-input workflow,
    as in the publisher's tests."""
    data = producer.model_dump()
    data["workflow"] = {"file": "workflows/genome-alignment.gxwf.yml"}
    data["inputs"] = [
        {"label": "target", "datatype": "fasta", "source": "assembly_fasta"},
        {
            "label": "query",
            "datatype": "fasta",
            "source": "compared_assembly_fasta",
        },
    ]
    return Producer.model_validate(data)


@pytest.fixture
def reads(tmp_path):
    good = tmp_path / "reads.fastqsanger"
    good.write_bytes(READS)
    bad = tmp_path / "bad.fastqsanger"
    bad.write_bytes(BAD_READS)
    return {"good": good, "bad": bad}


@pytest.fixture
def bundles_dir(tmp_path):
    return tmp_path / "bundles"


def write_batch(tmp_path, items, producer="read-coverage", version=1, name="b.yml"):
    path = tmp_path / name
    path.write_text(
        yaml.safe_dump({"producer": producer, "version": version, "items": items})
    )
    return path


def make_publisher(galaxy, bundles_dir, assemblies=CATALOG):
    client = GalaxyClient(GALAXY, KEY, transport=httpx.MockTransport(galaxy.handler))
    return AssetPublisher(
        client,
        assemblies,
        bundles_dir=bundles_dir,
        poll_interval=0,
        sleep=lambda _: None,
        gene_models={},
    )


def by_status(outcomes):
    return [o.status for o in outcomes]


# The batch file


def test_load_batch_resolves_inputs_beside_the_file(tmp_path, reads):
    path = write_batch(
        tmp_path,
        [
            {"assembly": ACCESSION, "inputs": {"reads": "reads.fastqsanger"}},
            {"assembly": OTHER_ACCESSION, "inputs": {"reads": "https://x.test/r.fq"}},
        ],
    )
    batch = load_batch(path, ProducerRegistry.load(), CATALOG, gene_models={})
    assert (batch.producer.id, batch.producer.version) == ("read-coverage", 1)
    assert [i.inputs["reads"] for i in batch.items] == [
        str(reads["good"]),
        "https://x.test/r.fq",
    ]


@pytest.mark.parametrize(
    "document, message",
    [
        ("producer: [", "isn't YAML"),
        ("- a list", "isn't a batch"),
        ({"producer": "read-coverage", "version": 1, "items": []}, "items"),
        (
            {"producer": "read-coverage", "version": 1, "items": [{"assembly": "x"}]},
            "item 1.assembly: ",
        ),
        (
            {
                "producer": "read-coverage",
                "version": 1,
                "items": [{"assembly": ACCESSION, "colour": "red"}],
            },
            "colour",
        ),
        (
            {"producer": "no-such", "version": 1, "items": [{"assembly": ACCESSION}]},
            "no-such",
        ),
    ],
)
def test_a_malformed_batch_is_refused(tmp_path, document, message):
    path = tmp_path / "b.yml"
    path.write_text(document if isinstance(document, str) else yaml.safe_dump(document))
    with pytest.raises(BatchError, match=message):
        load_batch(path, ProducerRegistry.load(), CATALOG, gene_models={})


def test_a_schema_problem_numbers_items_as_the_other_problems_do(tmp_path):
    path = write_batch(
        tmp_path, [{"assembly": ACCESSION, "inputs": {"reads": "r.fq"}}, {"colour": 1}]
    )
    with pytest.raises(BatchError) as raised:
        load_batch(path, ProducerRegistry.load(), CATALOG, gene_models={})
    assert [p.split(":")[0] for p in raised.value.problems] == [
        "item 2.assembly",
        "item 2.colour",
    ]


def test_a_yaml_error_does_not_quote_the_file(tmp_path):
    # PyYAML's own message quotes the line it stopped on, credentials and all.
    path = tmp_path / "b.yml"
    path.write_text(
        "producer: read-coverage\nversion: 1\nitems:\n"
        '  - {assembly: X, inputs: {reads: "https://x.test/r.fq?token=SECRET}\n'
    )
    with pytest.raises(BatchError, match="isn't YAML") as raised:
        load_batch(path, ProducerRegistry.load(), CATALOG, gene_models={})
    assert "SECRET" not in str(raised.value)
    assert "line 4" in str(raised.value)


def test_a_yaml_error_with_no_place_still_refuses_the_file(tmp_path):
    # A control character stops PyYAML's reader, whose error has no problem
    # or mark to report.
    path = tmp_path / "b.yml"
    path.write_text("producer: read-coverage\x07\nversion: 1\n")
    with pytest.raises(BatchError) as raised:
        load_batch(path, ProducerRegistry.load(), CATALOG, gene_models={})
    assert raised.value.problems == ["isn't YAML: can't be parsed"]


def test_a_file_that_isnt_utf8_is_refused(tmp_path):
    path = tmp_path / "b.yml"
    path.write_bytes(b"producer: read-coverage\nversion: \xff\n")
    with pytest.raises(BatchError) as raised:
        load_batch(path, ProducerRegistry.load(), CATALOG, gene_models={})
    [problem] = raised.value.problems
    assert problem.startswith("can't read it: 'utf-8' codec can't decode")


def test_an_unknown_home_directory_is_an_item_problem(tmp_path, reads):
    path = write_batch(
        tmp_path,
        [
            {"assembly": ACCESSION, "inputs": {"reads": "~no-such-user-x/r.fq"}},
            {"assembly": "GCF_999999999.1", "inputs": {"reads": "reads.fastqsanger"}},
        ],
    )
    with pytest.raises(BatchError) as raised:
        load_batch(path, ProducerRegistry.load(), CATALOG, gene_models={})
    problems = raised.value.problems
    assert len(problems) == 2
    assert problems[0].startswith(f"item 1 ({ACCESSION}): input reads:")
    assert problems[1].startswith("item 2 (GCF_999999999.1):")


def test_every_bad_item_is_reported_before_anything_runs(tmp_path, reads):
    path = write_batch(
        tmp_path,
        [
            {"assembly": ACCESSION, "inputs": {"reads": "reads.fastqsanger"}},
            # Not in the catalog.
            {"assembly": "GCF_999999999.1", "inputs": {"reads": "reads.fastqsanger"}},
            # A comparison, for a producer that compares nothing.
            {
                "assembly": OTHER_ACCESSION,
                "compare_to": ACCESSION,
                "inputs": {"reads": "reads.fastqsanger"},
            },
            # The genome comes from the assembly.
            {
                "assembly": OTHER_ACCESSION,
                "inputs": {"reads": "reads.fastqsanger", "genome": "g.fasta"},
            },
            # No reads.
            {"assembly": OTHER_ACCESSION},
            # No such file.
            {"assembly": OTHER_ACCESSION, "inputs": {"reads": "missing.fq"}},
            # The same subject as item 1.
            {"assembly": ACCESSION, "inputs": {"reads": "bad.fastqsanger"}},
        ],
    )
    with pytest.raises(BatchError) as raised:
        load_batch(path, ProducerRegistry.load(), CATALOG, gene_models={})
    problems = raised.value.problems
    assert len(problems) == 6
    assert problems[0].startswith("item 2 (GCF_999999999.1):")
    assert "isn't an assembly in the BRC catalog" in problems[0]
    assert "doesn't compare assemblies" in problems[1]
    assert "input genome" in problems[2] and "don't pass it" in problems[2]
    assert "missing reads" in problems[3]
    assert "neither a file nor a URL" in problems[4]
    assert problems[5] == f"item 7 ({ACCESSION}): the same subject as item 1"


def test_a_comparison_batch_is_checked_as_run_checks_it(tmp_path, comparison_producer):
    registry = ProducerRegistry([comparison_producer])
    assemblies = CATALOG | {THIRD_ACCESSION}
    path = write_batch(
        tmp_path,
        [
            {"assembly": ACCESSION, "compare_to": OTHER_ACCESSION},
            {"assembly": ACCESSION, "compare_to": THIRD_ACCESSION},
            {"assembly": OTHER_ACCESSION, "compare_to": ACCESSION},
            {"assembly": ACCESSION},
            {"assembly": ACCESSION, "compare_to": ACCESSION},
            {"assembly": ACCESSION, "compare_to": OTHER_ACCESSION},
        ],
    )
    with pytest.raises(BatchError) as raised:
        load_batch(path, registry, assemblies, gene_models={})
    assert [p.split(":")[0] for p in raised.value.problems] == [
        f"item 4 ({ACCESSION})",
        f"item 5 ({ACCESSION} vs {ACCESSION})",
        f"item 6 ({ACCESSION} vs {OTHER_ACCESSION})",
    ]
    assert "name the other assembly" in raised.value.problems[0]
    assert "with itself" in raised.value.problems[1]
    assert "the same subject as item 1" in raised.value.problems[2]


def test_all_shipped_example_batches_are_valid():
    assemblies, gene_models = publish_assets.catalog_index()
    registry = ProducerRegistry.load()
    paths = sorted((ASSETS_DIR / "batches").glob("*.yml"))
    assert {p.name for p in paths} >= {
        "example-genome-alignment.yml",
        "example-annotation-liftover.yml",
    }
    for path in paths:
        batch = load_batch(path, registry, assemblies, gene_models=gene_models)
        assert batch.producer.compares
        assert len(batch.items) >= 2


# Finding what's already published


def test_manifests_for_subject(galaxy, producer, reads, bundles_dir):
    publisher = make_publisher(galaxy, bundles_dir)
    result = publisher.run_and_publish(
        producer, ACCESSION, {"reads": str(reads["good"])}
    )
    [found] = manifests_for_subject(
        bundles_dir, "read-coverage", 1, Subject(assembly=ACCESSION)
    )
    assert found.bundle_id == result.manifest.bundle_id
    assert (
        manifests_for_subject(
            bundles_dir, "read-coverage", 2, Subject(assembly=ACCESSION)
        )
        == []
    )
    assert (
        manifests_for_subject(
            bundles_dir,
            "read-coverage",
            1,
            Subject(assembly=ACCESSION, compared_to=OTHER_ACCESSION),
        )
        == []
    )


# Running a batch


def batch_of(tmp_path, reads, *specs, registry=None):
    items = [
        {"assembly": accession, "inputs": {"reads": str(reads[which])}}
        for accession, which in specs
    ]
    return load_batch(
        write_batch(tmp_path, items),
        registry or ProducerRegistry.load(),
        CATALOG,
        gene_models={},
    )


def test_a_batch_publishes_every_item(galaxy, reads, bundles_dir, tmp_path):
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    planned = plan_batch(batch, bundles_dir)
    assert by_status(planned) == [WOULD_RUN, WOULD_RUN]
    outcomes = run_batch(make_publisher(galaxy, bundles_dir), batch, planned)
    assert by_status(outcomes) == [PUBLISHED, PUBLISHED]
    for outcome in outcomes:
        [path] = (bundles_dir / outcome.item.assembly).glob("*.json")
        assert load_manifest(path).bundle_id == outcome.bundle_id
        assert outcome.invocation_id is not None
    assert len(galaxy.imported) == 1


def test_a_published_subject_is_skipped_without_asking_galaxy(
    galaxy, producer, reads, bundles_dir, tmp_path
):
    first = make_publisher(galaxy, bundles_dir).run_and_publish(
        producer, ACCESSION, {"reads": str(reads["good"])}
    )
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    galaxy.requests.clear()
    histories = len(galaxy.history_names)

    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir), batch, plan_batch(batch, bundles_dir)
    )
    assert by_status(outcomes) == [SKIPPED, PUBLISHED]
    assert outcomes[0].bundle_id == first.manifest.bundle_id
    # Only the second item made a history.
    assert len(galaxy.history_names) == histories + 1

    # Run again: everything is done, and Galaxy hears nothing at all.
    galaxy.requests.clear()
    again = run_batch(
        make_publisher(galaxy, bundles_dir), batch, plan_batch(batch, bundles_dir)
    )
    assert by_status(again) == [SKIPPED, SKIPPED]
    assert galaxy.requests == []


def test_the_skip_is_by_subject_not_by_inputs(
    galaxy, producer, reads, bundles_dir, tmp_path
):
    make_publisher(galaxy, bundles_dir).run_and_publish(
        producer, ACCESSION, {"reads": str(reads["good"])}
    )
    batch = batch_of(tmp_path, reads, (ACCESSION, "bad"))
    assert by_status(plan_batch(batch, bundles_dir)) == [SKIPPED]


def test_a_comparison_batch_runs_and_skips_by_both_assemblies(
    galaxy, comparison_producer, bundles_dir, tmp_path
):
    assemblies = CATALOG | {THIRD_ACCESSION}
    first = make_publisher(galaxy, bundles_dir, assemblies).run_and_publish(
        comparison_producer, ACCESSION, {}, compared_to=OTHER_ACCESSION
    )
    path = write_batch(
        tmp_path,
        [
            {"assembly": ACCESSION, "compare_to": OTHER_ACCESSION},
            {"assembly": ACCESSION, "compare_to": THIRD_ACCESSION},
        ],
    )
    batch = load_batch(
        path, ProducerRegistry([comparison_producer]), assemblies, gene_models={}
    )
    # The same assembly twice: only what it's compared with tells them apart.
    planned = plan_batch(batch, bundles_dir)
    assert by_status(planned) == [SKIPPED, WOULD_RUN]
    assert planned[0].bundle_id == first.manifest.bundle_id

    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir, assemblies), batch, planned
    )
    assert by_status(outcomes) == [SKIPPED, PUBLISHED]
    manifest = load_manifest(bundles_dir / ACCESSION / f"{outcomes[1].bundle_id}.json")
    assert manifest.subject == Subject(assembly=ACCESSION, compared_to=THIRD_ACCESSION)
    assert by_status(plan_batch(batch, bundles_dir)) == [SKIPPED, SKIPPED]


def test_rerun_publishes_a_new_bundle_beside(
    galaxy, producer, reads, bundles_dir, tmp_path
):
    first = make_publisher(galaxy, bundles_dir).run_and_publish(
        producer, ACCESSION, {"reads": str(reads["good"])}
    )
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"))
    planned = plan_batch(batch, bundles_dir, rerun=True)
    assert by_status(planned) == [WOULD_RUN]
    [outcome] = run_batch(
        make_publisher(galaxy, bundles_dir), batch, planned, force=True
    )
    assert outcome.status == PUBLISHED
    assert outcome.bundle_id != first.manifest.bundle_id
    assert len(list((bundles_dir / ACCESSION).glob("*.json"))) == 2


def test_a_skip_names_the_newest_bundle(galaxy, producer, reads, bundles_dir, tmp_path):
    publisher = make_publisher(galaxy, bundles_dir)
    for force in (False, True):
        publisher.run_and_publish(
            producer, ACCESSION, {"reads": str(reads["good"])}, force=force
        )
    # Newest by when it was published, which the file names don't follow:
    # make the first by name the newer.
    paths = sorted((bundles_dir / ACCESSION).glob("*.json"))
    for path, published_at in zip(
        paths, ["2026-02-01T00:00:00Z", "2026-01-01T00:00:00Z"], strict=True
    ):
        manifest = json.loads(path.read_text())
        manifest["published_at"] = published_at
        path.write_text(json.dumps(manifest))

    batch = batch_of(tmp_path, reads, (ACCESSION, "good"))
    [planned] = plan_batch(batch, bundles_dir)
    assert planned.status == SKIPPED
    assert planned.bundle_id == paths[0].stem


def test_a_recipe_published_meanwhile_is_skipped(
    galaxy, producer, reads, bundles_dir, tmp_path
):
    """Planned to run, but the same recipe was published since (by another
    batch, say): the publisher's own check stops it before invoking."""
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"))
    planned = plan_batch(batch, bundles_dir)
    first = make_publisher(galaxy, bundles_dir).run_and_publish(
        producer, ACCESSION, {"reads": str(reads["good"])}
    )
    invoked = len(galaxy.invoke_payloads)
    [outcome] = run_batch(make_publisher(galaxy, bundles_dir), batch, planned)
    assert outcome.status == SKIPPED
    assert outcome.bundle_id == first.manifest.bundle_id
    assert len(galaxy.invoke_payloads) == invoked


def test_a_recipe_published_while_its_run_ran_keeps_the_run(
    galaxy, producer, reads, bundles_dir, tmp_path
):
    """Invoked, but the same recipe was published before this run was:
    skipped, with the invocation kept in case it's wanted."""
    theirs = []

    def publish_it_first(request):
        # Someone else publishes the recipe once the batch waits on its run.
        if request.method == "GET" and request.url.path.startswith("/api/invocations/"):
            galaxy.before = None
            theirs.append(
                make_publisher(galaxy, bundles_dir).run_and_publish(
                    producer, ACCESSION, {"reads": str(reads["good"])}
                )
            )

    galaxy.before = publish_it_first
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir), batch, plan_batch(batch, bundles_dir)
    )
    assert by_status(outcomes) == [SKIPPED, PUBLISHED]
    [other] = theirs
    assert outcomes[0].bundle_id == other.manifest.bundle_id
    # The batch's own run of it, not the one that was published.
    assert outcomes[0].invocation_id == next(iter(galaxy.invocations))
    assert outcomes[0].invocation_id != other.manifest.galaxy.invocation_id
    assert len(list((bundles_dir / ACCESSION).glob("*.json"))) == 1


def test_a_failing_item_doesnt_stop_the_rest(galaxy, reads, bundles_dir, tmp_path):
    batch = batch_of(tmp_path, reads, (OTHER_ACCESSION, "bad"), (ACCESSION, "good"))
    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir),
        batch,
        plan_batch(batch, bundles_dir),
    )
    assert by_status(outcomes) == [FAILED, PUBLISHED]
    failed = outcomes[0]
    assert failed.invocation_id in galaxy.invocations
    assert "is error" in failed.error
    assert f"publish --invocation {failed.invocation_id}" in failed.line()
    assert not (bundles_dir / OTHER_ACCESSION).exists() or not list(
        (bundles_dir / OTHER_ACCESSION).glob("*.json")
    )


def test_an_unexpected_error_is_one_items_failure(galaxy, reads, bundles_dir, tmp_path):
    def explode(request):
        if b"bad.fastqsanger" in request.content:
            raise KeyError("odd response")

    galaxy.before = explode
    batch = batch_of(tmp_path, reads, (OTHER_ACCESSION, "bad"), (ACCESSION, "good"))
    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir), batch, plan_batch(batch, bundles_dir)
    )
    assert by_status(outcomes) == [FAILED, PUBLISHED]
    assert outcomes[0].invocation_id is None
    assert "KeyError" in outcomes[0].error


def test_an_unexpected_error_while_publishing_is_one_items_failure(
    galaxy, reads, bundles_dir, tmp_path
):
    # Every item is invoked by the time one is waited on, so an error that
    # got out here would lose them all.
    def explode(request):
        first = next(iter(galaxy.invocations), None)
        if request.method == "GET" and request.url.path == f"/api/invocations/{first}":
            raise KeyError("odd response")

    galaxy.before = explode
    batch = batch_of(tmp_path, reads, (OTHER_ACCESSION, "good"), (ACCESSION, "good"))
    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir), batch, plan_batch(batch, bundles_dir)
    )
    assert by_status(outcomes) == [FAILED, PUBLISHED]
    assert [o.invocation_id for o in outcomes] == list(galaxy.invocations)
    assert "KeyError" in outcomes[0].error
    assert f"publish --invocation {outcomes[0].invocation_id}" in outcomes[0].line()


def test_an_interrupted_batch_still_reports_every_invocation(
    galaxy, reads, bundles_dir, tmp_path
):
    # Ctrl-C while the second item is waited on: the first is published,
    # and the other two keep the invocations they can be finished from.
    waited = set()

    def interrupt(request):
        path = request.url.path
        if request.method == "GET" and re.fullmatch(r"/api/invocations/\w+", path):
            waited.add(path)
            if len(waited) == 2:
                raise KeyboardInterrupt

    galaxy.before = interrupt
    assemblies = CATALOG | {THIRD_ACCESSION}
    items = [
        {"assembly": accession, "inputs": {"reads": str(reads["good"])}}
        for accession in (ACCESSION, OTHER_ACCESSION, THIRD_ACCESSION)
    ]
    batch = load_batch(
        write_batch(tmp_path, items),
        ProducerRegistry.load(),
        assemblies,
        gene_models={},
    )
    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir, assemblies),
        batch,
        plan_batch(batch, bundles_dir),
    )
    assert by_status(outcomes) == [PUBLISHED, FAILED, FAILED]
    assert [o.invocation_id for o in outcomes] == list(galaxy.invocations)
    for outcome in outcomes[1:]:
        assert outcome.error == "interrupted"
        assert f"publish --invocation {outcome.invocation_id}" in outcome.line()
    # The third item was never waited on.
    assert len(waited) == 2


def test_a_batch_interrupted_while_invoking_invokes_nothing_more(
    galaxy, reads, bundles_dir, tmp_path
):
    def interrupt(request):
        if request.method == "POST" and request.url.path.endswith("/invocations"):
            if len(galaxy.invoke_payloads) == 1:
                raise KeyboardInterrupt

    galaxy.before = interrupt
    assemblies = CATALOG | {THIRD_ACCESSION}
    items = [
        {"assembly": accession, "inputs": {"reads": str(reads["good"])}}
        for accession in (ACCESSION, OTHER_ACCESSION, THIRD_ACCESSION)
    ]
    batch = load_batch(
        write_batch(tmp_path, items),
        ProducerRegistry.load(),
        assemblies,
        gene_models={},
    )
    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir, assemblies),
        batch,
        plan_batch(batch, bundles_dir),
    )
    assert by_status(outcomes) == [FAILED, FAILED, FAILED]
    assert all(o.error == "interrupted" for o in outcomes)
    [invocation_id] = galaxy.invocations
    assert [o.invocation_id for o in outcomes] == [invocation_id, None, None]
    assert not bundles_dir.exists() or not list(bundles_dir.rglob("*.json"))


def test_a_batch_interrupted_while_finding_its_workflow_still_reports(
    galaxy, reads, bundles_dir, tmp_path
):
    def interrupt(request):
        if request.method == "GET" and request.url.path == "/api/workflows":
            raise KeyboardInterrupt

    galaxy.before = interrupt
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir), batch, plan_batch(batch, bundles_dir)
    )
    assert by_status(outcomes) == [FAILED, FAILED]
    assert all(o.error == "interrupted" for o in outcomes)
    assert galaxy.invoke_payloads == []


def test_every_item_is_invoked_before_any_is_waited_on(
    galaxy, reads, bundles_dir, tmp_path
):
    # Galaxy runs the invocations side by side; the batch only waits on
    # them, one at a time, once they've all started.
    seen = []

    def record(request):
        seen.append((request.method, request.url.path))

    galaxy.before = record
    assemblies = CATALOG | {THIRD_ACCESSION}
    items = [
        {"assembly": accession, "inputs": {"reads": str(reads["good"])}}
        for accession in (ACCESSION, OTHER_ACCESSION, THIRD_ACCESSION)
    ]
    batch = load_batch(
        write_batch(tmp_path, items),
        ProducerRegistry.load(),
        assemblies,
        gene_models={},
    )
    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir, assemblies),
        batch,
        plan_batch(batch, bundles_dir),
    )
    assert by_status(outcomes) == [PUBLISHED] * 3
    invoked = [
        i
        for i, (method, path) in enumerate(seen)
        if method == "POST" and path.endswith("/invocations")
    ]
    waited = [
        i
        for i, (method, path) in enumerate(seen)
        if method == "GET" and path.startswith("/api/invocations/")
    ]
    assert len(invoked) == 3
    assert max(invoked) < min(waited)


def test_the_workflow_is_found_before_any_item_starts(
    galaxy, reads, bundles_dir, tmp_path
):
    # Each item's run creates its history before it looks the workflow up,
    # so only the batch's own lookup comes first.
    seen = []

    def record(request):
        seen.append((request.method, request.url.path))

    galaxy.before = record
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir), batch, plan_batch(batch, bundles_dir)
    )
    assert by_status(outcomes) == [PUBLISHED, PUBLISHED]
    first_lookup = seen.index(("GET", "/api/workflows"))
    first_import = seen.index(("POST", "/api/workflows"))
    first_history = seen.index(("POST", "/api/histories"))
    assert first_lookup < first_import < first_history
    assert len(galaxy.imported) == 1


def test_an_unreadable_manifest_fails_its_item_rather_than_guess(
    galaxy, reads, bundles_dir, tmp_path
):
    broken = bundles_dir / ACCESSION / f"read-coverage-v1-{ACCESSION}-0-0.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{")
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    planned = plan_batch(batch, bundles_dir)
    assert by_status(planned) == [FAILED, WOULD_RUN]
    assert broken.name in planned[0].error

    # Running the plan leaves that item alone: it isn't run on a guess.
    outcomes = run_batch(make_publisher(galaxy, bundles_dir), batch, planned)
    assert by_status(outcomes) == [FAILED, PUBLISHED]
    assert outcomes[0] == planned[0]
    assert galaxy.history_names == [f"BRC assets: read-coverage v1 {OTHER_ACCESSION}"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read anything")
@pytest.mark.parametrize("unreadable", ["bundles dir", "assembly's dir", "manifest"])
def test_a_bundles_dir_that_cant_be_read_fails_its_item(
    galaxy, producer, reads, bundles_dir, tmp_path, unreadable
):
    # A bundle may be there, so the item isn't run on the guess that none is.
    published = make_publisher(galaxy, bundles_dir).run_and_publish(
        producer, ACCESSION, {"reads": str(reads["good"])}
    )
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"))
    locked = {
        "bundles dir": bundles_dir,
        "assembly's dir": bundles_dir / ACCESSION,
        "manifest": published.path,
    }[unreadable]
    mode = locked.stat().st_mode
    locked.chmod(0)
    try:
        [planned] = plan_batch(batch, bundles_dir)
    finally:
        locked.chmod(mode)
    assert planned.status == FAILED
    assert "can't tell whether it's published" in planned.error
    assert "Permission denied" in planned.error


def test_a_bug_in_the_skip_check_isnt_an_items_problem(
    reads, bundles_dir, tmp_path, monkeypatch
):
    def bug(*args):
        raise KeyError("subject")

    monkeypatch.setattr(asset_batch, "manifests_for_subject", bug)
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"))
    with pytest.raises(KeyError):
        plan_batch(batch, bundles_dir)


def test_galaxy_failing_before_any_item_fails_every_item(
    galaxy, reads, bundles_dir, tmp_path
):
    def down(request):
        raise httpx.ConnectError("down")

    galaxy.before = down
    batch = batch_of(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    outcomes = run_batch(
        make_publisher(galaxy, bundles_dir), batch, plan_batch(batch, bundles_dir)
    )
    assert by_status(outcomes) == [FAILED, FAILED]
    assert all("down" in o.error for o in outcomes)


# The CLI


@pytest.fixture
def cli_galaxy(galaxy, monkeypatch, tmp_path):
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    (catalog / "assemblies.json").write_text(
        json.dumps([{"accession": a} for a in sorted(CATALOG)])
    )
    monkeypatch.setenv("CATALOG_PATH", str(catalog))
    monkeypatch.setenv("GALAXY_URL", GALAXY)
    monkeypatch.setenv("GALAXY_API_KEY", KEY)
    monkeypatch.setattr(
        publish_assets,
        "GalaxyClient",
        functools.partial(GalaxyClient, transport=httpx.MockTransport(galaxy.handler)),
    )
    monkeypatch.setattr(
        publish_assets,
        "AssetPublisher",
        functools.partial(AssetPublisher, sleep=lambda _: None),
    )
    return galaxy


def cli_batch(tmp_path, reads, *specs):
    items = [
        {"assembly": accession, "inputs": {"reads": str(reads[which])}}
        for accession, which in specs
    ]
    return write_batch(tmp_path, items)


def test_cli_batch_summary_and_exit_status(
    cli_galaxy, reads, bundles_dir, tmp_path, capsys
):
    path = cli_batch(tmp_path, reads, (OTHER_ACCESSION, "bad"), (ACCESSION, "good"))
    summary = tmp_path / "summary.json"
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir)]
    argv += ["--poll-interval", "0", "--summary", str(summary)]

    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    out = capsys.readouterr()
    assert KEY not in out.out + out.err
    lines = out.out.strip().splitlines()
    assert lines[0].startswith(f"item 1  {OTHER_ACCESSION}  failed: ")
    assert "publish --invocation" in lines[0]
    assert lines[1].startswith(f"item 2  {ACCESSION}  published: read-coverage-v1-")
    assert lines[-1] == "2 items: 1 published, 0 skipped, 1 failed"

    report = json.loads(summary.read_text())
    assert report["producer"] == {"id": "read-coverage", "version": 1}
    assert report["dry_run"] is False
    [failed, published] = report["items"]
    assert failed["status"] == "failed" and failed["invocation_id"]
    assert failed["assembly"] == OTHER_ACCESSION and failed["compare_to"] is None
    assert published["status"] == "published"
    assert published["bundle_id"] == lines[1].split()[-1]

    # Fix the failing item's reads and run again: the published one is
    # skipped, and now nothing fails.
    reads["bad"].write_bytes(READS + b"@r2\nACGT\n+\nIIII\n")
    assert publish_assets.main(argv) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0].startswith(f"item 1  {OTHER_ACCESSION}  published: ")
    assert lines[1].startswith(f"item 2  {ACCESSION}  skipped: already published as ")
    assert lines[-1] == "2 items: 1 published, 1 skipped, 0 failed"


def test_cli_batch_rerun_publishes_beside(
    cli_galaxy, producer, reads, bundles_dir, tmp_path, capsys
):
    first = make_publisher(cli_galaxy, bundles_dir).run_and_publish(
        producer, ACCESSION, {"reads": str(reads["good"])}
    )
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"))
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir), "--rerun"]
    assert publish_assets.main(argv) == 0
    [line, count] = capsys.readouterr().out.strip().splitlines()
    assert line.startswith(f"item 1  {ACCESSION}  published: ")
    assert line.split()[-1] != first.manifest.bundle_id
    assert count == "1 item: 1 published, 0 skipped, 0 failed"
    assert len(list((bundles_dir / ACCESSION).glob("*.json"))) == 2


def test_cli_batch_passes_object_stores_through(
    cli_galaxy, reads, bundles_dir, tmp_path
):
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir)]
    argv += ["--intermediate-object-store", "scratch"]
    argv += ["--outputs-object-store", "permanent"]
    assert publish_assets.main(argv) == 0
    assert len(cli_galaxy.invoke_payloads) == 2
    for payload in cli_galaxy.invoke_payloads:
        assert payload["preferred_intermediate_object_store_id"] == "scratch"
        assert payload["preferred_outputs_object_store_id"] == "permanent"


def test_cli_batch_passes_its_timeout_to_each_wait(
    cli_galaxy, reads, bundles_dir, tmp_path, capsys
):
    cli_galaxy.job_states = ["running"] * 3
    polls = []

    def give_up(request):
        # Without the timeout the wait would never end; end it another way.
        if request.method == "GET" and request.url.path.startswith("/api/invocations/"):
            polls.append(request.url.path)
            if len(polls) > 100:
                raise RuntimeError("still polling")

    cli_galaxy.before = give_up
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir), "--timeout", "0"]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    lines = capsys.readouterr().out.strip().splitlines()
    # Both were invoked, and each wait gave up on its own invocation.
    assert len(cli_galaxy.invocations) == 2
    for line, invocation_id in zip(lines[:-1], cli_galaxy.invocations, strict=True):
        assert (
            f"failed: gave up after 0s waiting for invocation {invocation_id}" in line
        )
    assert lines[-1] == "2 items: 0 published, 0 skipped, 2 failed"


def test_cli_batch_dry_run_touches_nothing(
    cli_galaxy, producer, reads, bundles_dir, tmp_path, capsys
):
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    summary = tmp_path / "summary.json"
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir), "--dry-run"]
    argv += ["--summary", str(summary)]
    assert publish_assets.main(argv) == 0
    out = capsys.readouterr().out
    assert f"item 1  {ACCESSION}  would run" in out
    assert cli_galaxy.requests == []
    assert not bundles_dir.exists()

    make_publisher(cli_galaxy, bundles_dir).run_and_publish(
        producer, ACCESSION, {"reads": str(reads["good"])}
    )
    cli_galaxy.requests.clear()
    before = sorted(p for p in bundles_dir.rglob("*"))
    assert publish_assets.main(argv) == 0
    out = capsys.readouterr().out
    assert f"item 1  {ACCESSION}  skipped: already published as " in out
    assert f"item 2  {OTHER_ACCESSION}  would run" in out
    assert cli_galaxy.requests == []
    assert sorted(p for p in bundles_dir.rglob("*")) == before
    assert out.strip().splitlines()[-1] == "2 items: 1 would run, 1 skipped, 0 failed"
    report = json.loads(summary.read_text())
    assert report["dry_run"] is True
    assert [i["status"] for i in report["items"]] == ["skipped", "would-run"]
    assert report["items"][1]["inputs"] == {"reads": str(reads["good"])}


def test_cli_batch_reports_an_interrupt_then_still_dies_of_it(
    cli_galaxy, reads, bundles_dir, tmp_path, capsys
):
    # A shell loop over batch files only stops if the batch dies of SIGINT,
    # which an uncaught KeyboardInterrupt still does once it's reported.
    def interrupt(request):
        if request.method == "GET" and request.url.path.startswith("/api/invocations/"):
            raise KeyboardInterrupt

    cli_galaxy.before = interrupt
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    summary = tmp_path / "summary.json"
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir)]
    argv += ["--poll-interval", "0", "--summary", str(summary)]
    with pytest.raises(KeyboardInterrupt):
        publish_assets.main(argv)
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[-1] == "2 items: 0 published, 0 skipped, 2 failed"
    assert all("failed: interrupted" in line for line in lines[:-1])
    report = json.loads(summary.read_text())
    assert [i["invocation_id"] for i in report["items"]] == list(cli_galaxy.invocations)


def test_cli_batch_reports_a_summary_it_cant_write(
    cli_galaxy, reads, bundles_dir, tmp_path, capsys
):
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"))
    summary = tmp_path / "no-such-dir" / "summary.json"
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir)]
    argv += ["--poll-interval", "0", "--summary", str(summary)]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    out = capsys.readouterr()
    # The run is still reported, and published.
    assert f"item 1  {ACCESSION}  published: " in out.out
    assert out.err.splitlines()[-1].startswith("error: can't write the summary: ")
    assert len(list((bundles_dir / ACCESSION).glob("*.json"))) == 1


def test_cli_batch_refuses_a_bad_file_before_galaxy(
    cli_galaxy, reads, bundles_dir, tmp_path, capsys
):
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"), (ACCESSION, "bad"))
    summary = tmp_path / "summary.json"
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir)]
    argv += ["--summary", str(summary)]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    err = capsys.readouterr().err
    assert "the same subject as item 1" in err
    assert cli_galaxy.requests == []
    assert not summary.exists()


def test_cli_batch_needs_galaxy_only_to_run_something(
    cli_galaxy, producer, reads, bundles_dir, tmp_path, monkeypatch, capsys
):
    make_publisher(cli_galaxy, bundles_dir).run_and_publish(
        producer, ACCESSION, {"reads": str(reads["good"])}
    )
    monkeypatch.delenv("GALAXY_API_KEY")
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"))
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir)]
    assert publish_assets.main(argv) == 0

    path = cli_batch(tmp_path, reads, (ACCESSION, "good"), (OTHER_ACCESSION, "good"))
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    assert "GALAXY_URL and GALAXY_API_KEY" in capsys.readouterr().err


def test_cli_batch_refuses_when_the_catalog_cant_load(
    cli_galaxy, reads, bundles_dir, tmp_path, monkeypatch, capsys
):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("CATALOG_PATH", str(empty))
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"))
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir)]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    assert "error: no assemblies in " in capsys.readouterr().err
    assert cli_galaxy.requests == []


def test_cli_batch_refuses_when_the_registry_cant_load(
    cli_galaxy, reads, bundles_dir, tmp_path, monkeypatch, capsys
):
    def broken():
        raise RegistryError("producers/read-coverage/v1.yml: bad")

    monkeypatch.setattr(publish_assets.ProducerRegistry, "load", broken)
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"))
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir)]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    assert capsys.readouterr().err == "error: producers/read-coverage/v1.yml: bad\n"
    assert cli_galaxy.requests == []


@pytest.mark.parametrize(
    "url", ["ftp://galaxy.test", "https://user:s3cret@galaxy.test"]
)
def test_cli_batch_refuses_a_bad_galaxy_url(
    cli_galaxy, reads, bundles_dir, tmp_path, monkeypatch, capsys, url
):
    monkeypatch.setenv("GALAXY_URL", url)
    path = cli_batch(tmp_path, reads, (ACCESSION, "good"))
    argv = ["batch", str(path), "--bundles-dir", str(bundles_dir)]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    err = capsys.readouterr().err
    assert err.startswith("error: GALAXY_URL must")
    assert "s3cret" not in err
    assert cli_galaxy.requests == []
    assert not bundles_dir.exists()
