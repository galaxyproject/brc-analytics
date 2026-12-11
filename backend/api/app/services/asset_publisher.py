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

Preflight/request validation lives in `asset_publish_requests`, invocation
polling and verification in `asset_invocations`, and output artifact / RO-Crate
handling in `asset_artifacts`; this module re-exports the public surface.
"""

import logging
import os
import socket
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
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

import yaml

from app.models.assets import (
    BUNDLE_OUTPUT_SOURCE,
    PANEL_ASSEMBLY_FASTAS_SOURCE,
    BundleFile,
    BundleManifest,
    CollectionElementDigest,
    CollectionProducerInput,
    DatasetProducerInput,
    GalaxyRun,
    InputDigest,
    ManifestProducer,
    ParameterProducerInput,
    Producer,
    Recipe,
    RecipeCollectionInput,
    RecipeInput,
    RecipeParameterValue,
    Subject,
    bundle_id,
    recipe_hash,
    run_hash,
)
from app.services.asset_artifacts import _AssetArtifactMixin
from app.services.asset_galaxy import GalaxyClient, PublishError
from app.services.asset_invocations import _AssetInvocationMixin
from app.services.asset_panels import PanelRegistry
from app.services.asset_properties import EXTRACTORS
from app.services.asset_publish_requests import (
    BAI_MAGIC,
    COLLECTION_PAGE,
    FAILED_DATASET_STATES,
    FAILED_INVOCATION_STATES,
    FAILED_JOB_STATES,
    IN_PROGRESS_DATASET_STATES,
    JOBS_PAGE,
    OK_JOB_STATES,
    SCHEDULED_INVOCATION_STATES,
    STALE_LOCK_AGE,
    TBI_MAGIC,
    AlreadyPublished,
    DatasetError,
    GalaxyTimeout,
    InputError,
    InvocationFailed,
    OutputMismatch,
    PublishInProgress,
    PublishResult,
    RunResult,
    UnknownAssembly,
    UnknownPanelError,
    _expected_parameter_value,
    _input_source,
    _prepare_run_request,
    _sha256_of,
    _source_name,
    _tag_for,
    _upstream_dataset_url,
    _workflow_bytes,
    check_run_request,
    check_subject,
    is_url,
    resolve_source,
    workflow_tag,
)
from app.services.asset_registry import (
    ASSETS_DIR,
    RegistryError,
    check_bundle,
    expected_panel_fasta_sources,
    matches_upstream_digest,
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

__all__ = [
    "ASSETS_DIR",
    "AlreadyPublished",
    "AssetPublisher",
    "BAI_MAGIC",
    "COLLECTION_PAGE",
    "DatasetError",
    "EXTRACTORS",
    "FAILED_DATASET_STATES",
    "FAILED_INVOCATION_STATES",
    "FAILED_JOB_STATES",
    "GalaxyTimeout",
    "IN_PROGRESS_DATASET_STATES",
    "InputError",
    "InvocationFailed",
    "JOBS_PAGE",
    "OK_JOB_STATES",
    "OutputMismatch",
    "PublishInProgress",
    "PublishResult",
    "RunResult",
    "SCHEDULED_INVOCATION_STATES",
    "STALE_LOCK_AGE",
    "TBI_MAGIC",
    "UnknownAssembly",
    "UnknownPanelError",
    "check_bundle",
    "check_run_request",
    "check_subject",
    "is_url",
    "resolve_source",
    "workflow_tag",
]


class AssetPublisher(_AssetInvocationMixin, _AssetArtifactMixin):
    """Runs producers in one Galaxy and publishes their bundles."""

    def __init__(
        self,
        client: GalaxyClient,
        assemblies: Collection[str],
        bundles_dir: Path = BUNDLES_DIR,
        assets_dir: Optional[Path] = None,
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
        self.assets_dir = ASSETS_DIR if assets_dir is None else assets_dir
        self._panels = panels
        self.poll_interval = poll_interval
        self.upload_timeout = upload_timeout
        self.invocation_timeout = invocation_timeout
        self.hash_timeout = hash_timeout
        self.export_timeout = export_timeout
        self._sleep = sleep
        self._clock = clock
        self._username: Optional[str] = None

    def _jobs_page_size(self) -> int:
        return JOBS_PAGE

    def _collection_page_size(self) -> int:
        return COLLECTION_PAGE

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

    def _upload_dataset_input(
        self,
        history_id: str,
        spec: DatasetProducerInput,
        bound: Mapping[str, Tuple[str, str]],
        upstream_resolved: Mapping[str, Tuple[BundleManifest, BundleFile]],
        given_inputs: Mapping[str, str],
    ) -> Optional[Tuple[str, RecipeInput]]:
        if spec.label in bound:
            dataset = self._upload(
                history_id, bound[spec.label][1], spec.datatype, decompress=True
            )
            recorded = self._recipe_input(spec.label, dataset)
        elif spec.source == BUNDLE_OUTPUT_SOURCE:
            if spec.label not in upstream_resolved:
                return None
            upstream_bundle, upstream_file = upstream_resolved[spec.label]
            url = _upstream_dataset_url(upstream_bundle, upstream_file)
            dataset = self._upload(history_id, url, spec.datatype)
            recorded = self._recipe_input(spec.label, dataset)
            if not matches_upstream_digest(upstream_file, recorded):
                raise InputError(
                    f"input {spec.label}: fetched upstream file from "
                    f"{upstream_bundle.bundle_id} has digest "
                    f"{recorded.sha256} ({recorded.size} bytes), expected "
                    f"{upstream_file.sha256} ({upstream_file.size} bytes)"
                )
            recorded = recorded.model_copy(
                update={"upstream_bundle_id": upstream_bundle.bundle_id}
            )
        elif spec.label in given_inputs:
            dataset = self._upload(history_id, given_inputs[spec.label], spec.datatype)
            recorded = self._recipe_input(spec.label, dataset)
        else:
            return None
        logger.info("Uploaded %s as dataset %s", spec.label, dataset["id"])
        return dataset["id"], recorded

    def _upload_collection_input(
        self,
        history_id: str,
        spec: CollectionProducerInput,
        subject: Subject,
        given_collections: Mapping[str, Sequence[Tuple[str, str]]],
    ) -> Optional[Tuple[str, RecipeCollectionInput]]:
        if spec.source == PANEL_ASSEMBLY_FASTAS_SOURCE:
            assert subject.panel is not None
            raw_elements = expected_panel_fasta_sources(subject.panel)
            decompress = True
        elif spec.label in given_collections:
            raw_elements = list(given_collections[spec.label])
            decompress = False
        else:
            return None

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
        hdca = self._create_list_collection(history_id, spec.label, uploaded_elements)
        logger.info(
            "Created collection %s (%d elements) as %s",
            spec.label,
            len(element_digests),
            hdca["id"],
        )
        return hdca["id"], RecipeCollectionInput(elements=element_digests)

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
        prepared = _prepare_run_request(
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
        subject = prepared.subject
        bound = prepared.bound
        upstream_resolved = prepared.upstream_resolved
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
                uploaded = self._upload_dataset_input(
                    history_id, spec, bound, upstream_resolved, given_inputs
                )
                if uploaded is None:
                    omitted_inputs.append(spec.label)
                    continue
                dataset_id, digests[spec.label] = uploaded
                workflow_inputs[spec.label] = {"id": dataset_id, "src": "hda"}
            elif isinstance(spec, CollectionProducerInput):
                uploaded_col = self._upload_collection_input(
                    history_id, spec, subject, given_collections
                )
                if uploaded_col is None:
                    omitted_inputs.append(spec.label)
                    continue
                hdca_id, collection_digests[spec.label] = uploaded_col
                workflow_inputs[spec.label] = {"id": hdca_id, "src": "hdca"}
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

    # publish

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
