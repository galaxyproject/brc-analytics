"""Publishing bundles: running a producer's workflow in Galaxy, checking what
it made, and writing the bundle's manifest.

Three steps, each usable on its own:

- `run` uploads the inputs to a new history, works out the recipe hash from
  Galaxy's sha256 of each, and invokes the producer's workflow.
- `wait` polls the invocation until every job has finished, those of its
  subworkflows' invocations included, and fails unless every job and
  output is ok. Galaxy reports an invocation `completed` even when one of
  its jobs errored, so the jobs are checked one by one.
- `publish` checks each declared output, hashes it, exports the
  invocation's RO-Crate, strips its jobs' command lines, output streams
  and tracebacks (and the job output in its datasets' info), uploads it
  back into the history, and only then makes them all public and confirms
  that anyone can fetch them (HEAD and a ranged GET, with no key) before
  writing the manifest. A failure at any point leaves no manifest behind.
"""

import hashlib
import json
import logging
import os
import socket
import tempfile
import time
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    TypeVar,
)
from urllib.parse import urlparse

import yaml
from pydantic import TypeAdapter, ValidationError

from app.models.assets import (
    COMPARED_GENE_MODEL_GTF_SOURCE,
    RO_CRATE_DATATYPE,
    RO_CRATE_FILENAME,
    RO_CRATE_ROLE,
    BundleFile,
    BundleIndexFile,
    BundleManifest,
    GalaxyRun,
    InputDigest,
    InputSource,
    ManifestProducer,
    Producer,
    ProducerProperty,
    PropertyValue,
    Recipe,
    RecipeInput,
    Subject,
    bundle_id,
    recipe_hash,
    run_hash,
    validate_property_value,
)
from app.models.galaxy import TERMINAL_JOB_STATES
from app.services.asset_galaxy import AnonymousAccessError, GalaxyClient, PublishError
from app.services.asset_properties import EXTRACTORS, PropertyExtractionError
from app.services.asset_registry import (
    ASSETS_DIR,
    RegistryError,
    bound_inputs,
    check_bundle,
    genome_inputs,
)
from app.services.asset_store import (
    BUNDLES_DIR,
    bundle_path,
    load_manifest,
    manifests_for_recipe,
    recipe_lock_path,
    write_manifest,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Dataset states that will never become ok.
FAILED_DATASET_STATES = {"error", "failed_metadata", "discarded", "deleted", "paused"}
JOBS_PAGE = 500
# What every BAI index and BGZF/TBI index start with.
BAI_MAGIC = b"BAI\x01"
TBI_MAGIC = b"\x1f\x8b"
FAILED_INVOCATION_STATES = {"failed", "cancelled", "cancelling"}
SCHEDULED_INVOCATION_STATES = {"scheduled", "completed"}
# Where Galaxy's model-store export keeps its job, dataset and RO-Crate records.
JOBS_ATTRS = "jobs_attrs.txt"
DATASETS_ATTRS = ("datasets_attrs.txt", "datasets_attrs.txt.provenance")
RO_CRATE_METADATA = "ro-crate-metadata.json"
# A job record's command line, output streams (job_messages quote them),
# traceback and object stores. The crate is public, and by default Galaxy
# shows command lines and tracebacks only to admins. Galaxy's import reads
# each with .get, so a crate without them still imports.
JOB_INTERNALS = frozenset(
    {
        "command_line",
        "job_messages",
        "job_stderr",
        "job_stdout",
        "object_store_id",
        "object_store_id_overrides",
        "tool_stderr",
        "tool_stdout",
        "traceback",
    }
)


class GalaxyTimeout(PublishError):
    """Galaxy didn't reach the expected state in time."""


class InputError(PublishError):
    """The inputs given don't match the producer's."""


class UnknownAssembly(PublishError):
    """The accession isn't an assembly in the BRC catalog."""


class DatasetError(PublishError):
    """A dataset failed, or never became ok."""


class InvocationFailed(PublishError):
    """The invocation failed, or one of its jobs or outputs isn't ok."""

    def __init__(self, message: str, job_ids: Optional[List[str]] = None):
        super().__init__(message)
        self.job_ids = job_ids or []


class OutputMismatch(PublishError):
    """The invocation's outputs aren't what the producer declares."""


class AlreadyPublished(PublishError):
    """This run, or this recipe, is already published.

    A bundle id is never published twice, so for this run (same Galaxy,
    same invocation) nothing gets past it. For the same recipe from another
    run, force publishes a new bundle beside the existing one.
    """

    def __init__(self, path: Path, same_run: bool):
        if same_run:
            message = (
                f"{path.stem} is already published at {path}; "
                "a bundle id is never published twice"
            )
        else:
            message = (
                f"this recipe is already published as {path.stem} at {path}; "
                "pass --force to publish another bundle beside it"
            )
        super().__init__(message)
        self.path = path
        self.same_run = same_run


# A recipe lock older than this is reported as most likely left by a
# publisher that died, rather than as a publish in progress. Generous,
# since one publish can hold it for hours: hashing, the crate's export and
# its upload each have long timeouts of their own.
STALE_LOCK_AGE = 24 * 3600.0


class PublishInProgress(PublishError):
    """Another publish of this recipe holds its lock."""

    def __init__(self, path: Path, age: Optional[float]):
        if age is None:
            message = (
                f"another publish of this recipe held {path} a moment ago; try again"
            )
        elif age < STALE_LOCK_AGE:
            message = (
                f"another publish of this recipe is running: it took {path} "
                f"{age / 60:.0f} minutes ago; try again once it's done"
            )
        else:
            message = (
                f"{path} was taken {age / 3600:.0f} hours ago, so the publish "
                "that took it most likely died; if no publish of this recipe "
                "is running, remove it and try again"
            )
        super().__init__(message)
        self.path = path
        self.age = age


@dataclass(frozen=True)
class RunResult:
    """A started run of a producer: where it runs, and the bundle it makes."""

    bundle_id: str
    history_id: str
    invocation_id: str
    inputs: Dict[str, RecipeInput]


@dataclass(frozen=True)
class PublishResult:
    manifest: BundleManifest
    path: Path


def _workflow_bytes(producer: Producer, assets_dir: Path) -> bytes:
    return (assets_dir / producer.workflow.file).read_bytes()


def workflow_tag(producer: Producer, assets_dir: Path = ASSETS_DIR) -> str:
    """The tag marking a Galaxy workflow imported for a producer version:
    `brc-asset-<id>-v<version>-<sha256 of the workflow file[:12]>`.

    The file's hash is in the tag so that editing the file without bumping
    the version can't reuse a workflow imported from the old file.
    """
    return _tag_for(producer, _workflow_bytes(producer, assets_dir))


def _tag_for(producer: Producer, workflow: bytes) -> str:
    digest = hashlib.sha256(workflow).hexdigest()
    return f"brc-asset-{producer.id}-v{producer.version}-{digest[:12]}"


def is_url(source: str) -> bool:
    return urlparse(source).scheme in {"http", "https", "ftp"}


def _source_name(source: str) -> str:
    if is_url(source):
        return PurePosixPath(urlparse(source).path).name or "input"
    return Path(source).name


def _sha256_of(dataset: Mapping[str, Any]) -> Optional[str]:
    for entry in dataset.get("hashes") or []:
        # An entry with extra_files_path hashes one of the dataset's extra
        # files, not the dataset.
        if entry.get("hash_function") == "SHA-256" and not entry.get(
            "extra_files_path"
        ):
            return str(entry["hash_value"]).lower()
    return None


def _records(content: bytes, name: str) -> List[Dict[str, Any]]:
    try:
        records = json.loads(content)
    except ValueError:
        records = None
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise DatasetError(f"the RO-Crate's {name} isn't a JSON list of objects")
    return records


def _strip_jobs(content: bytes) -> bytes:
    """A crate's job records without JOB_INTERNALS; the bytes as they were
    if no record has any."""
    jobs = _records(content, JOBS_ATTRS)
    if not any(JOB_INTERNALS & job.keys() for job in jobs):
        return content
    stripped = [
        {key: value for key, value in job.items() if key not in JOB_INTERNALS}
        for job in jobs
    ]
    return json.dumps(stripped).encode()


def _blank_dataset_info(content: bytes, name: str) -> bytes:
    """A crate's dataset records with each info blanked: Galaxy appends a
    job's stdout and stderr to its outputs' info. Blanked rather than
    dropped, since Galaxy's import reads it as dataset_attrs["info"]. The
    bytes as they were if no info has anything in it."""
    datasets = _records(content, name)
    if not any(dataset.get("info") for dataset in datasets):
        return content
    blanked = [
        {**dataset, "info": ""} if dataset.get("info") else dataset
        for dataset in datasets
    ]
    return json.dumps(blanked).encode()


def _is_create_action(entity: Mapping[str, Any]) -> bool:
    entity_type = entity.get("@type")
    if isinstance(entity_type, str):
        return entity_type == "CreateAction"
    if isinstance(entity_type, list):
        return "CreateAction" in entity_type
    return False


def _ref_id(value: Any) -> Optional[str]:
    if isinstance(value, dict) and isinstance(value.get("@id"), str):
        return value["@id"]
    return None


def _inject_crate_properties(
    content: bytes,
    properties: Mapping[str, PropertyValue],
    specs: Sequence[ProducerProperty],
) -> bytes:
    """Attach the bundle's scalar properties to the RO-Crate's workflow
    CreateAction as Schema.org PropertyValue entities."""
    try:
        document = json.loads(content)
    except ValueError as exc:
        raise DatasetError(
            f"the RO-Crate's {RO_CRATE_METADATA} isn't valid JSON: {exc}"
        ) from exc
    if not isinstance(document, dict) or not isinstance(document.get("@graph"), list):
        raise DatasetError(f"the RO-Crate's {RO_CRATE_METADATA} has no @graph list")
    graph = document["@graph"]
    if not all(isinstance(node, dict) for node in graph):
        raise DatasetError(
            f"the RO-Crate's {RO_CRATE_METADATA} @graph entries must be objects"
        )

    main_entity_id: Optional[str] = None
    existing_ids = set()
    actions: List[Dict[str, Any]] = []
    for node in graph:
        node_id = node.get("@id")
        if isinstance(node_id, str):
            existing_ids.add(node_id)
            if node_id == "./":
                main_entity_id = _ref_id(node.get("mainEntity"))
        if _is_create_action(node):
            actions.append(node)

    if not actions:
        raise DatasetError(
            f"the RO-Crate's {RO_CRATE_METADATA} has no CreateAction to attach "
            "properties to"
        )
    target_action = next(
        (
            action
            for action in actions
            if main_entity_id is not None
            and _ref_id(action.get("instrument")) == main_entity_id
        ),
        actions[0],
    )

    existing_props = target_action.get("additionalProperty")
    if existing_props is None:
        prop_refs: List[Any] = []
    elif isinstance(existing_props, list):
        prop_refs = list(existing_props)
    else:
        prop_refs = [existing_props]

    for spec in specs:
        node_id = f"#brc-property-{spec.name}"
        if node_id in existing_ids:
            raise DatasetError(
                f"the RO-Crate's {RO_CRATE_METADATA} already has {node_id}"
            )
        entity: Dict[str, Any] = {
            "@id": node_id,
            "@type": "PropertyValue",
            "name": spec.name,
            "value": properties[spec.name],
            "description": spec.description,
        }
        if spec.unit is not None:
            entity["unitText"] = spec.unit
        if spec.property_id is not None:
            entity["propertyID"] = spec.property_id
        graph.append(entity)
        existing_ids.add(node_id)
        prop_refs.append({"@id": node_id})

    target_action["additionalProperty"] = prop_refs
    return json.dumps(document, indent=2, allow_nan=False).encode("utf-8")


def _strip_crate(
    exported: Path,
    stripped: Path,
    properties: Optional[Mapping[str, PropertyValue]] = None,
    property_specs: Sequence[ProducerProperty] = (),
) -> None:
    """Write Galaxy's RO-Crate export without its jobs' internals or the
    job output in its datasets' info, and with any bundle properties added to
    ro-crate-metadata.json as Schema.org PropertyValue entities. Every entry
    keeps its place, name, timestamp, attributes and compression."""
    saw_metadata = False
    try:
        with (
            zipfile.ZipFile(exported) as source,
            zipfile.ZipFile(stripped, "w") as target,
        ):
            for entry in source.infolist():
                content = source.read(entry)
                name = PurePosixPath(entry.filename).name
                if name == JOBS_ATTRS:
                    content = _strip_jobs(content)
                elif name in DATASETS_ATTRS:
                    content = _blank_dataset_info(content, name)
                elif name == RO_CRATE_METADATA and properties is not None:
                    saw_metadata = True
                    content = _inject_crate_properties(
                        content, properties, property_specs
                    )
                info = zipfile.ZipInfo(entry.filename, date_time=entry.date_time)
                info.compress_type = entry.compress_type
                info.external_attr = entry.external_attr
                info.create_system = entry.create_system
                info.comment = entry.comment
                target.writestr(info, content)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError) as exc:
        raise DatasetError(
            f"the RO-Crate Galaxy exported isn't a zip that opens: {exc}"
        ) from exc
    if properties is not None and not saw_metadata:
        raise DatasetError(
            f"the RO-Crate Galaxy exported has no {RO_CRATE_METADATA} to "
            "record bundle properties in"
        )


def _file_digest(path: Path) -> Tuple[str, int]:
    with path.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256")
    return digest.hexdigest(), path.stat().st_size


def _primary_sources(dataset: Mapping[str, Any]) -> List[str]:
    """The URIs Galaxy fetched a dataset from, leaving out any of its extra
    files'. Empty for a dataset uploaded as a file."""
    return [
        str(entry.get("source_uri"))
        for entry in dataset.get("sources") or []
        if not entry.get("extra_files_path")
    ]


_SOURCE = TypeAdapter(InputSource)


def _recordable(source: str) -> bool:
    """Whether a manifest can record source: a URI with no user name,
    password, query or fragment, or a bare file name. The run's RO-Crate,
    published with the bundle, records the same URI, so a source that can't
    be recorded can't be published at all."""
    try:
        _SOURCE.validate_python(source)
    except ValidationError:
        return False
    return True


def _shown(source: str) -> str:
    """A source as a message may show it: in full unless it carries a user
    name, password, query or fragment."""
    if _recordable(source):
        return source
    return "a URL that carries a user name, password, query or fragment"


def _input_source(label: str, dataset: Mapping[str, Any]) -> str:
    """Where an input dataset came from, as its manifest records it: the
    URI Galaxy fetched it from, or for an uploaded file, the dataset's name,
    which run sets to the file's name. Never a local path."""
    sources = _primary_sources(dataset)
    if len(sources) > 1:
        raise InputError(
            f"input {label} ({dataset.get('id')}) was fetched from "
            f"{len(sources)} places; a manifest records one"
        )
    source = sources[0] if sources else str(dataset.get("name") or "")
    # Not echoed: a URI that fails may carry a password.
    if not _recordable(source):
        raise InputError(
            f"input {label} ({dataset.get('id')}): its source can't be "
            "recorded; it must be a URI with no user name, password, query "
            "or fragment, or a bare file name"
        )
    return source


def _bound_of(subject: Subject, accession: str, source: str) -> str:
    """What a catalog-bound input is, for messages."""
    if source == COMPARED_GENE_MODEL_GTF_SOURCE:
        return f"{accession}'s donor gene model"
    if accession == subject.compared_to:
        return f"{accession}'s genome, the assembly compared with"
    return f"{accession}'s genome"


def check_subject(
    producer: Producer,
    assemblies: Collection[str],
    accession: str,
    compared_to: Optional[str],
) -> Subject:
    """The bundle's subject, refused unless the producer can have it: both
    accessions in the BRC catalog, never the same one twice, and a compared
    assembly exactly when the producer compares two."""
    if accession not in assemblies:
        raise UnknownAssembly(
            f"{accession} isn't an assembly in the BRC catalog; "
            "a bundle is only published for one that is"
        )
    if compared_to == accession:
        raise InputError(
            f"{producer.id} v{producer.version} can't compare {accession} with itself"
        )
    # A compared_to that isn't an accession fails validation here; the
    # CLI types --compare-to as one.
    subject = Subject(assembly=accession, compared_to=compared_to)
    try:
        genome_inputs(producer, subject)
    except RegistryError as exc:
        raise InputError(str(exc)) from None
    if compared_to is not None and compared_to not in assemblies:
        raise UnknownAssembly(
            f"{compared_to} isn't an assembly in the BRC catalog; "
            "an assembly is only compared with one that is"
        )
    return subject


def check_run_request(
    producer: Producer,
    assemblies: Collection[str],
    accession: str,
    inputs: Mapping[str, str],
    compared_to: Optional[str] = None,
    gene_models: Optional[Mapping[str, str]] = None,
) -> Subject:
    """Everything run checks before asking anything of Galaxy: the subject,
    that exactly the producer's unbound inputs are given, and that each is
    a file or a URL a manifest can record. Needs no Galaxy, so a batch can
    check all its items before running any."""
    subject = check_subject(producer, assemblies, accession, compared_to)
    try:
        bound = bound_inputs(producer, subject, gene_models=gene_models)
    except RegistryError as exc:
        raise InputError(str(exc)) from None
    source_by_label = {spec.label: spec.source for spec in producer.inputs}
    given_bound = sorted(set(inputs) & set(bound))
    if given_bound:
        label = given_bound[0]
        raise InputError(
            f"input {label} of {producer.id} v{producer.version} is "
            f"{_bound_of(subject, bound[label][0], source_by_label[label])}, "
            "fetched from the assembly; don't pass it"
        )
    expected = {i.label for i in producer.inputs} - set(bound)
    if set(inputs) != expected:
        missing = sorted(expected - set(inputs))
        extra = sorted(set(inputs) - expected)
        raise InputError(
            f"{producer.id} v{producer.version} takes inputs "
            f"{', '.join(sorted(expected))}"
            + (f"; missing {', '.join(missing)}" if missing else "")
            + (f"; unknown {', '.join(extra)}" if extra else "")
        )
    for label, source in inputs.items():
        if is_url(source):
            # Caught here rather than once the run is done, when the
            # manifest records it.
            if not _recordable(source):
                raise InputError(
                    f"input {label}: a URL can't carry a user name or "
                    "password, a query or a fragment, since the run's "
                    "RO-Crate would publish it"
                )
        elif not Path(source).is_file():
            raise InputError(f"input {label}: {source} is neither a file nor a URL")
    return subject


class AssetPublisher:
    """Runs producers in one Galaxy and publishes their bundles."""

    def __init__(
        self,
        client: GalaxyClient,
        assemblies: Collection[str],
        bundles_dir: Path = BUNDLES_DIR,
        assets_dir: Path = ASSETS_DIR,
        poll_interval: float = 5.0,
        upload_timeout: float = 3600.0,
        invocation_timeout: float = 24 * 3600.0,
        hash_timeout: float = 600.0,
        export_timeout: float = 1800.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        gene_models: Optional[Mapping[str, str]] = None,
    ):
        self.client = client
        # The BRC catalog's accessions: a bundle is only ever published for
        # one of them, so a mistyped accession can't land on another page.
        self.assemblies = assemblies
        self.gene_models = gene_models
        self.bundles_dir = bundles_dir
        self.assets_dir = assets_dir
        self.poll_interval = poll_interval
        self.upload_timeout = upload_timeout
        self.invocation_timeout = invocation_timeout
        self.hash_timeout = hash_timeout
        self.export_timeout = export_timeout
        self._sleep = sleep
        self._clock = clock
        self._username: Optional[str] = None

    # Polling and datasets

    def _poll(self, check: Callable[[], Optional[T]], timeout: float, what: str) -> T:
        """Call check until it returns something other than None."""
        deadline = self._clock() + timeout
        while True:
            result = check()
            if result is not None:
                return result
            if self._clock() >= deadline:
                raise GalaxyTimeout(f"gave up after {timeout:.0f}s waiting for {what}")
            self._sleep(self.poll_interval)

    def _dataset(self, dataset_id: str) -> Dict[str, Any]:
        return self.client.get(f"/api/datasets/{dataset_id}")

    def _wait_dataset(self, dataset_id: str, what: str) -> Dict[str, Any]:
        def check() -> Optional[Dict[str, Any]]:
            dataset = self._dataset(dataset_id)
            state = dataset.get("state")
            if state == "ok":
                return dataset
            if state in FAILED_DATASET_STATES:
                info = dataset.get("misc_info") or ""
                raise DatasetError(f"{what} ({dataset_id}) is {state}: {info}".strip())
            return None

        return self._poll(check, self.upload_timeout, f"{what} ({dataset_id})")

    def _sha256(self, dataset_id: str) -> str:
        """Galaxy's sha256 of a dataset, asking Galaxy to compute it if it
        hasn't."""
        existing = _sha256_of(self._dataset(dataset_id))
        if existing:
            return existing
        self.client.put(
            f"/api/datasets/{dataset_id}/hash", json={"hash_function": "SHA-256"}
        )
        return self._poll(
            lambda: _sha256_of(self._dataset(dataset_id)),
            self.hash_timeout,
            f"the sha256 of dataset {dataset_id}",
        )

    def _recipe_input(self, label: str, dataset: Mapping[str, Any]) -> RecipeInput:
        """An input dataset's digest and source, as its manifest records it."""
        source = _input_source(label, dataset)
        digest = self._digest(dataset["id"])
        return RecipeInput(sha256=digest.sha256, size=digest.size, source=source)

    def _digest(self, dataset_id: str) -> InputDigest:
        sha256 = self._sha256(dataset_id)
        size = self._dataset(dataset_id).get("file_size")
        if not isinstance(size, int):
            raise DatasetError(f"dataset {dataset_id} has no file size")
        return InputDigest(sha256=sha256, size=size)

    def _make_public(self, dataset_id: str) -> None:
        self.client.put(
            f"/api/datasets/{dataset_id}/permissions",
            json={"action": "remove_restrictions"},
        )

    def _upload(
        self,
        history_id: str,
        source: str,
        datatype: str,
        binary: bool = False,
        object_store_id: Optional[str] = None,
        decompress: bool = False,
    ) -> Dict[str, Any]:
        """Upload a local file or URL as one dataset and wait until it's ok.

        The declared datatype is authoritative: no sniffing, and no
        unpacking unless decompress, for an assembly's gzipped genome."""
        name = _source_name(source)
        element: Dict[str, Any] = {
            "auto_decompress": decompress,
            "dbkey": "?",
            "ext": datatype,
            "name": name,
        }
        if binary:
            element["to_posix_lines"] = False
        if is_url(source):
            element.update(src="url", url=source)
            response = self.client.fetch(
                history_id, element, object_store_id=object_store_id
            )
        else:
            element["src"] = "files"
            response = self.client.fetch(
                history_id, element, Path(source), object_store_id=object_store_id
            )
        outputs = (response or {}).get("outputs") or []
        if len(outputs) != 1:
            raise DatasetError(f"uploading {name} made {len(outputs)} datasets, not 1")
        dataset = self._wait_dataset(outputs[0]["id"], f"upload of {name}")
        if dataset.get("extension") != datatype:
            raise DatasetError(
                f"{name} uploaded as {dataset.get('extension')}, not {datatype}"
            )
        return dataset

    def _published_for_recipe(
        self, producer: Producer, accession: str, recipe: str
    ) -> List[Path]:
        try:
            return manifests_for_recipe(
                self.bundles_dir, producer.id, producer.version, accession, recipe
            )
        except OSError as exc:
            raise PublishError(
                f"can't tell whether {accession}'s recipe is already published: {exc}"
            ) from exc

    def _refuse_published_recipe(
        self, producer: Producer, accession: str, recipe: str
    ) -> None:
        existing = self._published_for_recipe(producer, accession, recipe)
        if existing:
            raise AlreadyPublished(existing[-1], same_run=False)

    def _refuse_published_invocation(
        self, producer: Producer, accession: str, recipe: str, invocation_id: str
    ) -> None:
        """Refuse a run already published under another bundle id. The run
        hash covers the base URL as given, so the same Galaxy spelled
        another way (case, a default port) names the same invocation
        differently; invocation ids don't collide in practice. A manifest
        that won't load might be this run, so it refuses too."""
        for path in self._published_for_recipe(producer, accession, recipe):
            try:
                manifest = load_manifest(path)
            except (RegistryError, OSError) as exc:
                raise PublishError(
                    f"{path} doesn't load, so it can't be checked for invocation "
                    f"{invocation_id}; fix it before forcing a publish: {exc}"
                ) from exc
            if manifest.galaxy.invocation_id == invocation_id:
                raise AlreadyPublished(path, same_run=True)

    @contextmanager
    def _recipe_lock(
        self, producer: Producer, accession: str, recipe: str
    ) -> Iterator[Path]:
        """Hold the lock file for publishing this recipe: created, or
        refused if it exists, in one step, and removed once the publish
        succeeds or fails.

        A lock left behind by a publisher that died is never broken here,
        only reported, since breaking a live one is the race the lock is
        there to stop.
        """
        path = recipe_lock_path(
            self.bundles_dir, producer.id, producer.version, accession, recipe
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            try:
                age: Optional[float] = time.time() - path.stat().st_mtime
            except FileNotFoundError:
                age = None
            raise PublishInProgress(path, age) from None
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                taken = datetime.now(timezone.utc).isoformat()
                out.write(f"pid {os.getpid()} on {socket.gethostname()} at {taken}\n")
            yield path
        finally:
            path.unlink(missing_ok=True)

    # Workflows

    def _account(self) -> str:
        """The username of the account the key belongs to, which Galaxy
        gives as a workflow's owner."""
        if self._username is None:
            user = self.client.get("/api/users/current")
            username = user.get("username") if isinstance(user, dict) else None
            if not isinstance(username, str) or not username:
                raise PublishError(
                    "Galaxy didn't say the publishing account's username, "
                    "so whose workflows are whose can't be told"
                )
            self._username = username
        return self._username

    def _unedited(self, stored_workflow_id: str) -> bool:
        """Whether a stored workflow still has only the version it was
        imported as. Editing it in Galaxy adds a version."""
        versions = self.client.get(f"/api/workflows/{stored_workflow_id}/versions")
        return isinstance(versions, list) and len(versions) == 1

    def workflow(self, producer: Producer) -> str:
        """The id of the producer's workflow in Galaxy, imported unless a
        workflow already carries the tag for this producer version and
        workflow file and has never been edited."""
        # Read once: the tag and the import come from the same bytes, even
        # if the file changes while Galaxy is being asked.
        source = _workflow_bytes(producer, self.assets_dir)
        tag = _tag_for(producer, source)
        # search narrows the listing; the exact tag is checked here because
        # Galaxy's tag search matches prefixes. Only the publishing account's
        # own workflows count: anyone can tag a workflow and share it with
        # the account, so the owner is checked as well as asking Galaxy to
        # leave shared and published ones out.
        account = self._account()
        listed = self.client.get(
            "/api/workflows",
            params={
                "search": f"tag:{tag}",
                "show_shared": "false",
                "show_published": "false",
            },
        )
        tagged = [
            w
            for w in listed or []
            if tag in (w.get("tags") or [])
            and not w.get("deleted")
            and w.get("owner") == account
        ]
        unedited = [w for w in tagged if self._unedited(w["id"])]
        if unedited:
            chosen = max(unedited, key=lambda w: w.get("update_time") or "")
            logger.info("Reusing workflow %s (tagged %s)", chosen["id"], tag)
            return chosen["id"]
        if tagged:
            logger.info(
                "Workflow(s) %s tagged %s were edited in Galaxy; importing afresh",
                ", ".join(w["id"] for w in tagged),
                tag,
            )

        document = yaml.safe_load(source)
        document["tags"] = sorted(set(document.get("tags") or []) | {tag})
        created = self.client.post("/api/workflows", json={"workflow": document})
        logger.info("Imported workflow %s (tagged %s)", created["id"], tag)
        return created["id"]

    # run

    def run(
        self,
        producer: Producer,
        accession: str,
        inputs: Mapping[str, str],
        force: bool = False,
        intermediate_object_store_id: Optional[str] = None,
        outputs_object_store_id: Optional[str] = None,
        compared_to: Optional[str] = None,
    ) -> RunResult:
        """Upload the inputs (by label, each a local path or URL) and invoke
        the producer's workflow on them.

        The recipe comes from Galaxy's hashes of the uploaded inputs, so
        nothing is decided until they're in Galaxy. If that recipe is
        already published this stops before invoking anything, unless
        force. The bundle id also names the invocation, so it's only known
        once the workflow is invoked.

        Inputs bound to the assembly (source: assembly_fasta), or to the
        compared assembly (compared_assembly_fasta, for a producer that
        compares two), aren't given: Galaxy fetches each from the URL the
        accession names.
        """
        subject = check_run_request(
            producer,
            self.assemblies,
            accession,
            inputs,
            compared_to,
            gene_models=self.gene_models,
        )
        bound = bound_inputs(producer, subject, gene_models=self.gene_models)

        name = f"BRC assets: {producer.id} v{producer.version} {accession}"
        if subject.compared_to is not None:
            name += f" vs {subject.compared_to}"
        history = self.client.post("/api/histories", json={"name": name})
        history_id = history["id"]
        logger.info("Created history %s", history_id)

        datasets: Dict[str, Dict[str, Any]] = {}
        for spec in producer.inputs:
            if spec.label in bound:
                dataset = self._upload(
                    history_id, bound[spec.label][1], spec.datatype, decompress=True
                )
            else:
                dataset = self._upload(history_id, inputs[spec.label], spec.datatype)
            datasets[spec.label] = dataset
            logger.info("Uploaded %s as dataset %s", spec.label, dataset["id"])
        digests = {
            label: self._recipe_input(label, dataset)
            for label, dataset in datasets.items()
        }
        recipe = recipe_hash(producer.id, producer.version, digests)
        if not force:
            self._refuse_published_recipe(producer, accession, recipe)

        workflow_id = self.workflow(producer)
        payload: Dict[str, Any] = {
            "history_id": history_id,
            "inputs": {
                label: {"id": dataset["id"], "src": "hda"}
                for label, dataset in datasets.items()
            },
            "inputs_by": "name",
            # Galaxy's default for the API, stated so it can't change under
            # us: refuse to invoke unless every pinned tool version is there.
            "require_exact_tool_versions": True,
        }
        if intermediate_object_store_id:
            payload["preferred_intermediate_object_store_id"] = (
                intermediate_object_store_id
            )
        if outputs_object_store_id:
            payload["preferred_outputs_object_store_id"] = outputs_object_store_id
        invoked = self.client.post(
            f"/api/workflows/{workflow_id}/invocations", json=payload
        )
        invocation = invoked[0] if isinstance(invoked, list) else invoked
        bundle = bundle_id(
            producer.id,
            producer.version,
            accession,
            recipe,
            run_hash(self.client.base_url, invocation["id"]),
        )
        logger.info("Invoked %s as invocation %s", bundle, invocation["id"])
        return RunResult(
            bundle_id=bundle,
            history_id=history_id,
            invocation_id=invocation["id"],
            inputs=digests,
        )

    # wait

    def _invocation_jobs(self, invocation_id: str) -> List[Dict[str, Any]]:
        # Galaxy returns at most `limit` jobs per call. Ordered by creation
        # time, which never changes: Galaxy's default, update_time, can move
        # a job updated between two pages onto one already read.
        jobs: List[Dict[str, Any]] = []
        while True:
            page = self.client.get(
                "/api/jobs",
                params={
                    "invocation_id": invocation_id,
                    "order_by": "create_time",
                    "limit": JOBS_PAGE,
                    "offset": len(jobs),
                },
            )
            jobs.extend(page or [])
            if len(page or []) < JOBS_PAGE:
                return jobs

    def _scheduled_jobs(
        self, invocation: Mapping[str, Any], what: str
    ) -> Optional[List[Dict[str, Any]]]:
        """Every job of an invocation and of its subworkflows' invocations,
        or None while any of them is still being scheduled.

        Galaxy runs a subworkflow step as an invocation of its own, and
        lists its jobs under that invocation, not the parent's, so each
        step's subworkflow_invocation_id is followed. Raises
        InvocationFailed if any of them failed or was cancelled.
        """
        state = invocation.get("state")
        if state in FAILED_INVOCATION_STATES:
            messages = "; ".join(
                str(m.get("reason") or m) for m in invocation.get("messages") or []
            )
            raise InvocationFailed(
                f"{what} is {state}" + (f": {messages}" if messages else "")
            )
        if state not in SCHEDULED_INVOCATION_STATES:
            return None
        jobs = self._invocation_jobs(invocation["id"])
        for step in invocation.get("steps") or []:
            child_id = step.get("subworkflow_invocation_id")
            if not child_id:
                continue
            child = self.client.get(f"/api/invocations/{child_id}")
            child_jobs = self._scheduled_jobs(
                child, f"{what}'s subworkflow invocation {child_id}"
            )
            if child_jobs is None:
                return None
            jobs.extend(child_jobs)
        return jobs

    def wait(self, invocation_id: str) -> Dict[str, Any]:
        """Wait for every job of an invocation, its subworkflows' included,
        to finish; the invocation.

        Raises InvocationFailed, naming the jobs, unless every job and every
        output dataset is ok.
        """

        def check() -> Optional[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
            invocation = self.client.get(f"/api/invocations/{invocation_id}")
            jobs = self._scheduled_jobs(invocation, f"invocation {invocation_id}")
            if not jobs or any(j.get("state") not in TERMINAL_JOB_STATES for j in jobs):
                return None
            return invocation, jobs

        invocation, jobs = self._poll(
            check, self.invocation_timeout, f"invocation {invocation_id}"
        )
        failed = [j for j in jobs if j.get("state") != "ok"]
        if failed:
            raise InvocationFailed(
                f"invocation {invocation_id} is {invocation.get('state')}, but "
                + ", ".join(f"job {j['id']} is {j.get('state')}" for j in failed),
                job_ids=[j["id"] for j in failed],
            )
        for label, ref in sorted((invocation.get("outputs") or {}).items()):
            dataset = self._dataset(ref["id"])
            if dataset.get("state") != "ok":
                raise InvocationFailed(
                    f"invocation {invocation_id}: output {label} ({ref['id']}) "
                    f"is {dataset.get('state')}"
                )
        logger.info("Invocation %s finished: %d jobs ok", invocation_id, len(jobs))
        return invocation

    # publish

    def _invocation_digests(
        self,
        producer: Producer,
        subject: Subject,
        invocation: Mapping[str, Any],
    ) -> Dict[str, RecipeInput]:
        """The invocation's input digests, by the producer's input labels.

        The invocation must have been given exactly the producer's inputs
        and nothing else: an extra (optional) input, an input parameter or
        a tool parameter set at invocation would change the outputs without
        changing the recipe. An input bound to the assembly, or to the
        compared assembly, must have been fetched from exactly the URL that
        accession names.
        """
        entries = list((invocation.get("inputs") or {}).values())
        refs = {entry.get("label"): entry for entry in entries}
        expected = {i.label for i in producer.inputs}
        if len(entries) != len(refs) or set(refs) != expected:
            raise InputError(
                f"invocation {invocation['id']} has inputs "
                f"{', '.join(sorted(str(k) for k in refs))}, but "
                f"{producer.id} v{producer.version} takes exactly "
                f"{', '.join(sorted(expected))}"
            )
        parameters = invocation.get("input_step_parameters") or {}
        if parameters:
            labels = sorted(
                str(p.get("label") if isinstance(p, dict) else key)
                for key, p in parameters.items()
            )
            raise InputError(
                f"invocation {invocation['id']} was given input parameters "
                f"{', '.join(labels)}; {producer.id} v{producer.version} takes none"
            )
        # Tool parameters set at invocation time (Galaxy's step
        # `parameters`) aren't on the invocation, only on its saved request.
        request = self.client.get(f"/api/invocations/{invocation['id']}/request")
        overridden = (request or {}).get("parameters") or {}
        if overridden:
            raise InputError(
                f"invocation {invocation['id']} was given tool parameters for "
                f"steps {', '.join(sorted(map(str, overridden)))}; "
                f"{producer.id} v{producer.version} runs its workflow as pinned"
            )
        try:
            bound = bound_inputs(producer, subject, gene_models=self.gene_models)
        except RegistryError as exc:
            raise InputError(str(exc)) from None
        digests = {}
        for spec in producer.inputs:
            ref = refs[spec.label]
            if ref.get("src") != "hda":
                raise InputError(
                    f"input {spec.label} is a {ref.get('src')}, not a dataset"
                )
            dataset = self._dataset(ref["id"])
            if spec.label in bound:
                bound_acc, url = bound[spec.label]
                sources = _primary_sources(dataset)
                if sources != [url]:
                    raise InputError(
                        f"input {spec.label} ({ref['id']}) of invocation "
                        f"{invocation['id']} should have been fetched from "
                        f"{url}, {_bound_of(subject, bound_acc, spec.source)}, "
                        "but Galaxy has it from "
                        f"{', '.join(map(_shown, sources)) or 'an uploaded file'}"
                    )
            digests[spec.label] = self._recipe_input(spec.label, dataset)
        return digests

    def _check_workflow(
        self, producer: Producer, invocation: Mapping[str, Any]
    ) -> None:
        """Refuse an invocation of anything but the producer's workflow: a
        stored workflow the publishing account owns, tagged for this
        producer version and workflow file, never edited since it was
        imported, so the version invoked is the one imported from the
        file."""
        # instance=true looks the stored workflow up by the version invoked.
        workflow = self.client.get(
            f"/api/workflows/{invocation['workflow_id']}", params={"instance": "true"}
        )
        account = self._account()
        if workflow.get("owner") != account:
            raise OutputMismatch(
                f"invocation {invocation['id']} ran workflow {workflow.get('id')}, "
                f"which isn't owned by {account}, the publishing account"
            )
        tag = workflow_tag(producer, self.assets_dir)
        if tag not in (workflow.get("tags") or []):
            raise OutputMismatch(
                f"invocation {invocation['id']} ran workflow {workflow.get('id')}, "
                f"which isn't tagged {tag}"
            )
        # Not the show's `version`: with instance=true Galaxy counts it from
        # the newest version, so an edited workflow's newest reads as 0.
        if not self._unedited(workflow["id"]):
            raise OutputMismatch(
                f"invocation {invocation['id']} ran workflow {workflow['id']}, "
                "which has been edited in Galaxy since it was imported"
            )

    def _check_anonymous(self, url: str, size: int) -> None:
        """Anyone can HEAD the file, at its size, and fetch a byte range."""
        problem = self.client.anonymous.size_problem(url, size)
        if problem is not None:
            raise AnonymousAccessError(problem)
        if size == 0:
            return
        ranged = self.client.anonymous.first_byte(url)
        if ranged.status_code != 206:
            raise AnonymousAccessError(
                f"anonymous GET {url} with Range: bytes=0-0 -> {ranged.status_code}, "
                "not 206"
            )
        expected_range = f"bytes 0-0/{size}"
        if ranged.content_range != expected_range or len(ranged.content) != 1:
            raise AnonymousAccessError(
                f"anonymous GET {url} with Range: bytes=0-0 gives Content-Range "
                f"{ranged.content_range} and {len(ranged.content)} bytes, "
                f"not {expected_range} and 1 byte"
            )

    def _display_url(self, dataset_id: str, datatype: str) -> str:
        base = self.client.base_url
        return f"{base}/api/datasets/{dataset_id}/display?to_ext={datatype}"

    def _bundle_file(
        self,
        dataset_id: str,
        role: str,
        filename: str,
        datatype: str,
        index: Optional[BundleIndexFile] = None,
    ) -> BundleFile:
        """Record a dataset by its sha256 and size, as Galaxy has them. It
        needn't be public yet; that's checked once everything is."""
        digest = self._digest(dataset_id)
        return BundleFile(
            role=role,
            filename=filename,
            datatype=datatype,
            dataset_id=dataset_id,
            url=self._display_url(dataset_id, datatype),
            size=digest.size,
            sha256=digest.sha256,
            index=index,
        )

    def _index_file(
        self, dataset_id: str, metadata_file: str, filename: str
    ) -> BundleIndexFile:
        # Galaxy keeps no hash of metadata files, so this one is downloaded,
        # with the key, since the dataset may not be public yet.
        path = f"/api/datasets/{dataset_id}/metadata_file"
        with tempfile.TemporaryDirectory(prefix="brc-index-") as workdir:
            local = Path(workdir) / filename
            sha256, size = self.client.download(
                path, local, params={"metadata_file": metadata_file}
            )
            with local.open("rb") as index:
                magic = index.read(len(BAI_MAGIC))
        # Galaxy indexes a BAM whose longest reference is over 2^29 - 1 bp
        # as CSI, and stores that as its bam_index as well; viewers pick the
        # parser by the .bai name and would fail on it.
        if filename.endswith(".bai") and magic != BAI_MAGIC:
            raise OutputMismatch(
                f"dataset {dataset_id}'s {metadata_file} is published as "
                f"{filename}, but {filename} isn't a BAI index (Galaxy makes a "
                "CSI index for a reference longer than 2^29 - 1 bp)"
            )
        if filename.endswith(".tbi") and not magic.startswith(TBI_MAGIC):
            raise OutputMismatch(
                f"dataset {dataset_id}'s {metadata_file} is published as "
                f"{filename}, but {filename} isn't a BGZF/TBI tabix index"
            )
        url = f"{self.client.base_url}{path}?metadata_file={metadata_file}"
        return BundleIndexFile(filename=filename, url=url, size=size, sha256=sha256)

    def _extract_properties(
        self, producer: Producer, files: Sequence[BundleFile]
    ) -> Optional[Dict[str, PropertyValue]]:
        if producer.property_extractor is None:
            return None
        extractor = EXTRACTORS.get(producer.property_extractor)
        if extractor is None:
            raise OutputMismatch(
                f"unknown property_extractor {producer.property_extractor!r}"
            )
        by_role = {file.role: file for file in files}
        with tempfile.TemporaryDirectory(prefix="brc-props-") as workdir:
            downloaded: Dict[str, Path] = {}
            for role in sorted(extractor.roles):
                file = by_role[role]
                local = Path(workdir) / file.filename
                self.client.download(
                    f"/api/datasets/{file.dataset_id}/display",
                    local,
                    params={"to_ext": file.datatype},
                )
                downloaded[role] = local
            try:
                extracted = extractor.extract(downloaded)
            except PropertyExtractionError as exc:
                raise OutputMismatch(
                    f"{producer.property_extractor} failed: {exc}"
                ) from exc

        specs = {spec.name: spec for spec in producer.properties}
        if set(extracted) != set(specs):
            raise OutputMismatch(
                f"{producer.property_extractor} returned properties "
                f"{sorted(extracted)}, but {producer.id} v{producer.version} "
                f"declares {sorted(specs)}"
            )
        for name, spec in specs.items():
            try:
                validate_property_value(name, extracted[name], spec)
            except ValueError as exc:
                raise OutputMismatch(
                    f"{producer.property_extractor} produced invalid {exc}"
                ) from exc
        return extracted

    def _ro_crate(
        self,
        invocation: Mapping[str, Any],
        properties: Optional[Mapping[str, PropertyValue]] = None,
        property_specs: Sequence[ProducerProperty] = (),
    ) -> BundleFile:
        """Export the invocation's Workflow Run RO-Crate, strip its jobs'
        internals, attach any bundle properties as PropertyValue nodes,
        upload it back into its history, and check Galaxy has the stripped
        bytes. Making it public is left to the caller, with everything else."""
        invocation_id = invocation["id"]
        request = self.client.post(
            f"/api/invocations/{invocation_id}/prepare_store_download",
            # The files are published on their own; with them the crate
            # repeats every dataset's bytes (54 MB for a 23 MB BAM run).
            json={"model_store_format": "rocrate.zip", "include_files": False},
        )
        storage_id = request["storage_request_id"]
        self._poll(
            lambda: (
                True
                if self.client.get(f"/api/short_term_storage/{storage_id}/ready")
                is True
                else None
            ),
            self.export_timeout,
            f"the RO-Crate of invocation {invocation_id}",
        )
        # Published beside the outputs, so stored where they were asked to
        # be, not in the history's default (maybe scratch) store.
        request = self.client.get(f"/api/invocations/{invocation_id}/request") or {}
        with tempfile.TemporaryDirectory(prefix="brc-ro-crate-") as workdir:
            exported = Path(workdir) / "exported.zip"
            self.client.download(f"/api/short_term_storage/{storage_id}", exported)
            local = Path(workdir) / RO_CRATE_FILENAME
            _strip_crate(
                exported,
                local,
                properties=properties,
                property_specs=property_specs,
            )
            sha256, size = _file_digest(local)
            dataset = self._upload(
                invocation["history_id"],
                str(local),
                RO_CRATE_DATATYPE,
                binary=True,
                object_store_id=request.get("preferred_outputs_object_store_id")
                or request.get("preferred_object_store_id"),
            )
        crate = self._bundle_file(
            dataset["id"], RO_CRATE_ROLE, RO_CRATE_FILENAME, RO_CRATE_DATATYPE
        )
        if (crate.sha256, crate.size) != (sha256, size):
            raise DatasetError(
                f"the RO-Crate changed on upload: sent {size} bytes "
                f"{sha256}, Galaxy has {crate.size} bytes {crate.sha256}"
            )
        logger.info("Uploaded the RO-Crate as dataset %s", dataset["id"])
        return crate

    def publish(
        self,
        producer: Producer,
        accession: str,
        invocation_id: str,
        force: bool = False,
        compared_to: Optional[str] = None,
    ) -> PublishResult:
        """Check, make public and record an invocation's outputs, and write
        the bundle's manifest.

        Waits for the invocation first, so it works the same on one just
        started and one long finished. Every check runs before the manifest
        is written; if any fails, nothing is. Everything that doesn't need
        public access (states, datatypes, indexes, hashes, the RO-Crate)
        runs before anything is made public; only the anonymous probes come
        after. Permissions aren't restored if a probe then fails.

        A run already published is always refused. Another run of the same
        recipe is refused unless force, which publishes this one as a new
        bundle beside it; nothing ever replaces a manifest. Publishes of
        one recipe, force or not, take turns: a lock file in the bundles dir
        is held from the recipe check to the manifest, and a second publish
        is refused with PublishInProgress while it's held.
        """
        subject = check_subject(producer, self.assemblies, accession, compared_to)
        invocation = self.wait(invocation_id)
        self._check_workflow(producer, invocation)
        digests = self._invocation_digests(producer, subject, invocation)
        recipe = recipe_hash(producer.id, producer.version, digests)
        bundle = bundle_id(
            producer.id,
            producer.version,
            accession,
            recipe,
            run_hash(self.client.base_url, invocation_id),
        )
        # Held from the recipe check to the manifest, so two publishers of
        # one recipe (from different runs) can't both pass the check.
        with self._recipe_lock(producer, accession, recipe):
            return self._publish(
                producer,
                subject,
                invocation,
                digests,
                recipe,
                bundle,
                force,
            )

    def run_and_publish(
        self,
        producer: Producer,
        accession: str,
        inputs: Mapping[str, str],
        force: bool = False,
        intermediate_object_store_id: Optional[str] = None,
        outputs_object_store_id: Optional[str] = None,
        compared_to: Optional[str] = None,
    ) -> PublishResult:
        """run, then publish the invocation it started: what the CLI's run
        does."""
        started = self.run(
            producer,
            accession,
            inputs,
            force=force,
            intermediate_object_store_id=intermediate_object_store_id,
            outputs_object_store_id=outputs_object_store_id,
            compared_to=compared_to,
        )
        return self.publish(
            producer,
            accession,
            started.invocation_id,
            force=force,
            compared_to=compared_to,
        )

    def _publish(
        self,
        producer: Producer,
        subject: Subject,
        invocation: Mapping[str, Any],
        digests: Dict[str, RecipeInput],
        recipe: str,
        bundle: str,
        force: bool,
    ) -> PublishResult:
        invocation_id = invocation["id"]
        accession = subject.assembly
        path = bundle_path(self.bundles_dir, accession, bundle)
        if path.exists():
            raise AlreadyPublished(path, same_run=True)
        if force:
            self._refuse_published_invocation(
                producer, accession, recipe, invocation_id
            )
        else:
            self._refuse_published_recipe(producer, accession, recipe)

        outputs = invocation.get("outputs") or {}
        datasets = {}
        for output in producer.outputs:
            ref = outputs.get(output.label)
            if ref is None or ref.get("src") != "hda":
                raise OutputMismatch(
                    f"invocation {invocation_id} has no output dataset "
                    f"labelled {output.label}"
                )
            dataset = self._dataset(ref["id"])
            if dataset.get("state") != "ok":
                raise DatasetError(
                    f"output {output.label} ({ref['id']}) is {dataset.get('state')}"
                )
            if dataset.get("extension") != output.datatype:
                raise OutputMismatch(
                    f"output {output.label} ({ref['id']}) is "
                    f"{dataset.get('extension')}, not {output.datatype}"
                )
            if output.index is not None:
                kinds = {m.get("file_type") for m in dataset.get("meta_files") or []}
                if output.index.metadata_file not in kinds:
                    raise OutputMismatch(
                        f"output {output.label} ({ref['id']}) has no "
                        f"{output.index.metadata_file} metadata file"
                    )
            datasets[output.label] = dataset

        files = []
        for output in producer.outputs:
            dataset_id = datasets[output.label]["id"]
            index = None
            if output.index is not None:
                index = self._index_file(
                    dataset_id, output.index.metadata_file, output.index.filename
                )
            files.append(
                self._bundle_file(
                    dataset_id, output.role, output.filename, output.datatype, index
                )
            )
            logger.info("Hashed %s (%s)", output.filename, dataset_id)

        properties = self._extract_properties(producer, files)
        ro_crate = self._ro_crate(invocation, properties, producer.properties)
        manifest = BundleManifest(
            schema_version=1,
            bundle_id=bundle,
            published_at=datetime.now(timezone.utc),
            producer=ManifestProducer(id=producer.id, version=producer.version),
            subject=subject,
            recipe=Recipe(inputs=digests, recipe_hash=recipe),
            galaxy=GalaxyRun(
                base_url=self.client.base_url,
                invocation_id=invocation_id,
                history_id=invocation["history_id"],
                workflow_id=invocation["workflow_id"],
            ),
            files=files,
            ro_crate=ro_crate,
            properties=properties,
        )
        check_bundle(manifest, producer)

        # Only now, with nothing left that could fail on its own, is
        # anything made public; then everything is checked as anyone sees it.
        for dataset in [*files, ro_crate]:
            self._make_public(dataset.dataset_id)
        for file in manifest.published():
            self._check_anonymous(file.url, file.size)
            logger.info("Checked %s", file.filename)

        try:
            write_manifest(manifest, path)
        except FileExistsError:
            # Another publisher wrote this run's manifest since the check.
            raise AlreadyPublished(path, same_run=True) from None
        logger.info("Wrote %s", path)
        return PublishResult(manifest=manifest, path=path)
