"""Pure preflight validation, subject checks, source hygiene, workflow tagging,
upstream bundle resolution, and error/result types for the Galaxy asset
publisher. Kept free of Galaxy HTTP client calls so batch planning and CLI
validation can import it directly."""

import hashlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import (
    Any,
    Collection,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)
from urllib.parse import urlparse

from pydantic import TypeAdapter, ValidationError

from app.models.assets import (
    BOUND_SOURCES,
    OPERATOR_SOURCE,
    PANEL_ASSEMBLY_FASTAS_SOURCE,
    BundleFile,
    BundleManifest,
    CollectionProducerInput,
    DatasetProducerInput,
    InputSource,
    ParameterProducerInput,
    Producer,
    RecipeCollectionInput,
    RecipeInput,
    RecipeParameterValue,
    Subject,
)
from app.models.galaxy import TERMINAL_JOB_STATES, GalaxyJobState
from app.services.asset_galaxy import PublishError
from app.services.asset_panels import PanelRegistry, UnknownPanel
from app.services.asset_registry import (
    ASSETS_DIR,
    RegistryError,
    bound_inputs,
    check_collection_identifiers,
    expected_parameter_value,
    genome_inputs,
    upstream_role_file,
)
from app.services.asset_store import manifests_for_producer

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

_SOURCE = TypeAdapter(InputSource)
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
    try:
        return expected_parameter_value(spec, subject)
    except RegistryError as exc:
        raise InputError(str(exc)) from None


def _check_collection_identifiers(
    where: str,
    spec: CollectionProducerInput,
    identifiers: Sequence[str],
    subject: Subject,
) -> None:
    try:
        check_collection_identifiers(where, spec, identifiers, subject)
    except RegistryError as exc:
        raise InputError(str(exc)) from None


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


def _upstream_candidates(
    spec: DatasetProducerInput, subject: Subject, bundles_dir: Path
) -> List[BundleManifest]:
    assert spec.upstream_producer is not None
    try:
        return manifests_for_producer(bundles_dir, spec.upstream_producer, subject)
    except (RegistryError, OSError) as exc:
        raise InputError(
            f"input {spec.label}: can't inspect upstream bundles for "
            f"{spec.upstream_producer}: {exc}"
        ) from exc


def _select_override_candidate(
    spec: DatasetProducerInput,
    subject: Subject,
    candidates: Sequence[BundleManifest],
    override_id: str,
) -> BundleManifest:
    chosen = next((m for m in candidates if m.bundle_id == override_id), None)
    if chosen is None:
        raise InputError(
            f"input {spec.label}: upstream bundle {override_id} isn't a "
            f"matching-composition published {spec.upstream_producer} bundle "
            f"for {subject.root_key}"
        )
    return chosen


def _resolve_upstream_bundle_outputs(
    producer: Producer,
    subject: Subject,
    bundles_dir: Path,
    upstream_bundles: Optional[Mapping[str, str]] = None,
) -> Dict[str, Tuple[BundleManifest, BundleFile]]:
    """Resolve `source: bundle_output` inputs against published manifests in
    `bundles_dir` matching the same subject (and panel `membership_sha256`)."""
    overrides = dict(upstream_bundles or {})
    bundle_specs = producer.bundle_output_inputs
    _check_upstream_bundle_overrides(producer, bundle_specs, overrides)

    resolved: Dict[str, Tuple[BundleManifest, BundleFile]] = {}
    for label, spec in bundle_specs.items():
        assert spec.upstream_producer is not None and spec.upstream_role is not None
        candidates = _upstream_candidates(spec, subject, bundles_dir)
        override_id = overrides.get(label)
        if override_id is not None:
            chosen = _select_override_candidate(spec, subject, candidates, override_id)
        elif candidates:
            chosen = candidates[-1]
        elif spec.optional:
            continue
        else:
            raise InputError(
                f"input {label}: no matching-composition published "
                f"{spec.upstream_producer} bundle found for {subject.root_key}"
            )

        matched_file = upstream_role_file(chosen, spec.upstream_role)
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


def _check_operator_keys(
    producer: Producer,
    noun: str,
    operator_specs: Mapping[str, Union[DatasetProducerInput, CollectionProducerInput]],
    given: Mapping[str, Any],
) -> None:
    required = {label for label, spec in operator_specs.items() if not spec.optional}
    missing = sorted(required - set(given))
    extra = sorted(set(given) - set(operator_specs))
    if missing or extra:
        raise InputError(
            f"{producer.id} v{producer.version} takes {noun} "
            f"{', '.join(sorted(operator_specs))}"
            + (f"; missing {', '.join(missing)}" if missing else "")
            + (f"; unknown {', '.join(extra)}" if extra else "")
        )


def _element_kind_and_object(
    elem: Mapping[str, Any],
) -> Tuple[str, Mapping[str, Any]]:
    obj = elem.get("object") or {}
    elem_type = elem.get("element_type") or (
        "dataset_collection" if obj.get("collection_type") is not None else "hda"
    )
    return str(elem_type), obj


@dataclass(frozen=True)
class _PreparedRunRequest:
    subject: Subject
    bound: Dict[str, Tuple[str, str]]
    upstream_resolved: Dict[str, Tuple[BundleManifest, BundleFile]]


def _prepare_run_request(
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
) -> _PreparedRunRequest:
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

    dataset_specs = producer.dataset_inputs
    collection_specs = producer.collection_inputs
    param_specs = producer.parameter_inputs

    for param_spec in param_specs.values():
        _expected_parameter_value(param_spec, subject)

    given_bound = [label for label in sorted(bound) if label in given_inputs]
    if given_bound:
        label = given_bound[0]
        bound_spec = dataset_specs[label]
        raise InputError(
            f"input {bound_spec.label} of {producer.id} v{producer.version} is "
            f"{_bound_of(bound[bound_spec.label][0], bound_spec.source)}, "
            "fetched from the assembly; don't pass it"
        )
    bundle_output_labels = producer.bundle_output_inputs
    given_chained = sorted(set(bundle_output_labels) & set(given_inputs))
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
    _check_operator_keys(producer, "inputs", operator_datasets, given_inputs)
    for label, source in given_inputs.items():
        _check_source_path_or_url(f"input {label}", source)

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
    _check_operator_keys(
        producer, "collections", operator_collections, given_collections
    )
    for label, elements in given_collections.items():
        col_spec = operator_collections[label]
        _check_collection_identifiers(
            f"collection {label}", col_spec, [ident for ident, _ in elements], subject
        )
        for ident, source in elements:
            _check_source_path_or_url(f"collection {label}[{ident}]", source)

    _check_upstream_bundle_overrides(producer, bundle_output_labels, upstream_bundles)
    upstream_resolved: Dict[str, Tuple[BundleManifest, BundleFile]] = {}
    if bundles_dir is not None and (bundle_output_labels or upstream_bundles):
        upstream_resolved = _resolve_upstream_bundle_outputs(
            producer, subject, bundles_dir, upstream_bundles
        )
    return _PreparedRunRequest(
        subject=subject, bound=bound, upstream_resolved=upstream_resolved
    )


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
    return _prepare_run_request(
        producer,
        assemblies,
        accession,
        inputs,
        compared_to,
        gene_models=gene_models,
        panel=panel,
        panels=panels,
        collections=collections,
        upstream_bundles=upstream_bundles,
        bundles_dir=bundles_dir,
    ).subject
