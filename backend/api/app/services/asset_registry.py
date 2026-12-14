"""The producer registry, and checking a bundle against its producer.

Producers are YAML files in app/data/assets/producers/, one per producer
version, named `<id>-v<version>.yml`. Each names a gxformat2 workflow under
app/data/assets/; loading checks that the workflow is there and declares the
inputs and outputs the producer relies on. Where manifests live, and reading
and writing them, is asset_store's.
"""

from pathlib import Path, PurePosixPath
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

import yaml
from pydantic import TypeAdapter, ValidationError

from app.models.assets import (
    ASSEMBLY_FASTA_DATATYPE,
    BOUND_SOURCES,
    BUNDLE_OUTPUT_SOURCE,
    COMPARED_GENE_MODEL_GTF_SOURCE,
    OPERATOR_SOURCE,
    PANEL_ASSEMBLY_FASTAS_SOURCE,
    PANEL_ID_SOURCE,
    PANEL_REFERENCE_LABEL_SOURCE,
    RO_CRATE_DATATYPE,
    RO_CRATE_FILENAME,
    RO_CRATE_ROLE,
    BundleFile,
    BundleManifest,
    CollectionProducerInput,
    DatasetProducerInput,
    PanelMemberLabel,
    PanelSubject,
    ParameterProducerInput,
    Producer,
    RecipeCollectionInput,
    RecipeInput,
    RecipeParameterValue,
    Subject,
    check_properties,
)
from app.services.asset_properties import EXTRACTORS
from app.services.catalog_data import assembly_fasta_url, assembly_hub_url

ASSETS_DIR = Path(__file__).resolve().parents[1] / "data" / "assets"
# Curated NCBI gene-model GTF filenames on UCSC GenArk hubs. Anything else
# (.augustus.gtf.gz, .xenoRefGene.gtf.gz, unknown suffixes) is refused as a
# liftover donor.
DONOR_GENE_MODEL_SUFFIXES = (".ncbiRefSeq.gtf.gz", ".ncbiGene.gtf.gz")
# Post-job action keys gxformat2 accepts on a step's `out:` mapping entries.
# Unknown keys (e.g. `filetype:` instead of `change_datatype:`) are silently
# ignored by gxformat2 on import, so we reject them when loading workflows.
GXFORMAT2_STEP_OUT_KEYS = frozenset(
    {
        "add_tags",
        "change_datatype",
        "delete_intermediate_datasets",
        "hide",
        "remove_tags",
        "rename",
        "set_columns",
    }
)


class RegistryError(ValueError):
    """A producer, its workflow or a manifest is invalid."""


class UnknownProducer(LookupError):
    """No producer is registered under that id and version."""


def yaml_problem(exc: yaml.YAMLError) -> str:
    """Summarize a PyYAML error with location only, never quoting raw input lines."""

    def at(text: Optional[str], mark: Optional[yaml.Mark]) -> Optional[str]:
        if not text or mark is None:
            return None
        return f"{text} at line {mark.line + 1}, column {mark.column + 1}"

    problem = at(getattr(exc, "problem", None), getattr(exc, "problem_mark", None))
    if problem is None:
        return "can't be parsed"
    # The context says where it started, e.g. an unclosed quote.
    context = at(getattr(exc, "context", None), getattr(exc, "context_mark", None))
    return f"{problem} ({context})" if context else problem


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate keys in any mapping."""


def _construct_unique_mapping(
    loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False
) -> Dict[Any, Any]:
    loader.flatten_mapping(node)
    mapping: Dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in mapping
        except TypeError as exc:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found unhashable key",
                key_node.start_mark,
            ) from exc
        if duplicate:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found duplicate key",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def safe_load_unique(text: str) -> Any:
    """Parse YAML safely while rejecting duplicate mapping keys."""
    return yaml.load(text, Loader=_UniqueKeySafeLoader)


def read_yaml(path: Path) -> Any:
    # UnicodeError too: it isn't a YAMLError, and the catalog only falls back
    # to empty on a RegistryError.
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except UnicodeError as exc:
        raise RegistryError(f"{path}: not UTF-8: {exc}") from exc
    except yaml.YAMLError as exc:
        raise RegistryError(f"{path}: not valid YAML: {exc}") from exc


def format_validation_error(exc: ValidationError) -> str:
    """Format a Pydantic ValidationError without rejected input values."""
    return "; ".join(
        f"{'.'.join(map(str, error['loc'])) or '<root>'}: {error['msg']}"
        for error in exc.errors(include_input=False, include_url=False)
    )


def _labels(section: Any, path: Path, name: str) -> Set[str]:
    """The labels a gxformat2 `inputs` or `outputs` section declares.

    gxformat2 allows a mapping keyed by label or a list of entries carrying
    `label` or `id`.
    """
    if section is None:
        return set()
    if isinstance(section, dict):
        labels = set()
        for key, entry in section.items():
            label = entry.get("label") if isinstance(entry, dict) else None
            labels.add(str(label or key))
        return labels
    if isinstance(section, list):
        labels = set()
        for entry in section:
            label = None
            if isinstance(entry, dict):
                label = entry.get("label") or entry.get("id")
            elif isinstance(entry, str):
                label = entry
            if not label:
                raise RegistryError(f"{path}: an entry in {name} has no label")
            labels.add(str(label))
        return labels
    raise RegistryError(f"{path}: {name} is neither a mapping nor a list")


def _check_steps(document: Dict[str, Any], path: Path) -> None:
    # Only this file's bytes are imported into Galaxy and hashed into the
    # workflow's tag, so a subworkflow in another file would be lost.
    # Also check step `out:` post-job action keys, which gxformat2 ignores on
    # typo instead of failing import.
    steps = document.get("steps") or {}
    step_iter = steps.values() if isinstance(steps, dict) else steps
    for step in step_iter:
        if not isinstance(step, dict):
            continue
        out = step.get("out")
        if isinstance(out, dict):
            for out_name, actions in out.items():
                if isinstance(actions, dict):
                    unknown = sorted(set(actions) - GXFORMAT2_STEP_OUT_KEYS)
                    if unknown:
                        raise RegistryError(
                            f"{path}: step output {out_name!r} has unknown "
                            f"gxformat2 action key(s) {', '.join(unknown)}"
                        )
        elif isinstance(out, list):
            for entry in out:
                if isinstance(entry, dict):
                    unknown = sorted(set(entry) - GXFORMAT2_STEP_OUT_KEYS - {"id"})
                    if unknown:
                        raise RegistryError(
                            f"{path}: step output {entry.get('id')!r} has unknown "
                            f"gxformat2 action key(s) {', '.join(unknown)}"
                        )
        run = step.get("run")
        if run is None:
            continue
        if not isinstance(run, dict):
            raise RegistryError(
                f"{path}: subworkflows must be written inline, not as run: {run!r}"
            )
        _check_steps(run, path)


def workflow_labels(path: Path) -> Tuple[Set[str], Set[str]]:
    """The input and output labels a gxformat2 workflow declares.

    Only top-level `inputs` and `outputs` count: in gxformat2 that's where
    workflow outputs are declared. Subworkflow steps are fine: run asks
    Galaxy for exact tool versions, which Galaxy checks through
    subworkflows, and the publisher waits on their jobs too.
    """
    document = read_yaml(path)
    if not isinstance(document, dict) or document.get("class") != "GalaxyWorkflow":
        raise RegistryError(f"{path}: not a gxformat2 workflow")
    _check_steps(document, path)
    return (
        _labels(document.get("inputs"), path, "inputs"),
        _labels(document.get("outputs"), path, "outputs"),
    )


def load_producer(path: Path, assets_dir: Path = ASSETS_DIR) -> Producer:
    """Load and check one producer file.

    A workflow may declare more inputs and outputs than the producer uses
    (optional inputs, unpublished outputs); every one the producer names must
    be declared.
    """
    try:
        producer = Producer.model_validate(read_yaml(path))
    except ValidationError as exc:
        raise RegistryError(f"{path}: {format_validation_error(exc)}") from exc
    expected_name = f"{producer.id}-v{producer.version}"
    if path.stem != expected_name:
        raise RegistryError(f"{path}: a producer file must be named {expected_name}")

    root = assets_dir.resolve()
    workflow = (root / producer.workflow.file).resolve()
    if not workflow.is_relative_to(root):
        raise RegistryError(f"{path}: the workflow file is outside {root}")
    if not workflow.is_file():
        raise RegistryError(f"{path}: workflow file {workflow} doesn't exist")

    inputs, outputs = workflow_labels(workflow)
    missing_inputs = sorted({i.label for i in producer.inputs} - inputs)
    if missing_inputs:
        raise RegistryError(
            f"{path}: the workflow has no input labelled {', '.join(missing_inputs)}"
        )
    missing_outputs = sorted({o.label for o in producer.outputs} - outputs)
    if missing_outputs:
        raise RegistryError(
            f"{path}: the workflow has no output labelled {', '.join(missing_outputs)}"
        )
    if producer.property_extractor is not None:
        extractor = EXTRACTORS.get(producer.property_extractor)
        if extractor is None:
            raise RegistryError(
                f"{path}: unknown property_extractor {producer.property_extractor!r}"
            )
        declared_roles = {o.role for o in producer.outputs}
        missing_roles = sorted(extractor.roles - declared_roles)
        if missing_roles:
            raise RegistryError(
                f"{path}: property_extractor {producer.property_extractor} requires "
                f"output roles {', '.join(missing_roles)}"
            )
    return producer


class ProducerRegistry:
    """Registered producers, by id and version."""

    def __init__(self, producers: Iterable[Producer]):
        self._producers: Dict[Tuple[str, int], Producer] = {}
        for producer in producers:
            key = (producer.id, producer.version)
            if key in self._producers:
                raise RegistryError(
                    f"producer {producer.id} v{producer.version} is registered twice"
                )
            self._producers[key] = producer

    @classmethod
    def load(cls, assets_dir: Path = ASSETS_DIR) -> "ProducerRegistry":
        """Load every producer in assets_dir/producers/."""
        paths = sorted((assets_dir / "producers").glob("*.yml"))
        return cls(load_producer(path, assets_dir) for path in paths)

    def get(self, producer_id: str, version: int) -> Producer:
        try:
            return self._producers[(producer_id, version)]
        except KeyError:
            raise UnknownProducer(
                f"no producer {producer_id} v{version} is registered"
            ) from None

    def producers(self) -> List[Producer]:
        return [self._producers[key] for key in sorted(self._producers)]


def is_valid_donor_gene_model_url(accession: str, url: str) -> bool:
    """Whether url is a curated NCBI UCSC GenArk GTF for accession.

    Donor annotations must live in the compared assembly's own hub genes/
    directory and match one of DONOR_GENE_MODEL_SUFFIXES (.ncbiRefSeq.gtf.gz
    or .ncbiGene.gtf.gz), rejecting ab initio AUGUSTUS and xenoRefGene tracks.
    """
    prefix = f"{assembly_hub_url(accession)}/genes/"
    if not url.startswith(prefix):
        return False
    remainder = url[len(prefix) :]
    if not remainder or "/" in remainder or "?" in remainder or "#" in remainder:
        return False
    if PurePosixPath(remainder).name != remainder:
        return False
    return remainder.endswith(DONOR_GENE_MODEL_SUFFIXES)


def _check_subject_compares(producer: Producer, subject: Subject) -> None:
    name = f"{producer.id} v{producer.version}"
    if producer.for_panel:
        if not subject.is_panel:
            raise RegistryError(
                f"{name} works on a comparative panel; name a panel subject"
            )
        return
    if subject.is_panel:
        raise RegistryError(
            f"{name} works on an assembly, not panel {subject.root_key}"
        )
    if producer.compares and subject.compared_to is None:
        raise RegistryError(
            f"{name} compares the assembly with another; name the other assembly"
        )
    if not producer.compares and subject.compared_to is not None:
        raise RegistryError(
            f"{name} doesn't compare assemblies, but the subject is compared_to "
            f"{subject.compared_to}"
        )


def _bound_accession(source: str, subject: Subject) -> Optional[str]:
    spec = BOUND_SOURCES.get(source)
    if spec is None or subject.is_panel:
        return None
    return subject.compared_to if spec.compares else subject.assembly


def genome_inputs(producer: Producer, subject: Subject) -> Dict[str, Tuple[str, str]]:
    """The producer's inputs that are genomes, by label, each with the
    accession it's the genome of and the URL Galaxy fetches it from: the
    subject's assembly for source assembly_fasta, and its compared_to for
    compared_assembly_fasta.

    Raises RegistryError unless the subject has a compared_to exactly when
    the producer compares two assemblies.
    """
    _check_subject_compares(producer, subject)
    genomes: Dict[str, Tuple[str, str]] = {}
    for spec in producer.inputs:
        bound_spec = BOUND_SOURCES.get(spec.source)
        if bound_spec is None or bound_spec.datatype != ASSEMBLY_FASTA_DATATYPE:
            continue
        accession = _bound_accession(spec.source, subject)
        if accession is not None:
            genomes[spec.label] = (accession, assembly_fasta_url(accession))
    return genomes


def bound_inputs(
    producer: Producer,
    subject: Subject,
    gene_models: Mapping[str, str],
) -> Dict[str, Tuple[str, str]]:
    """Every catalog-bound input of a producer: genomes plus any
    compared_gene_model_gtf input resolved from gene_models, the BRC
    catalog's geneModelUrl by accession.

    Raises RegistryError if a compared_gene_model_gtf input's accession has
    no curated donor GTF in gene_models.
    """
    _check_subject_compares(producer, subject)
    bound: Dict[str, Tuple[str, str]] = {}
    for spec in producer.inputs:
        if spec.source not in BOUND_SOURCES:
            continue
        accession = _bound_accession(spec.source, subject)
        if accession is None:
            raise RegistryError(
                f"{producer.id} v{producer.version} has a {spec.source} input, "
                "so the subject must name a compared_to assembly"
            )
        if spec.source == COMPARED_GENE_MODEL_GTF_SOURCE:
            url = gene_models.get(accession)
            if not url or url == "None":
                raise RegistryError(
                    f"{accession} has no geneModelUrl in the BRC catalog to use as "
                    f"donor annotation for input {spec.label}"
                )
            if not is_valid_donor_gene_model_url(accession, url):
                raise RegistryError(
                    f"{accession}'s geneModelUrl ({url}) can't be used as a donor "
                    f"annotation for input {spec.label}: must be a curated NCBI "
                    f"UCSC GenArk GTF ({', '.join(DONOR_GENE_MODEL_SUFFIXES)}) "
                    f"under {accession}'s hub"
                )
            bound[spec.label] = (accession, url)
        else:
            bound[spec.label] = (accession, assembly_fasta_url(accession))
    return bound


def _require_exact_labels(
    where: str, kind: str, actual: Iterable[str], expected: Iterable[str]
) -> None:
    actual_set = set(actual)
    expected_set = set(expected)
    if actual_set != expected_set:
        raise RegistryError(
            f"{where}: its {kind} are {sorted(actual_set)}, "
            f"but the producer's are {sorted(expected_set)}"
        )


def _require_panel(where: str, subject: Subject) -> PanelSubject:
    if subject.panel is None:
        raise RegistryError(f"{where}: requires a panel subject")
    return subject.panel


_PANEL_MEMBER_LABEL = TypeAdapter(PanelMemberLabel)


def expected_parameter_value(
    spec: ParameterProducerInput, subject: Subject
) -> RecipeParameterValue:
    """Resolve the scalar parameter value pinned or bound by spec for subject."""
    if spec.source == OPERATOR_SOURCE:
        assert spec.value is not None
        return spec.value
    panel = _require_panel(f"parameter {spec.label}", subject)
    if spec.source == PANEL_ID_SOURCE:
        return panel.panel_id
    if spec.source == PANEL_REFERENCE_LABEL_SOURCE:
        ref_label = panel.reference_label
        if ref_label is None:
            raise RegistryError(
                f"parameter {spec.label} requires panel reference_assembly on "
                f"{panel.panel_id}; edit the panel to define reference_assembly"
            )
        return ref_label
    raise RegistryError(f"unsupported parameter source {spec.source!r}")


def check_parameter_value(
    where: str,
    spec: ParameterProducerInput,
    subject: Subject,
    actual: Any,
) -> RecipeParameterValue:
    """Verify actual matches spec's expected value with strict type equality."""
    expected = expected_parameter_value(spec, subject)
    if type(actual) is not type(expected) or actual != expected:
        reason = "the producer pins" if spec.source == OPERATOR_SOURCE else "expected"
        raise RegistryError(
            f"{where}: parameter {spec.label} is {actual!r}, {reason} {expected!r}"
        )
    return expected


def expected_panel_fasta_sources(panel: PanelSubject) -> List[Tuple[str, str]]:
    """Ordered (member label, genome FASTA URL) pairs for a panel subject."""
    return [
        (member.label, assembly_fasta_url(member.accession)) for member in panel.members
    ]


def check_collection_identifiers(
    where: str,
    spec: CollectionProducerInput,
    identifiers: Sequence[str],
    subject: Subject,
) -> None:
    """Validate collection element labels against PanelMemberLabel, uniqueness,
    and spec.match_panel_members."""
    if not identifiers:
        raise RegistryError(f"{where}: a collection must contain at least one element")
    seen = set()
    for ident in identifiers:
        try:
            _PANEL_MEMBER_LABEL.validate_python(ident)
        except ValidationError:
            raise RegistryError(
                f"{where}: invalid collection element identifier {ident!r}"
            ) from None
        if ident in seen:
            raise RegistryError(
                f"{where}: duplicate collection element identifier {ident!r}"
            )
        seen.add(ident)
    if spec.match_panel_members != "none":
        panel = _require_panel(where, subject)
        member_labels = [m.label for m in panel.members]
        if spec.match_panel_members == "exact" and list(identifiers) != member_labels:
            raise RegistryError(
                f"{where}: element identifiers {list(identifiers)} must match "
                f"panel members {member_labels} in order"
            )
        if spec.match_panel_members == "subset":
            unknown = sorted(set(identifiers) - set(member_labels))
            if unknown:
                raise RegistryError(
                    f"{where}: element identifier(s) not in panel "
                    f"{panel.panel_id}: {', '.join(unknown)}"
                )


def upstream_role_file(
    upstream: BundleManifest, role: Optional[str]
) -> Optional[BundleFile]:
    """The published file on upstream matching role, or None if missing."""
    if role is None:
        return None
    return next((f for f in upstream.files if f.role == role), None)


def matches_upstream_digest(file: BundleFile, recorded: RecipeInput) -> bool:
    """Whether a published upstream file matches a recorded input's sha256 and size."""
    return (file.sha256, file.size) == (recorded.sha256, recorded.size)


def _check_recipe_datasets(
    where: str,
    subject: Subject,
    specs: Mapping[str, DatasetProducerInput],
    recorded_inputs: Mapping[str, RecipeInput],
    omitted: Set[str],
) -> None:
    for label, spec in specs.items():
        if label in omitted:
            continue
        recorded = recorded_inputs[label]
        if spec.source in BOUND_SOURCES:
            accession = _bound_accession(spec.source, subject)
            if accession is None:
                raise RegistryError(
                    f"{where}: input {label} requires subject.compared_to"
                )
            source = recorded.source
            if spec.source == COMPARED_GENE_MODEL_GTF_SOURCE:
                if not is_valid_donor_gene_model_url(accession, source):
                    raise RegistryError(
                        f"{where}: input {label} is from {source}, which isn't a "
                        f"curated NCBI UCSC GenArk GTF for {accession}"
                    )
            else:
                expected_source = assembly_fasta_url(accession)
                if source != expected_source:
                    raise RegistryError(
                        f"{where}: input {label} is from {source}, but "
                        f"{accession}'s genome is {expected_source}"
                    )
        elif spec.source == BUNDLE_OUTPUT_SOURCE:
            if recorded.upstream_bundle_id is None:
                raise RegistryError(
                    f"{where}: input {label} is a bundle_output and must record "
                    "upstream_bundle_id"
                )
        elif recorded.upstream_bundle_id is not None:
            raise RegistryError(
                f"{where}: input {label} records upstream_bundle_id, "
                f"but its source is {spec.source!r}"
            )


def _check_recipe_collections(
    where: str,
    subject: Subject,
    specs: Mapping[str, CollectionProducerInput],
    recorded_collections: Mapping[str, RecipeCollectionInput],
    omitted: Set[str],
) -> None:
    for label, spec in specs.items():
        if label in omitted:
            continue
        col = recorded_collections[label]
        if col.collection_type != spec.collection_type:
            raise RegistryError(
                f"{where}: collection {label} has type {col.collection_type!r}, "
                f"expected {spec.collection_type!r}"
            )
        check_collection_identifiers(
            f"{where}: collection {label}",
            spec,
            [el.identifier for el in col.elements],
            subject,
        )
        if spec.source == PANEL_ASSEMBLY_FASTAS_SOURCE:
            panel = _require_panel(where, subject)
            expected = expected_panel_fasta_sources(panel)
            if len(col.elements) != len(expected):
                raise RegistryError(
                    f"{where}: collection {label} has {len(col.elements)} "
                    f"element(s), but panel {panel.panel_id} has {len(expected)}"
                )
            for element, (expected_label, expected_url) in zip(
                col.elements, expected, strict=True
            ):
                if (
                    element.identifier != expected_label
                    or element.source != expected_url
                ):
                    raise RegistryError(
                        f"{where}: collection {label} element {element.identifier!r} "
                        f"({element.source}) doesn't match panel member "
                        f"{expected_label!r} ({expected_url})"
                    )


def _check_recipe_parameters(
    where: str,
    subject: Subject,
    specs: Mapping[str, ParameterProducerInput],
    recorded_params: Mapping[str, RecipeParameterValue],
) -> None:
    for label, spec in specs.items():
        check_parameter_value(where, spec, subject, recorded_params[label])


def check_bundle(manifest: BundleManifest, producer: Producer) -> None:
    """Check a manifest publishes exactly what its producer declares.

    The manifest model checks the manifest is consistent with itself; this
    checks it against the producer: the same inputs, and for every output
    the same role, filename, datatype and index, and a compared assembly
    exactly when the producer compares two. A genome input must be recorded
    as fetched from the URL its accession names, and a donor GTF input from a
    non-AUGUSTUS GTF on the compared assembly's UCSC hub, so a subject edited
    to name another assembly doesn't load. Declared properties are checked
    against the producer's property specs. Its RO-Crate is published under
    the reserved role and filename every bundle's crate has.
    """
    where = f"bundle {manifest.bundle_id}"
    if (manifest.producer.id, manifest.producer.version) != (
        producer.id,
        producer.version,
    ):
        raise RegistryError(f"{where}: made by a different producer")
    try:
        _check_subject_compares(producer, manifest.subject)
    except RegistryError as exc:
        raise RegistryError(f"{where}: {exc}") from None

    dataset_specs = producer.dataset_inputs
    collection_specs = producer.collection_inputs
    param_specs = producer.parameter_inputs
    optional_labels = producer.optional_input_labels

    omitted = set(manifest.recipe.omitted_inputs)
    bad_omitted = sorted(omitted - optional_labels)
    if bad_omitted:
        raise RegistryError(
            f"{where}: omitted_inputs names non-optional or unknown input(s) "
            f"{', '.join(bad_omitted)}"
        )

    _require_exact_labels(
        where, "inputs", manifest.recipe.inputs, set(dataset_specs) - omitted
    )
    _require_exact_labels(
        where,
        "collections",
        manifest.recipe.collections,
        set(collection_specs) - omitted,
    )
    _require_exact_labels(where, "parameters", manifest.recipe.parameters, param_specs)

    _check_recipe_datasets(
        where, manifest.subject, dataset_specs, manifest.recipe.inputs, omitted
    )
    _check_recipe_collections(
        where,
        manifest.subject,
        collection_specs,
        manifest.recipe.collections,
        omitted,
    )
    _check_recipe_parameters(
        where, manifest.subject, param_specs, manifest.recipe.parameters
    )

    files = {f.role: f for f in manifest.files}
    _require_exact_labels(where, "roles", files, (o.role for o in producer.outputs))
    for output in producer.outputs:
        file = files[output.role]
        if (file.filename, file.datatype) != (output.filename, output.datatype):
            raise RegistryError(
                f"{where}: {output.role} is {file.filename} ({file.datatype}), "
                f"but the producer publishes {output.filename} ({output.datatype})"
            )
        expected_index = output.index.filename if output.index else None
        index = file.index.filename if file.index else None
        if index != expected_index:
            raise RegistryError(
                f"{where}: {output.role}'s index is {index}, "
                f"but the producer's is {expected_index}"
            )
    try:
        check_properties(manifest.properties, producer)
    except ValueError as exc:
        raise RegistryError(f"{where}: {exc}") from None
    crate = manifest.ro_crate
    expected_crate = (RO_CRATE_ROLE, RO_CRATE_FILENAME, RO_CRATE_DATATYPE)
    if (crate.role, crate.filename, crate.datatype) != expected_crate:
        raise RegistryError(
            f"{where}: its RO-Crate is {crate.role} {crate.filename} "
            f"({crate.datatype}), but every bundle publishes it as "
            f"{RO_CRATE_ROLE} {RO_CRATE_FILENAME} ({RO_CRATE_DATATYPE})"
        )
    if crate.index is not None:
        raise RegistryError(f"{where}: its RO-Crate has an index")
