"""Batches: one producer version run on a list of subjects, for curated
runs.

A batch file names the producer and version and lists the items, each an
assembly, the one it's compared with for a producer that compares two, and
any inputs the operator gives (label -> local file or URL; a relative path
is taken from the batch file's directory):

    producer: genome-alignment
    version: 1
    items:
      - assembly: GCA_900093555.2
        compare_to: GCF_000002415.2

Every item is checked as `run` checks it, all before anything runs, and a
file with any bad item is refused whole. An item whose subject already has a
bundle from this producer version in the bundles dir is skipped without
asking Galaxy anything, so a batch can be run again after a failure and
only what's missing runs. The rest are all invoked first, so Galaxy runs
them side by side, then each is waited on and published in turn, and one
item's failure never stops another's.
"""

import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Any, Collection, Dict, List, Mapping, Optional, Tuple

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.models.assets import (
    Accession,
    GeneSubject,
    Label,
    LocusTag,
    Producer,
    Slug,
    Subject,
    Version,
    gene_uid,
)
from app.services.asset_galaxy import PublishError
from app.services.asset_publisher import (
    AlreadyPublished,
    AssetPublisher,
    check_run_request,
    is_url,
)
from app.services.asset_registry import (
    ProducerRegistry,
    RegistryError,
    UnknownProducer,
)
from app.services.asset_store import manifests_for_subject

logger = logging.getLogger(__name__)

PUBLISHED = "published"
SKIPPED = "skipped"
FAILED = "failed"
WOULD_RUN = "would-run"

INTERRUPTED = "interrupted"


class BatchError(ValueError):
    """A batch file that can't run, with every problem found in it."""

    def __init__(self, path: Path, problems: List[str]):
        super().__init__(f"{path}: " + "; ".join(problems))
        self.path = path
        self.problems = problems


class BatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    assembly: Accession
    compare_to: Optional[Accession] = None
    gene: Optional[LocusTag] = None
    inputs: Dict[Label, str] = Field(default_factory=dict)

    @property
    def subject(self) -> Subject:
        gene_subject = (
            GeneSubject(
                locus_tag=self.gene, gene_uid=gene_uid(self.assembly, self.gene)
            )
            if self.gene is not None
            else None
        )
        return Subject(
            assembly=self.assembly, compared_to=self.compare_to, gene=gene_subject
        )

    def describe(self) -> str:
        if self.compare_to is not None:
            return f"{self.assembly} vs {self.compare_to}"
        if self.gene is not None:
            return f"{self.assembly} {self.gene}"
        return self.assembly


class BatchFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    producer: Slug
    version: Version
    items: Annotated[List[BatchItem], Field(min_length=1)]


@dataclass(frozen=True)
class Batch:
    """A checked batch: its producer, and its items with their inputs'
    paths resolved."""

    producer: Producer
    items: List[BatchItem]


def _yaml_problem(exc: yaml.YAMLError) -> str:
    # PyYAML's own message quotes the line it stopped on, and a credential
    # in a URL there would go straight to the terminal.
    def at(text: Optional[str], mark: Optional[yaml.Mark]) -> Optional[str]:
        if not text or mark is None:
            return None
        return f"{text} at line {mark.line + 1}, column {mark.column + 1}"

    problem = at(getattr(exc, "problem", None), getattr(exc, "problem_mark", None))
    if problem is None:
        return "can't be parsed"
    # The context says where it started, e.g. the unclosed quote.
    context = at(getattr(exc, "context", None), getattr(exc, "context_mark", None))
    return f"{problem} ({context})" if context else problem


def _schema_problem(loc: Tuple[Any, ...], message: str) -> str:
    # Items are numbered from 1 here, as in every other problem and in the
    # report; pydantic counts them from 0.
    if len(loc) >= 2 and loc[0] == "items" and isinstance(loc[1], int):
        where = ".".join(str(p) for p in (f"item {loc[1] + 1}", *loc[2:]))
    else:
        where = ".".join(str(p) for p in loc)
    return f"{where}: {message}"


def _resolve(label: str, source: str, base: Path) -> str:
    if is_url(source):
        return source
    try:
        return str((base / Path(source).expanduser()).resolve())
    except RuntimeError as exc:
        # expanduser, for a ~user with no home directory.
        raise ValueError(f"input {label}: {exc}") from exc


def load_batch(
    path: Path,
    registry: ProducerRegistry,
    assemblies: Collection[str],
    gene_models: Optional[Mapping[str, str]] = None,
) -> Batch:
    """Read a batch file and check every item as run would, without Galaxy.

    Raises BatchError listing every problem: one per bad item (the first
    found), and any item with the same subject as an earlier one, since the
    second would be skipped as already done, or would race the first.
    """
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise BatchError(path, [f"can't read it: {exc}"]) from exc
    except yaml.YAMLError as exc:
        raise BatchError(path, [f"isn't YAML: {_yaml_problem(exc)}"]) from exc
    if not isinstance(document, dict):
        raise BatchError(path, ["isn't a batch: expected producer, version, items"])
    try:
        parsed = BatchFile.model_validate(document)
    except ValidationError as exc:
        raise BatchError(
            path,
            [_schema_problem(error["loc"], error["msg"]) for error in exc.errors()],
        ) from exc
    try:
        producer = registry.get(parsed.producer, parsed.version)
    except UnknownProducer as exc:
        raise BatchError(path, [str(exc)]) from exc

    base = path.parent
    items: List[BatchItem] = []
    problems = []
    first: Dict[Tuple[str, Optional[str], Optional[str]], int] = {}
    for number, item in enumerate(parsed.items, 1):
        try:
            item = item.model_copy(
                update={
                    "inputs": {
                        label: _resolve(label, source, base)
                        for label, source in item.inputs.items()
                    }
                }
            )
        except ValueError as exc:
            problems.append(f"item {number} ({item.describe()}): {exc}")
            continue
        items.append(item)
        earlier = first.setdefault((item.assembly, item.compare_to, item.gene), number)
        try:
            check_run_request(
                producer,
                assemblies,
                item.assembly,
                item.inputs,
                item.compare_to,
                gene_models=gene_models,
                gene=item.gene,
            )
        except PublishError as exc:
            problems.append(f"item {number} ({item.describe()}): {exc}")
            continue
        if earlier != number:
            problems.append(
                f"item {number} ({item.describe()}): the same subject as item {earlier}"
            )
    if problems:
        raise BatchError(path, problems)
    return Batch(producer=producer, items=items)


@dataclass(frozen=True)
class ItemOutcome:
    """What happened to one item, or for a plan, what will."""

    number: int
    item: BatchItem
    status: str
    bundle_id: Optional[str] = None
    invocation_id: Optional[str] = None
    error: Optional[str] = None

    def line(self) -> str:
        head = f"item {self.number}  {self.item.describe()}  "
        if self.status == PUBLISHED:
            return head + f"published: {self.bundle_id}"
        if self.status == SKIPPED:
            return head + f"skipped: already published as {self.bundle_id}"
        if self.status == WOULD_RUN:
            return head + "would run"
        line = head + f"failed: {self.error}"
        if self.invocation_id is not None:
            line += (
                f" (invocation {self.invocation_id}; once fixed, finish it with "
                f"publish --invocation {self.invocation_id})"
            )
        return line

    def to_json(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "number": self.number,
            "assembly": self.item.assembly,
            "compare_to": self.item.compare_to,
            "inputs": dict(self.item.inputs),
            "status": self.status,
            "bundle_id": self.bundle_id,
            "invocation_id": self.invocation_id,
            "error": self.error,
        }
        if self.item.gene is not None:
            payload["gene"] = self.item.gene
        return payload


def plan_batch(
    batch: Batch, bundles_dir: Path, rerun: bool = False
) -> List[ItemOutcome]:
    """Which items will run and which are skipped, reading only the bundles
    dir.

    An item is done when its subject already has a bundle from this
    producer version, whatever inputs that bundle was made from: checking
    the full recipe would mean uploading the inputs to Galaxy to hash them,
    which is the work a re-run after a failure should avoid. With rerun,
    every item runs.
    """
    producer = batch.producer
    planned = []
    for number, item in enumerate(batch.items, 1):
        outcome = ItemOutcome(number, item, WOULD_RUN)
        if not rerun:
            try:
                existing = manifests_for_subject(
                    bundles_dir, producer.id, producer.version, item.subject
                )
            except (RegistryError, OSError) as exc:
                outcome = replace(
                    outcome,
                    status=FAILED,
                    error=f"can't tell whether it's published: {exc}",
                )
            else:
                if existing:
                    outcome = replace(
                        outcome, status=SKIPPED, bundle_id=existing[-1].bundle_id
                    )
        planned.append(outcome)
    return planned


def _describe_error(exc: BaseException) -> str:
    if isinstance(exc, PublishError):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


def _invoke_item(
    publisher: AssetPublisher,
    producer: Producer,
    outcome: ItemOutcome,
    force: bool,
    intermediate_object_store_id: Optional[str],
    outputs_object_store_id: Optional[str],
) -> ItemOutcome:
    """Upload an item's inputs and invoke the workflow on them: the outcome,
    still to run but with its invocation id, or what stopped it."""
    item = outcome.item
    logger.info("item %d (%s): running", outcome.number, item.describe())
    try:
        started = publisher.run(
            producer,
            item.assembly,
            item.inputs,
            force=force,
            intermediate_object_store_id=intermediate_object_store_id,
            outputs_object_store_id=outputs_object_store_id,
            compared_to=item.compare_to,
            gene=item.gene,
        )
    except AlreadyPublished as exc:
        # The same recipe was published since the plan was made.
        return replace(outcome, status=SKIPPED, bundle_id=exc.path.stem)
    except Exception as exc:
        return _failed(outcome, exc)
    return replace(outcome, invocation_id=started.invocation_id)


def _publish_item(
    publisher: AssetPublisher,
    producer: Producer,
    outcome: ItemOutcome,
    force: bool,
) -> ItemOutcome:
    """Wait on an invoked item's invocation and publish it."""
    item = outcome.item
    invocation_id = outcome.invocation_id
    # _invoke_item sets it on every item it leaves still to run.
    assert invocation_id is not None
    logger.info(
        "item %d (%s): publishing invocation %s",
        outcome.number,
        item.describe(),
        invocation_id,
    )
    try:
        result = publisher.publish(
            producer,
            item.assembly,
            invocation_id,
            force=force,
            compared_to=item.compare_to,
            gene=item.gene,
        )
    except AlreadyPublished as exc:
        # Published since this run was invoked; the run is kept too.
        return replace(outcome, status=SKIPPED, bundle_id=exc.path.stem)
    except Exception as exc:
        return _failed(outcome, exc)
    logger.info(
        "item %d (%s): published %s",
        outcome.number,
        item.describe(),
        result.manifest.bundle_id,
    )
    return replace(outcome, status=PUBLISHED, bundle_id=result.manifest.bundle_id)


def _failed(outcome: ItemOutcome, exc: Exception) -> ItemOutcome:
    if not isinstance(exc, PublishError):
        logger.exception(
            "item %d (%s) failed unexpectedly", outcome.number, outcome.item.describe()
        )
    return replace(outcome, status=FAILED, error=_describe_error(exc))


def run_batch(
    publisher: AssetPublisher,
    batch: Batch,
    planned: List[ItemOutcome],
    force: bool = False,
    intermediate_object_store_id: Optional[str] = None,
    outputs_object_store_id: Optional[str] = None,
) -> List[ItemOutcome]:
    """Run the planned items; every item's outcome, in order.

    Every item is invoked before any is waited on, so Galaxy runs them side
    by side, then each is waited on and published in turn. Interrupted
    (Ctrl-C), even while finding the workflow, it stops there and still
    returns every outcome: an item not yet published has failed, with its
    invocation if Galaxy's answer to the invoke had come back.

    force is passed to the publisher, so an item whose recipe is already
    published still publishes a new bundle beside it (what --rerun wants).
    Without it, such an item is skipped once its inputs are hashed.
    """
    if not any(o.status == WOULD_RUN for o in planned):
        return planned
    outcomes = list(planned)
    try:
        try:
            # Found or imported once up front, so a workflow Galaxy can't
            # take fails every item before any item's inputs are uploaded.
            publisher.workflow(batch.producer)
        except Exception as exc:
            error = f"couldn't get the workflow: {_describe_error(exc)}"
            return [
                replace(o, status=FAILED, error=error) if o.status == WOULD_RUN else o
                for o in outcomes
            ]
        for number, outcome in enumerate(outcomes):
            if outcome.status == WOULD_RUN:
                outcomes[number] = _invoke_item(
                    publisher,
                    batch.producer,
                    outcome,
                    force,
                    intermediate_object_store_id,
                    outputs_object_store_id,
                )
        # An item still to run now has its invocation id.
        for number, outcome in enumerate(outcomes):
            if outcome.status == WOULD_RUN:
                outcomes[number] = _publish_item(
                    publisher, batch.producer, outcome, force
                )
    except KeyboardInterrupt:
        # Nothing more is invoked or waited on, but every item invoked still
        # reports its invocation, to finish it from.
        return [
            replace(o, status=FAILED, error=INTERRUPTED) if o.status == WOULD_RUN else o
            for o in outcomes
        ]
    return outcomes


def summary_line(outcomes: List[ItemOutcome]) -> str:
    counts = {
        status: sum(o.status == status for o in outcomes)
        for status in (PUBLISHED, SKIPPED, FAILED, WOULD_RUN)
    }
    noun = "item" if len(outcomes) == 1 else "items"
    if counts[WOULD_RUN]:
        return (
            f"{len(outcomes)} {noun}: {counts[WOULD_RUN]} would run, "
            f"{counts[SKIPPED]} skipped, {counts[FAILED]} failed"
        )
    return (
        f"{len(outcomes)} {noun}: {counts[PUBLISHED]} published, "
        f"{counts[SKIPPED]} skipped, {counts[FAILED]} failed"
    )


def summary_report(
    batch: Batch, outcomes: List[ItemOutcome], dry_run: bool = False
) -> Dict[str, Any]:
    """The summary as JSON: the producer, and each item's outcome."""
    return {
        "producer": {"id": batch.producer.id, "version": batch.producer.version},
        "dry_run": dry_run,
        "items": [o.to_json() for o in outcomes],
    }
