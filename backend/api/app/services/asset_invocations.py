"""Galaxy invocation polling, output-collection completion checks, and
invocation-recipe verification for `AssetPublisher`."""

import logging
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Tuple,
    TypeVar,
)

from app.models.assets import (
    BUNDLE_OUTPUT_SOURCE,
    PANEL_ASSEMBLY_FASTAS_SOURCE,
    BundleFile,
    BundleManifest,
    CollectionElementDigest,
    CollectionProducerInput,
    DatasetProducerInput,
    ParameterProducerInput,
    Producer,
    Recipe,
    RecipeCollectionInput,
    RecipeInput,
    RecipeParameterValue,
    Subject,
    recipe_hash,
)
from app.models.galaxy import TERMINAL_JOB_STATES
from app.services.asset_galaxy import GalaxyClient
from app.services.asset_publish_requests import (
    _GALAXY_PARAMETER_TYPE,
    _STEP_TYPE_FOR_KIND,
    FAILED_INVOCATION_STATES,
    FAILED_JOB_STATES,
    IN_PROGRESS_DATASET_STATES,
    OK_JOB_STATES,
    SCHEDULED_INVOCATION_STATES,
    InputError,
    InvocationFailed,
    OutputMismatch,
    _bound_of,
    _check_collection_identifiers,
    _check_invocation_input_dataset,
    _check_upstream_bundle_overrides,
    _element_kind_and_object,
    _primary_sources,
    _select_override_candidate,
    _shown,
    _upstream_candidates,
    _upstream_dataset_url,
    workflow_tag,
)
from app.services.asset_registry import (
    RegistryError,
    bound_inputs,
    check_parameter_value,
    expected_panel_fasta_sources,
    matches_upstream_digest,
    upstream_role_file,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")


class _AssetInvocationMixin:
    """Invocation waiting, HDCA traversal, and recipe verification methods
    mixed into `AssetPublisher`."""

    if TYPE_CHECKING:
        client: GalaxyClient
        gene_models: Mapping[str, str]
        bundles_dir: Path
        assets_dir: Path
        invocation_timeout: float

        def _poll(
            self, check: Callable[[], Optional[T]], timeout: float, what: str
        ) -> T: ...

        def _dataset(self, dataset_id: str) -> Dict[str, Any]: ...

        def _recipe_input(
            self, label: str, dataset: Mapping[str, Any]
        ) -> RecipeInput: ...

        def _account(self) -> str: ...

        def _unedited(self, stored_workflow_id: str) -> bool: ...

        def _jobs_page_size(self) -> int: ...

        def _collection_page_size(self) -> int: ...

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
            self._jobs_page_size(),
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
            self._collection_page_size(),
        )

    def _collection_elements(
        self, hdca_id: str, collection: Mapping[str, Any], *, is_root: bool = True
    ) -> List[Dict[str, Any]]:
        """Prefer paginated /contents/{parent_id} so large collections aren't
        truncated, falling back to inline elements when collection id is absent."""
        parent_id = (
            collection.get("collection_id")
            if is_root
            else (collection.get("collection_id") or collection.get("id"))
        )
        if parent_id:
            return self._collection_contents(hdca_id, str(parent_id))
        return list(collection.get("elements") or [])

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

        elements = self._collection_elements(hdca_id, collection, is_root=is_root)
        leaves: List[Tuple[str, str]] = []
        for elem in elements:
            elem_type, obj = _element_kind_and_object(elem)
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

    # invocation verification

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
        elements = self._collection_elements(hdca_id, collection)
        if not elements:
            raise InputError(
                f"input {spec.label} ({hdca_id}) of invocation {invocation_id} is empty"
            )

        parsed: List[Tuple[str, Mapping[str, Any], CollectionElementDigest]] = []
        for elem in elements:
            elem_type, obj = _element_kind_and_object(elem)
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
            expected = expected_panel_fasta_sources(subject.panel)
            if len(parsed) != len(expected):
                raise InputError(
                    f"input {spec.label} ({hdca_id}) has {len(parsed)} element(s), "
                    f"but panel {subject.panel.panel_id} has {len(expected)}"
                )
            for (ident, elem_dataset, _), (expected_label, expected_url) in zip(
                parsed, expected, strict=True
            ):
                sources = _primary_sources(elem_dataset)
                if ident != expected_label or sources != [expected_url]:
                    raise InputError(
                        f"input {spec.label} ({hdca_id}) element {ident!r} "
                        f"should be {expected_label!r} fetched from {expected_url}, "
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
        candidates = _upstream_candidates(spec, subject, self.bundles_dir)

        digest_matches: List[Tuple[BundleManifest, BundleFile]] = []
        for candidate in reversed(candidates):
            matched_file = upstream_role_file(candidate, spec.upstream_role)
            if matched_file is not None and matches_upstream_digest(
                matched_file, recorded
            ):
                digest_matches.append((candidate, matched_file))

        url_matched = [
            candidate
            for candidate, matched_file in digest_matches
            if _upstream_dataset_url(candidate, matched_file) == recorded.source
        ]

        override_id = (upstream_bundles or {}).get(spec.label)
        if override_id is not None:
            _select_override_candidate(spec, subject, candidates, override_id)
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

    def _verify_invocation_parameters(
        self,
        producer: Producer,
        subject: Subject,
        invocation: Mapping[str, Any],
        param_specs: Mapping[str, ParameterProducerInput],
    ) -> Dict[str, RecipeParameterValue]:
        raw_parameters = invocation.get("input_step_parameters") or {}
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
            if not param_specs:
                raise InputError(
                    f"invocation {invocation['id']} was given input parameters "
                    f"{', '.join(sorted(actual_params))}; "
                    f"{producer.id} v{producer.version} takes none"
                )
            raise InputError(
                f"invocation {invocation['id']} has input parameters "
                f"{', '.join(sorted(actual_params))}, but "
                f"{producer.id} v{producer.version} declares "
                f"{', '.join(sorted(param_specs))}"
            )

        recorded_params: Dict[str, RecipeParameterValue] = {}
        for label, param_spec in param_specs.items():
            try:
                recorded_params[label] = check_parameter_value(
                    f"invocation {invocation['id']}",
                    param_spec,
                    subject,
                    actual_params[label],
                )
            except RegistryError as exc:
                raise InputError(str(exc)) from None
        return recorded_params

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
        dataset_specs = producer.dataset_inputs
        collection_specs = producer.collection_inputs
        param_specs = producer.parameter_inputs
        overrides = dict(upstream_bundles or {})
        bundle_output_labels = producer.bundle_output_inputs
        _check_upstream_bundle_overrides(producer, bundle_output_labels, overrides)

        entries = list((invocation.get("inputs") or {}).values())
        refs = {entry.get("label"): entry for entry in entries}
        all_data_labels = set(dataset_specs) | set(collection_specs)
        optional_labels = producer.optional_input_labels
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

        recorded_params = self._verify_invocation_parameters(
            producer, subject, invocation, param_specs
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
