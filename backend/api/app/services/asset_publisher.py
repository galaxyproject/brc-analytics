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

import gzip
import hashlib
import logging
import os
import socket
import tempfile
import time
import zlib
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    Iterator,
    List,
    Literal,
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
    BOUND_SOURCES,
    BUNDLE_OUTPUT_SOURCE,
    OPERATOR_SOURCE,
    PANEL_ASSEMBLY_FASTAS_SOURCE,
    PANEL_ID_SOURCE,
    PANEL_REFERENCE_LABEL_SOURCE,
    RO_CRATE_DATATYPE,
    RO_CRATE_FILENAME,
    RO_CRATE_ROLE,
    BundleFile,
    BundleIndexFile,
    BundleManifest,
    CollectionElementDigest,
    CollectionProducerInput,
    DatasetProducerInput,
    GalaxyRun,
    InputDigest,
    InputSource,
    ManifestProducer,
    PanelMemberLabel,
    ParameterProducerInput,
    Producer,
    ProducerProperty,
    PropertyValue,
    Recipe,
    RecipeCollectionInput,
    RecipeInput,
    RecipeParameterValue,
    Subject,
    bundle_id,
    check_properties,
    recipe_hash,
    run_hash,
)
from app.models.galaxy import TERMINAL_JOB_STATES, GalaxyJobState
from app.services.asset_crate import (
    CrateError,
    property_value_entities,
    strip_crate,
    upstream_bundle_entities,
)
from app.services.asset_galaxy import AnonymousAccessError, GalaxyClient, PublishError
from app.services.asset_panels import PanelRegistry, UnknownPanel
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
    manifests_for_producer,
    manifests_for_recipe,
    recipe_lock_path,
    write_manifest,
)
from app.services.catalog_data import assembly_fasta_url

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Dataset states that will never become ok.
FAILED_DATASET_STATES = {"error", "failed_metadata", "discarded", "deleted", "paused"}
# Dataset states that can still transition to ok.
IN_PROGRESS_DATASET_STATES = frozenset(
    {"new", "upload", "queued", "running", "setting_metadata", "placeholder", ""}
)
# Conditional workflow steps can legitimately skip unused jobs.
OK_JOB_STATES = frozenset({GalaxyJobState.OK, GalaxyJobState.SKIPPED})
# Job states that fail fast rather than waiting for sibling jobs to finish.
FAILED_JOB_STATES = (TERMINAL_JOB_STATES - OK_JOB_STATES) | {GalaxyJobState.DELETING}
JOBS_PAGE = 500
COLLECTION_PAGE = 500
# What every BAI index starts with, and what every BGZF-compressed tabix
# index starts with once decompressed.
BAI_MAGIC = b"BAI\x01"
TBI_MAGIC = b"TBI\x01"
FAILED_INVOCATION_STATES = {"failed", "cancelled", "cancelling"}
SCHEDULED_INVOCATION_STATES = {"scheduled", "completed"}


class GalaxyTimeout(PublishError):
    """Galaxy didn't reach the expected state in time."""


class InputError(PublishError):
    """The inputs given don't match the producer's."""


class UnknownAssembly(PublishError):
    """The accession isn't an assembly in the BRC catalog."""


class UnknownPanelError(PublishError):
    """The panel id isn't registered in the panel registry."""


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
    collections: Dict[str, RecipeCollectionInput] = field(default_factory=dict)
    parameters: Dict[str, RecipeParameterValue] = field(default_factory=dict)
    omitted_inputs: List[str] = field(default_factory=list)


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


def resolve_source(where: str, source: str, base: Path) -> str:
    """Resolve a local source path relative to base, leaving URLs untouched."""
    if is_url(source):
        return source
    try:
        return str((base / Path(source).expanduser()).resolve())
    except RuntimeError as exc:
        # expanduser, for a ~user with no home directory.
        raise ValueError(f"{where}: {exc}") from exc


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
_PANEL_MEMBER_LABEL = TypeAdapter(PanelMemberLabel)
_STEP_TYPE_FOR_KIND = {
    "dataset": "data_input",
    "collection": "data_collection_input",
    "parameter": "parameter_input",
}
_GALAXY_PARAMETER_TYPE: Dict[str, str] = {
    "string": "text",
    "integer": "integer",
    "boolean": "boolean",
}
# Galaxy's Data.is_archive_download wraps `?to_ext=` downloads of these datatypes
# in a streaming ZipstreamWrapper (no Content-Length or byte ranges), whereas
# queryless `/display` serves the raw primary file via GalaxyFileResponse.
_ARCHIVE_DOWNLOAD_DATATYPES = frozenset({"html", "tool_markdown", "data_manager_json"})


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


def _check_invocation_input_dataset(
    label: str, dataset: Mapping[str, Any], datatype: str
) -> None:
    if dataset.get("state") != "ok":
        raise InputError(
            f"input {label} ({dataset.get('id')}) is in state "
            f"{dataset.get('state')!r}, not 'ok'"
        )
    if dataset.get("extension") != datatype:
        raise InputError(
            f"input {label} ({dataset.get('id')}) has datatype "
            f"{dataset.get('extension')!r}, expected {datatype!r}"
        )


def _bound_of(accession: str, source: str) -> str:
    """What a catalog-bound input is, for messages."""
    return f"{accession}'s {BOUND_SOURCES[source].noun}"


def _check_source_path_or_url(where: str, source: str) -> None:
    if is_url(source):
        # Caught here rather than once the run is done, when the
        # manifest records it.
        if not _recordable(source):
            raise InputError(
                f"{where}: a URL can't carry a user name or "
                "password, a query or a fragment, since the run's "
                "RO-Crate would publish it"
            )
    elif not Path(source).is_file():
        raise InputError(f"{where}: {source} is neither a file nor a URL")


def _expected_parameter_value(
    spec: ParameterProducerInput, subject: Subject
) -> RecipeParameterValue:
    if spec.source == OPERATOR_SOURCE:
        assert spec.value is not None
        return spec.value
    if subject.panel is None:
        raise InputError(f"parameter {spec.label} requires a panel subject")
    if spec.source == PANEL_ID_SOURCE:
        return subject.panel.panel_id
    if spec.source == PANEL_REFERENCE_LABEL_SOURCE:
        ref_label = subject.panel.reference_label
        if ref_label is None:
            raise InputError(
                f"parameter {spec.label} requires panel {subject.panel.panel_id} "
                "to define reference_assembly"
            )
        return ref_label
    raise InputError(f"unsupported parameter source {spec.source!r}")


def _check_collection_identifiers(
    where: str,
    spec: CollectionProducerInput,
    identifiers: Sequence[str],
    subject: Subject,
) -> None:
    if not identifiers:
        raise InputError(f"{where}: a collection must contain at least one element")
    seen = set()
    for ident in identifiers:
        try:
            _PANEL_MEMBER_LABEL.validate_python(ident)
        except ValidationError:
            raise InputError(
                f"{where}: invalid collection element identifier {ident!r}"
            ) from None
        if ident in seen:
            raise InputError(
                f"{where}: duplicate collection element identifier {ident!r}"
            )
        seen.add(ident)
    if spec.match_panel_members != "none":
        if subject.panel is None:
            raise InputError(f"{where}: match_panel_members requires a panel subject")
        member_labels = [m.label for m in subject.panel.members]
        if spec.match_panel_members == "exact" and list(identifiers) != member_labels:
            raise InputError(
                f"{where}: element identifiers {list(identifiers)} must match "
                f"panel members {member_labels} in order"
            )
        if spec.match_panel_members == "subset":
            unknown = sorted(set(identifiers) - set(member_labels))
            if unknown:
                raise InputError(
                    f"{where}: element identifier(s) not in panel "
                    f"{subject.panel.panel_id}: {', '.join(unknown)}"
                )


def _upstream_dataset_url(upstream: BundleManifest, file: BundleFile) -> str:
    """Queryless Galaxy display URL for a published upstream bundle file."""
    return (
        f"{upstream.galaxy.base_url.rstrip('/')}/api/datasets/{file.dataset_id}/display"
    )


def _check_upstream_bundle_overrides(
    producer: Producer,
    bundle_output_labels: Collection[str],
    upstream_bundles: Optional[Mapping[str, str]],
) -> None:
    extra = sorted(set(upstream_bundles or {}) - set(bundle_output_labels))
    if not extra:
        return
    if not bundle_output_labels:
        raise InputError(
            f"{producer.id} v{producer.version} declares no bundle_output inputs"
        )
    raise InputError(
        f"--upstream-bundle names input(s) that are not bundle_output "
        f"inputs of {producer.id} v{producer.version}: {', '.join(extra)}"
    )


def _resolve_upstream_bundle_outputs(
    producer: Producer,
    subject: Subject,
    bundles_dir: Path,
    upstream_bundles: Optional[Mapping[str, str]] = None,
) -> Dict[str, Tuple[BundleManifest, BundleFile]]:
    """Resolve `source: bundle_output` inputs against published manifests in
    `bundles_dir` matching the same subject (and panel `membership_sha256`)."""
    overrides = dict(upstream_bundles or {})
    bundle_specs = {
        i.label: i
        for i in producer.inputs
        if isinstance(i, DatasetProducerInput) and i.source == BUNDLE_OUTPUT_SOURCE
    }
    _check_upstream_bundle_overrides(producer, bundle_specs, overrides)

    resolved: Dict[str, Tuple[BundleManifest, BundleFile]] = {}
    for label, spec in bundle_specs.items():
        assert spec.upstream_producer is not None and spec.upstream_role is not None
        try:
            candidates = manifests_for_producer(
                bundles_dir, spec.upstream_producer, subject
            )
        except (RegistryError, OSError) as exc:
            raise InputError(
                f"input {label}: can't inspect upstream bundles for "
                f"{spec.upstream_producer}: {exc}"
            ) from exc

        override_id = overrides.get(label)
        if override_id is not None:
            chosen = next((m for m in candidates if m.bundle_id == override_id), None)
            if chosen is None:
                raise InputError(
                    f"input {label}: upstream bundle {override_id} isn't a "
                    f"matching-composition published {spec.upstream_producer} bundle "
                    f"for {subject.root_key}"
                )
        elif candidates:
            chosen = candidates[-1]
        elif spec.optional:
            continue
        else:
            raise InputError(
                f"input {label}: no matching-composition published "
                f"{spec.upstream_producer} bundle found for {subject.root_key}"
            )

        matched_file = next(
            (f for f in chosen.files if f.role == spec.upstream_role), None
        )
        if matched_file is None:
            raise InputError(
                f"input {label}: upstream bundle {chosen.bundle_id} has no "
                f"{spec.upstream_role} output"
            )
        resolved[label] = (chosen, matched_file)
    return resolved


def check_subject(
    producer: Producer,
    assemblies: Collection[str],
    accession: Optional[str] = None,
    compared_to: Optional[str] = None,
    *,
    panel: Optional[str] = None,
    panels: Optional[PanelRegistry] = None,
) -> Subject:
    """The bundle's subject, refused unless the producer can have it:
    assembly/compared accessions in the BRC catalog for assembly producers, or
    a registered panel whose member accessions are all in the catalog for panel
    producers."""
    if producer.for_panel:
        if accession is not None or compared_to is not None:
            raise InputError(
                f"{producer.id} v{producer.version} targets a comparative panel; "
                "pass --panel instead of --assembly/--compare-to"
            )
        if panel is None:
            raise InputError(
                f"{producer.id} v{producer.version} targets a comparative panel; "
                "pass --panel"
            )
        if panels is None:
            raise UnknownPanelError(
                f"panel {panel} can't be resolved without a panel registry"
            )
        try:
            panel_def = panels.get(panel)
        except UnknownPanel:
            raise UnknownPanelError(
                f"panel {panel} isn't registered in the panel registry"
            ) from None
        missing_members = [
            m.accession for m in panel_def.members if m.accession not in assemblies
        ]
        if missing_members:
            raise UnknownAssembly(
                f"panel {panel} references assembly accession(s) not in the BRC "
                f"catalog: {', '.join(missing_members)}"
            )
        return Subject(panel=panel_def.to_subject())

    if panel is not None:
        raise InputError(
            f"{producer.id} v{producer.version} works on an assembly, not a panel"
        )
    if accession is None:
        raise InputError(
            f"{producer.id} v{producer.version} requires an assembly accession"
        )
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
    accession: Optional[str] = None,
    inputs: Optional[Mapping[str, str]] = None,
    compared_to: Optional[str] = None,
    *,
    gene_models: Mapping[str, str],
    panel: Optional[str] = None,
    panels: Optional[PanelRegistry] = None,
    collections: Optional[Mapping[str, Sequence[Tuple[str, str]]]] = None,
    upstream_bundles: Optional[Mapping[str, str]] = None,
    bundles_dir: Optional[Path] = None,
) -> Subject:
    """Everything run checks before asking anything of Galaxy: the subject,
    that operator dataset/collection inputs match the producer's unbound
    inputs (accounting for optional inputs), that every file/URL is recordable,
    that panel parameter bindings resolve, and that any bundle_output inputs
    resolve against matching-composition published bundles."""
    subject = check_subject(
        producer,
        assemblies,
        accession,
        compared_to,
        panel=panel,
        panels=panels,
    )
    given_inputs = inputs or {}
    given_collections = collections or {}
    try:
        bound = bound_inputs(producer, subject, gene_models=gene_models)
    except RegistryError as exc:
        raise InputError(str(exc)) from None

    dataset_specs = {
        i.label: i for i in producer.inputs if isinstance(i, DatasetProducerInput)
    }
    collection_specs = {
        i.label: i for i in producer.inputs if isinstance(i, CollectionProducerInput)
    }
    param_specs = {
        i.label: i for i in producer.inputs if isinstance(i, ParameterProducerInput)
    }

    # Check parameter bindings up front (e.g. panel_reference_label needs a reference).
    for param_spec in param_specs.values():
        _expected_parameter_value(param_spec, subject)

    # Check operator dataset inputs against bound, bundle_output, and optional specs.
    given_bound = [label for label in sorted(bound) if label in given_inputs]
    if given_bound:
        label = given_bound[0]
        bound_spec = dataset_specs[label]
        raise InputError(
            f"input {bound_spec.label} of {producer.id} v{producer.version} is "
            f"{_bound_of(bound[bound_spec.label][0], bound_spec.source)}, "
            "fetched from the assembly; don't pass it"
        )
    bundle_output_labels = {
        label
        for label, spec in dataset_specs.items()
        if spec.source == BUNDLE_OUTPUT_SOURCE
    }
    given_chained = sorted(bundle_output_labels & set(given_inputs))
    if given_chained:
        raise InputError(
            f"input {given_chained[0]} of {producer.id} v{producer.version} is a "
            "bundle_output resolved from an upstream bundle; don't pass --input"
        )

    operator_datasets = {
        label: spec
        for label, spec in dataset_specs.items()
        if label not in bound and spec.source == OPERATOR_SOURCE
    }
    required_datasets = {
        label for label, spec in operator_datasets.items() if not spec.optional
    }
    missing_datasets = sorted(required_datasets - set(given_inputs))
    extra_datasets = sorted(set(given_inputs) - set(operator_datasets))
    if missing_datasets or extra_datasets:
        raise InputError(
            f"{producer.id} v{producer.version} takes inputs "
            f"{', '.join(sorted(operator_datasets))}"
            + (f"; missing {', '.join(missing_datasets)}" if missing_datasets else "")
            + (f"; unknown {', '.join(extra_datasets)}" if extra_datasets else "")
        )
    for label, source in given_inputs.items():
        _check_source_path_or_url(f"input {label}", source)

    # Check collection inputs (panel_assembly_fastas auto-bound; operator collections).
    bound_collections = {
        label
        for label, spec in collection_specs.items()
        if spec.source == PANEL_ASSEMBLY_FASTAS_SOURCE
    }
    given_bound_cols = sorted(bound_collections & set(given_collections))
    if given_bound_cols:
        raise InputError(
            f"collection {given_bound_cols[0]} of {producer.id} v{producer.version} "
            "is fetched from panel member assemblies; don't pass it"
        )
    operator_collections = {
        label: spec
        for label, spec in collection_specs.items()
        if spec.source == OPERATOR_SOURCE
    }
    required_collections = {
        label for label, spec in operator_collections.items() if not spec.optional
    }
    missing_cols = sorted(required_collections - set(given_collections))
    extra_cols = sorted(set(given_collections) - set(operator_collections))
    if missing_cols or extra_cols:
        raise InputError(
            f"{producer.id} v{producer.version} takes collections "
            f"{', '.join(sorted(operator_collections))}"
            + (f"; missing {', '.join(missing_cols)}" if missing_cols else "")
            + (f"; unknown {', '.join(extra_cols)}" if extra_cols else "")
        )
    for label, elements in given_collections.items():
        col_spec = operator_collections[label]
        _check_collection_identifiers(
            f"collection {label}", col_spec, [ident for ident, _ in elements], subject
        )
        for ident, source in elements:
            _check_source_path_or_url(f"collection {label}[{ident}]", source)

    _check_upstream_bundle_overrides(producer, bundle_output_labels, upstream_bundles)
    if bundles_dir is not None and (bundle_output_labels or upstream_bundles):
        _resolve_upstream_bundle_outputs(
            producer, subject, bundles_dir, upstream_bundles
        )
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
        *,
        gene_models: Mapping[str, str],
        panels: Optional[PanelRegistry] = None,
    ):
        self.client = client
        # The BRC catalog's accessions: a bundle is only ever published for
        # one of them, so a mistyped accession can't land on another page.
        self.assemblies = assemblies
        self.gene_models = gene_models
        self.bundles_dir = bundles_dir
        self.assets_dir = assets_dir
        self._panels = panels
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

    def _panel_registry(self) -> PanelRegistry:
        if self._panels is None:
            try:
                self._panels = PanelRegistry.load(self.assets_dir)
            except (RegistryError, OSError) as exc:
                raise InputError(f"can't load panel registry: {exc}") from exc
        return self._panels

    def _create_list_collection(
        self,
        history_id: str,
        name: str,
        elements: Sequence[Tuple[str, str]],
    ) -> Dict[str, Any]:
        """Create a flat `list` HDCA in `history_id` and wait until populated."""
        created = self.client.post(
            f"/api/histories/{history_id}/contents/dataset_collections",
            json={
                "collection_type": "list",
                "name": name,
                "element_identifiers": [
                    {"name": ident, "src": "hda", "id": dataset_id}
                    for ident, dataset_id in elements
                ],
            },
        )
        hdca_id = created["id"]

        def check() -> Optional[Dict[str, Any]]:
            col: Dict[str, Any] = self.client.get(f"/api/dataset_collections/{hdca_id}")
            populated = col.get("populated_state")
            if populated == "failed":
                msg = col.get("populated_state_message") or ""
                raise DatasetError(
                    f"collection {name} ({hdca_id}) failed to populate"
                    + (f": {msg}" if msg else "")
                )
            if populated == "ok":
                return col
            return None

        return self._poll(check, self.upload_timeout, f"collection {name} ({hdca_id})")

    def _check_workflow_inputs(self, producer: Producer, workflow_id: str) -> None:
        """Verify declared producer input labels, step types, and parameter
        types match the imported workflow, and reject undeclared defaulted
        parameters that Galaxy would auto-populate on invoke."""
        workflow = self.client.get(f"/api/workflows/{workflow_id}")
        wf_inputs = (workflow or {}).get("inputs")
        wf_steps = (workflow or {}).get("steps")
        if not isinstance(wf_inputs, Mapping) or not isinstance(wf_steps, Mapping):
            raise OutputMismatch(
                f"workflow {workflow_id} has unexpected inputs or steps structure"
            )
        steps_by_label: Dict[str, Tuple[str, Mapping[str, Any]]] = {}
        for step_key, info in wf_inputs.items():
            if not isinstance(info, Mapping):
                raise OutputMismatch(
                    f"workflow {workflow_id} has invalid input entry {step_key!r}"
                )
            label = info.get("label")
            if not isinstance(label, str) or not label:
                raise OutputMismatch(
                    f"workflow {workflow_id} input step {step_key!r} has no label"
                )
            step = (
                wf_steps[str(step_key)]
                if str(step_key) in wf_steps
                else wf_steps.get(step_key)
            )
            if not isinstance(step, Mapping):
                raise OutputMismatch(
                    f"workflow {workflow_id} step {step_key!r} ({label!r}) is missing"
                )
            step_type = step.get("type")
            if not isinstance(step_type, str) or not step_type:
                raise OutputMismatch(
                    f"workflow {workflow_id} step {step_key!r} ({label!r}) "
                    "has no step type"
                )
            if label in steps_by_label:
                raise OutputMismatch(
                    f"workflow {workflow_id} has duplicate input label {label!r}"
                )
            raw_tool_inputs = step.get("tool_inputs")
            tool_inputs: Mapping[str, Any] = (
                raw_tool_inputs if isinstance(raw_tool_inputs, Mapping) else {}
            )
            steps_by_label[label] = (step_type, tool_inputs)

        declared_labels = {spec.label for spec in producer.inputs}
        for spec in producer.inputs:
            if spec.label not in steps_by_label:
                raise OutputMismatch(
                    f"workflow {workflow_id} has no input step labelled {spec.label!r}"
                )
            actual_type, tool_inputs = steps_by_label[spec.label]
            expected_type = _STEP_TYPE_FOR_KIND[spec.kind]
            if actual_type != expected_type:
                raise OutputMismatch(
                    f"workflow {workflow_id} input {spec.label!r} is "
                    f"{actual_type}, expected {expected_type}"
                )
            if isinstance(spec, ParameterProducerInput):
                expected_param_type = _GALAXY_PARAMETER_TYPE[spec.param_type]
                actual_param_type = tool_inputs.get("parameter_type")
                if actual_param_type != expected_param_type:
                    raise OutputMismatch(
                        f"workflow {workflow_id} input {spec.label!r} has "
                        f"parameter_type {actual_param_type!r}, expected "
                        f"{expected_param_type!r}"
                    )

        for label, (step_type, tool_inputs) in steps_by_label.items():
            if (
                label not in declared_labels
                and step_type == "parameter_input"
                and "default" in tool_inputs
            ):
                raise OutputMismatch(
                    f"workflow {workflow_id} has undeclared parameter input "
                    f"{label!r} with a default value; Galaxy would supply it "
                    "on invoke"
                )

    def _published_for_recipe(
        self, producer: Producer, accession: str, recipe: str, *, is_panel: bool = False
    ) -> List[Path]:
        try:
            return manifests_for_recipe(
                self.bundles_dir,
                producer.id,
                producer.version,
                accession,
                recipe,
                is_panel=is_panel,
            )
        except OSError as exc:
            raise PublishError(
                f"can't tell whether {accession}'s recipe is already published: {exc}"
            ) from exc

    def _refuse_published_recipe(
        self, producer: Producer, accession: str, recipe: str, *, is_panel: bool = False
    ) -> None:
        existing = self._published_for_recipe(
            producer, accession, recipe, is_panel=is_panel
        )
        if existing:
            raise AlreadyPublished(existing[-1], same_run=False)

    def _refuse_published_invocation(
        self,
        producer: Producer,
        accession: str,
        recipe: str,
        invocation_id: str,
        *,
        is_panel: bool = False,
    ) -> None:
        """Refuse a run already published under another bundle id. The run
        hash covers the base URL as given, so the same Galaxy spelled
        another way (case, a default port) names the same invocation
        differently; invocation ids don't collide in practice. A manifest
        that won't load might be this run, so it refuses too."""
        for path in self._published_for_recipe(
            producer, accession, recipe, is_panel=is_panel
        ):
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
        self, producer: Producer, accession: str, recipe: str, *, is_panel: bool = False
    ) -> Iterator[Path]:
        """Hold the lock file for publishing this recipe: created, or
        refused if it exists, in one step, and removed once the publish
        succeeds or fails.

        A lock left behind by a publisher that died is never broken here,
        only reported, since breaking a live one is the race the lock is
        there to stop.
        """
        path = recipe_lock_path(
            self.bundles_dir,
            producer.id,
            producer.version,
            accession,
            recipe,
            is_panel=is_panel,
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
        accession: Optional[str] = None,
        inputs: Optional[Mapping[str, str]] = None,
        force: bool = False,
        intermediate_object_store_id: Optional[str] = None,
        outputs_object_store_id: Optional[str] = None,
        compared_to: Optional[str] = None,
        *,
        panel: Optional[str] = None,
        collections: Optional[Mapping[str, Sequence[Tuple[str, str]]]] = None,
        upstream_bundles: Optional[Mapping[str, str]] = None,
    ) -> RunResult:
        """Upload the inputs (datasets and/or list collections) and invoke the
        producer's workflow on them.

        The recipe comes from Galaxy's hashes of the uploaded inputs, so
        nothing is decided until they're in Galaxy. If that recipe is
        already published this stops before invoking anything, unless
        force. The bundle id also names the invocation, so it's only known
        once the workflow is invoked.
        """
        given_inputs = inputs or {}
        panels = self._panel_registry() if producer.for_panel else None
        subject = check_run_request(
            producer,
            self.assemblies,
            accession,
            given_inputs,
            compared_to,
            gene_models=self.gene_models,
            panel=panel,
            panels=panels,
            collections=collections,
            upstream_bundles=upstream_bundles,
            bundles_dir=self.bundles_dir,
        )
        bound = bound_inputs(producer, subject, gene_models=self.gene_models)
        upstream_resolved = _resolve_upstream_bundle_outputs(
            producer, subject, self.bundles_dir, upstream_bundles
        )
        given_collections = collections or {}

        workflow_id = self.workflow(producer)
        self._check_workflow_inputs(producer, workflow_id)

        root = subject.root_key
        name = f"BRC assets: {producer.id} v{producer.version} {root}"
        if subject.compared_to is not None:
            name += f" vs {subject.compared_to}"
        history = self.client.post("/api/histories", json={"name": name})
        history_id = history["id"]
        logger.info("Created history %s", history_id)

        workflow_inputs: Dict[str, Any] = {}
        digests: Dict[str, RecipeInput] = {}
        collection_digests: Dict[str, RecipeCollectionInput] = {}
        parameters: Dict[str, RecipeParameterValue] = {}
        omitted_inputs: List[str] = []

        for spec in producer.inputs:
            if isinstance(spec, DatasetProducerInput):
                if spec.label in bound:
                    dataset = self._upload(
                        history_id, bound[spec.label][1], spec.datatype, decompress=True
                    )
                    digests[spec.label] = self._recipe_input(spec.label, dataset)
                elif spec.source == BUNDLE_OUTPUT_SOURCE:
                    if spec.label not in upstream_resolved:
                        omitted_inputs.append(spec.label)
                        continue
                    upstream_bundle, upstream_file = upstream_resolved[spec.label]
                    url = _upstream_dataset_url(upstream_bundle, upstream_file)
                    dataset = self._upload(history_id, url, spec.datatype)
                    recorded = self._recipe_input(spec.label, dataset)
                    if (recorded.sha256, recorded.size) != (
                        upstream_file.sha256,
                        upstream_file.size,
                    ):
                        raise InputError(
                            f"input {spec.label}: fetched upstream file from "
                            f"{upstream_bundle.bundle_id} has digest "
                            f"{recorded.sha256} ({recorded.size} bytes), expected "
                            f"{upstream_file.sha256} ({upstream_file.size} bytes)"
                        )
                    digests[spec.label] = recorded.model_copy(
                        update={"upstream_bundle_id": upstream_bundle.bundle_id}
                    )
                elif spec.label in given_inputs:
                    dataset = self._upload(
                        history_id, given_inputs[spec.label], spec.datatype
                    )
                    digests[spec.label] = self._recipe_input(spec.label, dataset)
                else:
                    omitted_inputs.append(spec.label)
                    continue
                workflow_inputs[spec.label] = {"id": dataset["id"], "src": "hda"}
                logger.info("Uploaded %s as dataset %s", spec.label, dataset["id"])
            elif isinstance(spec, CollectionProducerInput):
                if spec.source == PANEL_ASSEMBLY_FASTAS_SOURCE:
                    assert subject.panel is not None
                    raw_elements = [
                        (m.label, assembly_fasta_url(m.accession))
                        for m in subject.panel.members
                    ]
                    decompress = True
                elif spec.label in given_collections:
                    raw_elements = list(given_collections[spec.label])
                    decompress = False
                else:
                    omitted_inputs.append(spec.label)
                    continue

                uploaded_elements: List[Tuple[str, str]] = []
                element_digests: List[CollectionElementDigest] = []
                for ident, elem_source in raw_elements:
                    dataset = self._upload(
                        history_id, elem_source, spec.datatype, decompress=decompress
                    )
                    rec = self._recipe_input(f"{spec.label}[{ident}]", dataset)
                    uploaded_elements.append((ident, dataset["id"]))
                    element_digests.append(
                        CollectionElementDigest(
                            identifier=ident,
                            sha256=rec.sha256,
                            size=rec.size,
                            source=rec.source,
                        )
                    )
                hdca = self._create_list_collection(
                    history_id, spec.label, uploaded_elements
                )
                collection_digests[spec.label] = RecipeCollectionInput(
                    elements=element_digests
                )
                workflow_inputs[spec.label] = {"id": hdca["id"], "src": "hdca"}
                logger.info(
                    "Created collection %s (%d elements) as %s",
                    spec.label,
                    len(element_digests),
                    hdca["id"],
                )
            elif isinstance(spec, ParameterProducerInput):
                param_val = _expected_parameter_value(spec, subject)
                parameters[spec.label] = param_val
                workflow_inputs[spec.label] = param_val

        omitted_inputs.sort()
        recipe = recipe_hash(
            producer.id,
            producer.version,
            digests,
            collections=collection_digests,
            parameters=parameters,
            omitted_inputs=omitted_inputs,
        )
        if not force:
            self._refuse_published_recipe(
                producer, root, recipe, is_panel=subject.is_panel
            )

        payload: Dict[str, Any] = {
            "history_id": history_id,
            "inputs": workflow_inputs,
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
            root,
            recipe,
            run_hash(self.client.base_url, invocation["id"]),
        )
        logger.info("Invoked %s as invocation %s", bundle, invocation["id"])
        return RunResult(
            bundle_id=bundle,
            history_id=history_id,
            invocation_id=invocation["id"],
            inputs=digests,
            collections=collection_digests,
            parameters=parameters,
            omitted_inputs=omitted_inputs,
        )

    # wait

    def _paginate(
        self,
        path: str,
        page_size: int,
        params: Optional[Mapping[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        base = dict(params or {})
        while True:
            page = self.client.get(
                path,
                params={**base, "limit": page_size, "offset": len(items)},
            )
            page_items = page or []
            items.extend(page_items)
            if len(page_items) < page_size:
                return items

    def _invocation_jobs(self, invocation_id: str) -> List[Dict[str, Any]]:
        # Galaxy returns at most `limit` jobs per call. Ordered by creation
        # time, which never changes: Galaxy's default, update_time, can move
        # a job updated between two pages onto one already read.
        return self._paginate(
            "/api/jobs",
            JOBS_PAGE,
            {"invocation_id": invocation_id, "order_by": "create_time"},
        )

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

    def _collection_contents(
        self, hdca_id: str, parent_id: str
    ) -> List[Dict[str, Any]]:
        """Paginated elements of a Galaxy dataset collection."""
        return self._paginate(
            f"/api/dataset_collections/{hdca_id}/contents/{parent_id}",
            COLLECTION_PAGE,
        )

    def _collection_leaf_states(
        self, hdca_id: str, collection: Mapping[str, Any], *, is_root: bool = True
    ) -> Optional[List[Tuple[str, str]]]:
        """Leaf (dataset_id, state) pairs for an output collection, or None if
        the collection is still being populated. Raises InvocationFailed if
        population failed."""
        populated_state = collection.get("populated_state")
        if populated_state == "failed":
            msg = collection.get("populated_state_message") or ""
            raise InvocationFailed(
                f"output collection {hdca_id} failed to populate"
                + (f": {msg}" if msg else "")
            )
        if populated_state is not None:
            if populated_state != "ok":
                return None
        elif is_root or collection.get("populated") is not True:
            return None

        # Prefer paginated /contents/{parent_id} so large collections aren't
        # truncated, falling back to inline elements when collection id is absent.
        # On nested DCObject items returned by /contents/{parent_id}, the
        # collection id is in "id" rather than "collection_id".
        parent_id = (
            collection.get("collection_id")
            if is_root
            else (collection.get("collection_id") or collection.get("id"))
        )
        if parent_id:
            elements = self._collection_contents(hdca_id, str(parent_id))
        else:
            elements = list(collection.get("elements") or [])

        leaves: List[Tuple[str, str]] = []
        for elem in elements:
            obj = elem.get("object") or {}
            elem_type = elem.get("element_type") or (
                "dataset_collection"
                if obj.get("collection_type") is not None
                else "hda"
            )
            if elem_type == "dataset_collection":
                if not obj:
                    raise InvocationFailed(
                        f"output collection {hdca_id} has an empty nested collection"
                    )
                nested = self._collection_leaf_states(hdca_id, obj, is_root=False)
                if nested is None:
                    return None
                leaves.extend(nested)
            else:
                ds_id = obj.get("id") or elem.get("hda_id") or ""
                if not ds_id:
                    raise InvocationFailed(
                        f"output collection {hdca_id} has an element with no dataset id"
                    )
                state = obj.get("state") or ""
                if not state:
                    state = self._dataset(str(ds_id)).get("state") or ""
                leaves.append((str(ds_id), str(state)))
        return leaves

    def _check_output_collections(
        self, invocation_id: str, invocation: Mapping[str, Any]
    ) -> bool:
        """Return True once every output collection is populated and every leaf
        dataset has finished cleanly; False while still populating/running;
        raise InvocationFailed immediately on any failed collection or leaf."""
        for label, ref in sorted((invocation.get("output_collections") or {}).items()):
            hdca_id = ref["id"]
            collection = self.client.get(f"/api/dataset_collections/{hdca_id}")
            leaves = self._collection_leaf_states(hdca_id, collection)
            if leaves is None:
                return False
            for ds_id, state in leaves:
                if state == "ok":
                    continue
                if state in IN_PROGRESS_DATASET_STATES:
                    return False
                raise InvocationFailed(
                    f"invocation {invocation_id}: output collection {label} "
                    f"({hdca_id}) element {ds_id} is {state}"
                )
        return True

    def wait(self, invocation_id: str) -> Dict[str, Any]:
        """Wait for every job of an invocation, its subworkflows' included,
        and every output dataset/collection to finish.

        Fails fast if any job or collection element errors or pauses, allows
        skipped conditional jobs, and raises InvocationFailed unless every
        non-skipped job and output succeeds.
        """

        def check() -> Optional[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
            invocation = self.client.get(f"/api/invocations/{invocation_id}")
            jobs = self._scheduled_jobs(invocation, f"invocation {invocation_id}")
            if jobs is None:
                return None
            failed_now = [j for j in jobs if j.get("state") in FAILED_JOB_STATES]
            if failed_now:
                raise InvocationFailed(
                    f"invocation {invocation_id} is {invocation.get('state')}, but "
                    + ", ".join(
                        f"job {j['id']} is {j.get('state')}" for j in failed_now
                    ),
                    job_ids=[j["id"] for j in failed_now],
                )
            if not jobs or any(j.get("state") not in TERMINAL_JOB_STATES for j in jobs):
                return None
            if not self._check_output_collections(invocation_id, invocation):
                return None
            return invocation, jobs

        invocation, jobs = self._poll(
            check, self.invocation_timeout, f"invocation {invocation_id}"
        )
        failed = [j for j in jobs if j.get("state") not in OK_JOB_STATES]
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

    def _collection_input_elements(
        self,
        invocation_id: str,
        spec: CollectionProducerInput,
        subject: Subject,
        hdca_id: str,
    ) -> RecipeCollectionInput:
        """Read, verify, and digest a flat `list` HDCA input on an invocation."""
        collection = self.client.get(f"/api/dataset_collections/{hdca_id}")
        if collection.get("populated_state") != "ok":
            raise InputError(
                f"input {spec.label} ({hdca_id}) of invocation {invocation_id} "
                f"is not populated ({collection.get('populated_state')!r})"
            )
        if collection.get("collection_type") != spec.collection_type:
            raise InputError(
                f"input {spec.label} ({hdca_id}) of invocation {invocation_id} "
                f"has collection_type {collection.get('collection_type')!r}, "
                f"expected {spec.collection_type!r}"
            )
        parent_id = collection.get("collection_id")
        if parent_id:
            elements = self._collection_contents(hdca_id, str(parent_id))
        else:
            elements = list(collection.get("elements") or [])
        if not elements:
            raise InputError(
                f"input {spec.label} ({hdca_id}) of invocation {invocation_id} is empty"
            )

        parsed: List[Tuple[str, Mapping[str, Any], CollectionElementDigest]] = []
        for elem in elements:
            obj = elem.get("object") or {}
            elem_type = elem.get("element_type") or (
                "dataset_collection"
                if obj.get("collection_type") is not None
                else "hda"
            )
            if elem_type == "dataset_collection":
                raise InputError(
                    f"input {spec.label} ({hdca_id}) contains a nested collection; "
                    "only flat list collections are supported"
                )
            ident = elem.get("element_identifier")
            if not isinstance(ident, str) or not ident:
                raise InputError(
                    f"input {spec.label} ({hdca_id}) has an element without an "
                    "identifier"
                )
            hda_id = obj.get("id") or elem.get("hda_id")
            if not hda_id:
                raise InputError(
                    f"input {spec.label} ({hdca_id}) element {ident!r} has no HDA id"
                )
            dataset = self._dataset(str(hda_id))
            _check_invocation_input_dataset(
                f"{spec.label}[{ident}]", dataset, spec.datatype
            )
            rec = self._recipe_input(f"{spec.label}[{ident}]", dataset)
            parsed.append(
                (
                    ident,
                    dataset,
                    CollectionElementDigest(
                        identifier=ident,
                        sha256=rec.sha256,
                        size=rec.size,
                        source=rec.source,
                    ),
                )
            )

        identifiers = [ident for ident, _, _ in parsed]
        _check_collection_identifiers(f"input {spec.label}", spec, identifiers, subject)

        if spec.source == PANEL_ASSEMBLY_FASTAS_SOURCE:
            assert subject.panel is not None
            members = subject.panel.members
            if len(parsed) != len(members):
                raise InputError(
                    f"input {spec.label} ({hdca_id}) has {len(parsed)} element(s), "
                    f"but panel {subject.panel.panel_id} has {len(members)}"
                )
            for (ident, elem_dataset, _), member in zip(parsed, members, strict=True):
                expected_url = assembly_fasta_url(member.accession)
                sources = _primary_sources(elem_dataset)
                if ident != member.label or sources != [expected_url]:
                    raise InputError(
                        f"input {spec.label} ({hdca_id}) element {ident!r} "
                        f"should be {member.label!r} fetched from {expected_url}, "
                        "but Galaxy has it from "
                        f"{', '.join(map(_shown, sources)) or 'an uploaded file'}"
                    )

        return RecipeCollectionInput(elements=[digest for _, _, digest in parsed])

    def _match_upstream_bundle(
        self,
        spec: DatasetProducerInput,
        subject: Subject,
        recorded: RecipeInput,
        upstream_bundles: Optional[Mapping[str, str]],
    ) -> str:
        assert spec.upstream_producer is not None and spec.upstream_role is not None
        try:
            candidates = manifests_for_producer(
                self.bundles_dir, spec.upstream_producer, subject
            )
        except (RegistryError, OSError) as exc:
            raise InputError(
                f"input {spec.label}: can't inspect upstream bundles for "
                f"{spec.upstream_producer}: {exc}"
            ) from exc

        digest_matches: List[Tuple[BundleManifest, BundleFile]] = []
        for candidate in reversed(candidates):
            matched_file = next(
                (f for f in candidate.files if f.role == spec.upstream_role), None
            )
            if matched_file is not None and (
                matched_file.sha256,
                matched_file.size,
            ) == (recorded.sha256, recorded.size):
                digest_matches.append((candidate, matched_file))

        url_matched = [
            candidate
            for candidate, matched_file in digest_matches
            if _upstream_dataset_url(candidate, matched_file) == recorded.source
        ]

        override_id = (upstream_bundles or {}).get(spec.label)
        if override_id is not None:
            if not any(m.bundle_id == override_id for m in candidates):
                raise InputError(
                    f"input {spec.label}: upstream bundle {override_id} isn't a "
                    f"matching-composition published {spec.upstream_producer} bundle "
                    f"for {subject.root_key}"
                )
            if url_matched and not any(m.bundle_id == override_id for m in url_matched):
                raise InputError(
                    f"input {spec.label}: fetched from {recorded.source} "
                    f"(upstream bundle {url_matched[0].bundle_id}), which "
                    f"conflicts with --upstream-bundle {spec.label}={override_id}"
                )
            for candidate, _ in digest_matches:
                if candidate.bundle_id == override_id:
                    return candidate.bundle_id
        elif url_matched:
            return url_matched[0].bundle_id
        elif digest_matches:
            return digest_matches[0][0].bundle_id

        raise InputError(
            f"input {spec.label} ({recorded.sha256[:12]}): doesn't match the "
            f"{spec.upstream_role} output of any matching-composition published "
            f"{spec.upstream_producer} bundle for {subject.root_key}"
        )

    def _invocation_recipe(
        self,
        producer: Producer,
        subject: Subject,
        invocation: Mapping[str, Any],
        upstream_bundles: Optional[Mapping[str, str]] = None,
    ) -> Recipe:
        """Build and verify the invocation's full typed Recipe.

        The invocation must have been given exactly the producer's declared
        inputs and parameters (allowing optional data/collection inputs to be
        omitted) and no invocation-time tool-step parameter overrides.
        """
        dataset_specs = {
            i.label: i for i in producer.inputs if isinstance(i, DatasetProducerInput)
        }
        collection_specs = {
            i.label: i
            for i in producer.inputs
            if isinstance(i, CollectionProducerInput)
        }
        param_specs = {
            i.label: i for i in producer.inputs if isinstance(i, ParameterProducerInput)
        }
        overrides = dict(upstream_bundles or {})
        bundle_output_labels = {
            label
            for label, spec in dataset_specs.items()
            if spec.source == BUNDLE_OUTPUT_SOURCE
        }
        _check_upstream_bundle_overrides(producer, bundle_output_labels, overrides)

        entries = list((invocation.get("inputs") or {}).values())
        refs = {entry.get("label"): entry for entry in entries}
        all_data_labels = set(dataset_specs) | set(collection_specs)
        optional_labels = {
            *(label for label, s in dataset_specs.items() if s.optional),
            *(label for label, s in collection_specs.items() if s.optional),
        }
        required_labels = all_data_labels - optional_labels
        actual_labels = set(refs)
        if (
            len(entries) != len(refs)
            or not required_labels.issubset(actual_labels)
            or not actual_labels.issubset(all_data_labels)
        ):
            raise InputError(
                f"invocation {invocation['id']} has inputs "
                f"{', '.join(sorted(str(k) for k in refs))}, but "
                f"{producer.id} v{producer.version} takes exactly "
                f"{', '.join(sorted(all_data_labels))}"
            )
        omitted_inputs = sorted(all_data_labels - actual_labels)

        raw_parameters = invocation.get("input_step_parameters") or {}
        if not param_specs:
            if raw_parameters:
                labels = sorted(
                    str(p.get("label") if isinstance(p, dict) else key)
                    for key, p in raw_parameters.items()
                )
                raise InputError(
                    f"invocation {invocation['id']} was given input parameters "
                    f"{', '.join(labels)}; {producer.id} v{producer.version} takes none"
                )
            recorded_params: Dict[str, RecipeParameterValue] = {}
        else:
            actual_params: Dict[str, Any] = {}
            for key, entry in raw_parameters.items():
                if not isinstance(entry, Mapping) or "label" not in entry:
                    raise InputError(
                        f"invocation {invocation['id']} has malformed input parameter "
                        f"{key!r}"
                    )
                label = str(entry["label"])
                if label in actual_params:
                    raise InputError(
                        f"invocation {invocation['id']} has duplicate input parameter "
                        f"label {label!r}"
                    )
                actual_params[label] = entry.get("parameter_value")
            if set(actual_params) != set(param_specs):
                raise InputError(
                    f"invocation {invocation['id']} has input parameters "
                    f"{', '.join(sorted(actual_params))}, but "
                    f"{producer.id} v{producer.version} declares "
                    f"{', '.join(sorted(param_specs))}"
                )
            recorded_params = {}
            for label, param_spec in param_specs.items():
                expected_val = _expected_parameter_value(param_spec, subject)
                actual_val = actual_params[label]
                if type(actual_val) is not type(expected_val) or (
                    actual_val != expected_val
                ):
                    raise InputError(
                        f"invocation {invocation['id']}: parameter {label} is "
                        f"{actual_val!r}, but {producer.id} v{producer.version} "
                        f"expects {expected_val!r}"
                    )
                recorded_params[label] = expected_val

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

        digests: Dict[str, RecipeInput] = {}
        for label, ds_spec in dataset_specs.items():
            if label not in refs:
                continue
            ref = refs[label]
            if ref.get("src") != "hda":
                raise InputError(
                    f"input {ds_spec.label} is a {ref.get('src')}, not a dataset"
                )
            dataset = self._dataset(ref["id"])
            _check_invocation_input_dataset(ds_spec.label, dataset, ds_spec.datatype)
            if ds_spec.label in bound:
                bound_acc, url = bound[ds_spec.label]
                sources = _primary_sources(dataset)
                if sources != [url]:
                    raise InputError(
                        f"input {ds_spec.label} ({ref['id']}) of invocation "
                        f"{invocation['id']} should have been fetched from "
                        f"{url}, {_bound_of(bound_acc, ds_spec.source)}, "
                        "but Galaxy has it from "
                        f"{', '.join(map(_shown, sources)) or 'an uploaded file'}"
                    )
            recorded = self._recipe_input(ds_spec.label, dataset)
            if ds_spec.source == BUNDLE_OUTPUT_SOURCE:
                upstream_id = self._match_upstream_bundle(
                    ds_spec, subject, recorded, overrides
                )
                recorded = recorded.model_copy(
                    update={"upstream_bundle_id": upstream_id}
                )
            digests[ds_spec.label] = recorded

        collections: Dict[str, RecipeCollectionInput] = {}
        for label, col_spec in collection_specs.items():
            if label not in refs:
                continue
            ref = refs[label]
            if ref.get("src") != "hdca":
                raise InputError(
                    f"input {col_spec.label} is a {ref.get('src')}, not a collection"
                )
            collections[col_spec.label] = self._collection_input_elements(
                invocation["id"], col_spec, subject, ref["id"]
            )

        r_hash = recipe_hash(
            producer.id,
            producer.version,
            digests,
            collections=collections,
            parameters=recorded_params,
            omitted_inputs=omitted_inputs,
        )
        return Recipe(
            inputs=digests,
            collections=collections,
            parameters=recorded_params,
            omitted_inputs=omitted_inputs,
            recipe_hash=r_hash,
        )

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
        if datatype in _ARCHIVE_DOWNLOAD_DATATYPES:
            return f"{base}/api/datasets/{dataset_id}/display"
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
            if filename.endswith(".bai"):
                with local.open("rb") as index:
                    magic = index.read(len(BAI_MAGIC))
                # Galaxy indexes a BAM whose longest reference is over 2^29 - 1
                # bp as CSI, and stores that as its bam_index as well; viewers
                # pick the parser by the .bai name and would fail on it.
                if magic != BAI_MAGIC:
                    raise OutputMismatch(
                        f"dataset {dataset_id}'s {metadata_file} is published as "
                        f"{filename}, but {filename} isn't a BAI index (Galaxy "
                        "makes a CSI index for a reference longer than 2^29 - 1 bp)"
                    )
            elif filename.endswith(".tbi"):
                # Tabix (.tbi) is BGZF-compressed and decompresses to TBI\x01
                # (unlike CSI\x01 or an arbitrary gzipped file).
                try:
                    with gzip.open(local, "rb") as index:
                        magic = index.read(len(TBI_MAGIC))
                except (OSError, EOFError, zlib.error, gzip.BadGzipFile) as exc:
                    raise OutputMismatch(
                        f"dataset {dataset_id}'s {metadata_file} is published as "
                        f"{filename}, but {filename} isn't a valid gzipped tabix "
                        f"index: {exc}"
                    ) from exc
                if magic != TBI_MAGIC:
                    raise OutputMismatch(
                        f"dataset {dataset_id}'s {metadata_file} is published as "
                        f"{filename}, but {filename} isn't a TBI tabix index"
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
                    params=(
                        None
                        if file.datatype in _ARCHIVE_DOWNLOAD_DATATYPES
                        else {"to_ext": file.datatype}
                    ),
                )
                downloaded[role] = local
            try:
                extracted = extractor.extract(downloaded)
            except PropertyExtractionError as exc:
                raise OutputMismatch(
                    f"{producer.property_extractor} failed: {exc}"
                ) from exc

        try:
            check_properties(extracted, producer)
        except ValueError as exc:
            raise OutputMismatch(
                f"{producer.property_extractor} produced invalid properties: {exc}"
            ) from exc
        return extracted

    def _ro_crate(
        self,
        invocation: Mapping[str, Any],
        properties: Optional[Mapping[str, PropertyValue]] = None,
        property_specs: Sequence[ProducerProperty] = (),
        recipe_inputs: Optional[Mapping[str, RecipeInput]] = None,
    ) -> BundleFile:
        """Export the invocation's Workflow Run RO-Crate, strip its jobs'
        internals, attach any bundle properties and upstream bundle provenance
        as PropertyValue nodes, upload it back into its history, and check
        Galaxy has the stripped bytes. Making it public is left to the caller,
        with everything else."""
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
            entities: List[Dict[str, Any]] = []
            if properties is not None:
                entities.extend(property_value_entities(properties, property_specs))
            if recipe_inputs:
                entities.extend(upstream_bundle_entities(recipe_inputs))
            try:
                strip_crate(exported, local, extra_entities=entities)
            except CrateError as exc:
                raise DatasetError(str(exc)) from exc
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
        accession: Optional[str] = None,
        invocation_id: Optional[str] = None,
        force: bool = False,
        compared_to: Optional[str] = None,
        *,
        panel: Optional[str] = None,
        upstream_bundles: Optional[Mapping[str, str]] = None,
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
        if not invocation_id:
            raise InputError("invocation_id is required to publish")
        panels = self._panel_registry() if producer.for_panel else None
        subject = check_subject(
            producer,
            self.assemblies,
            accession,
            compared_to,
            panel=panel,
            panels=panels,
        )
        invocation = self.wait(invocation_id)
        self._check_workflow(producer, invocation)
        recipe_obj = self._invocation_recipe(
            producer, subject, invocation, upstream_bundles=upstream_bundles
        )
        recipe = recipe_obj.recipe_hash
        bundle = bundle_id(
            producer.id,
            producer.version,
            subject.root_key,
            recipe,
            run_hash(self.client.base_url, invocation_id),
        )
        # Held from the recipe check to the manifest, so two publishers of
        # one recipe (from different runs) can't both pass the check.
        with self._recipe_lock(
            producer, subject.root_key, recipe, is_panel=subject.is_panel
        ):
            return self._publish(
                producer,
                subject,
                invocation,
                recipe_obj,
                bundle,
                force,
            )

    def run_and_publish(
        self,
        producer: Producer,
        accession: Optional[str] = None,
        inputs: Optional[Mapping[str, str]] = None,
        force: bool = False,
        intermediate_object_store_id: Optional[str] = None,
        outputs_object_store_id: Optional[str] = None,
        compared_to: Optional[str] = None,
        *,
        panel: Optional[str] = None,
        collections: Optional[Mapping[str, Sequence[Tuple[str, str]]]] = None,
        upstream_bundles: Optional[Mapping[str, str]] = None,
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
            panel=panel,
            collections=collections,
            upstream_bundles=upstream_bundles,
        )
        return self.publish(
            producer,
            accession,
            started.invocation_id,
            force=force,
            compared_to=compared_to,
            panel=panel,
            upstream_bundles=upstream_bundles,
        )

    def _publish(
        self,
        producer: Producer,
        subject: Subject,
        invocation: Mapping[str, Any],
        recipe_obj: Recipe,
        bundle: str,
        force: bool,
    ) -> PublishResult:
        invocation_id = invocation["id"]
        accession = subject.root_key
        recipe = recipe_obj.recipe_hash
        path = bundle_path(
            self.bundles_dir, accession, bundle, is_panel=subject.is_panel
        )
        if path.exists():
            raise AlreadyPublished(path, same_run=True)
        if force:
            self._refuse_published_invocation(
                producer, accession, recipe, invocation_id, is_panel=subject.is_panel
            )
        else:
            self._refuse_published_recipe(
                producer, accession, recipe, is_panel=subject.is_panel
            )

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
        ro_crate = self._ro_crate(
            invocation,
            properties,
            producer.properties,
            recipe_inputs=recipe_obj.inputs,
        )
        schema_version: Literal[1, 2] = (
            2 if (subject.is_panel or recipe_obj.uses_v2_features) else 1
        )
        manifest = BundleManifest(
            schema_version=schema_version,
            bundle_id=bundle,
            published_at=datetime.now(timezone.utc),
            producer=ManifestProducer(id=producer.id, version=producer.version),
            subject=subject,
            recipe=recipe_obj,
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
