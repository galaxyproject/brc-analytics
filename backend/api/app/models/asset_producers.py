"""Producer registry models: pinned workflows, discriminated input specs,
outputs, and bundle property schema checks."""

from dataclasses import dataclass
from typing import (
    Annotated,
    Any,
    Dict,
    Iterable,
    List,
    Literal,
    Mapping,
    Optional,
    Set,
    Union,
)

from pydantic import AfterValidator, Discriminator, Field, Tag, model_validator

from app.models.asset_primitives import (
    MAX_BUNDLE_PROPERTIES,
    Datatype,
    Filename,
    Label,
    MetadataName,
    ProducerParameterType,
    ProducerProperty,
    PropertyValue,
    RecipeParameterValue,
    Slug,
    Version,
    _check_workflow_file,
    _parameter_type_name,
    _Record,
    _require_unique,
    validate_property_value,
)

# What every bundle's RO-Crate is published as, beside its outputs.
RO_CRATE_ROLE = "ro-crate"
RO_CRATE_FILENAME = "ro-crate.zip"
RO_CRATE_DATATYPE = "zip"


class ProducerWorkflow(_Record):
    # Relative to app/data/assets/.
    file: Annotated[str, AfterValidator(_check_workflow_file)]


# Where a producer input comes from: given by whoever runs the producer, or
# bound to the assembly / compared assembly / panel via the catalog.
OPERATOR_SOURCE: Literal["operator"] = "operator"
ASSEMBLY_FASTA_SOURCE: Literal["assembly_fasta"] = "assembly_fasta"
COMPARED_ASSEMBLY_FASTA_SOURCE: Literal["compared_assembly_fasta"] = (
    "compared_assembly_fasta"
)
COMPARED_GENE_MODEL_GTF_SOURCE: Literal["compared_gene_model_gtf"] = (
    "compared_gene_model_gtf"
)
PANEL_ASSEMBLY_FASTAS_SOURCE: Literal["panel_assembly_fastas"] = "panel_assembly_fastas"
BUNDLE_OUTPUT_SOURCE: Literal["bundle_output"] = "bundle_output"
PANEL_ID_SOURCE: Literal["panel_id"] = "panel_id"
PANEL_REFERENCE_LABEL_SOURCE: Literal["panel_reference_label"] = "panel_reference_label"
PANEL_ONLY_SOURCES = frozenset(
    {
        PANEL_ASSEMBLY_FASTAS_SOURCE,
        PANEL_ID_SOURCE,
        PANEL_REFERENCE_LABEL_SOURCE,
    }
)
# What a bound genome or gene-model input is stored as. The hub serves gzip;
# the publisher has Galaxy decompress it, since tools take plain FASTA/GTF and
# an implicit conversion would run a job the workflow doesn't pin.
ASSEMBLY_FASTA_DATATYPE = "fasta"
GENE_MODEL_GTF_DATATYPE = "gtf"

ProducerInputKind = Literal["dataset", "collection", "parameter"]
DatasetInputSource = Literal[
    "operator",
    "assembly_fasta",
    "compared_assembly_fasta",
    "compared_gene_model_gtf",
    "bundle_output",
]
CollectionInputSource = Literal["operator", "panel_assembly_fastas"]
ParameterInputSource = Literal["operator", "panel_id", "panel_reference_label"]
ProducerInputSource = Union[
    DatasetInputSource, CollectionInputSource, ParameterInputSource
]
MatchPanelMembers = Literal["none", "exact", "subset"]


@dataclass(frozen=True)
class BoundSourceSpec:
    """Properties of one catalog-bound producer input source."""

    compares: bool
    datatype: str
    noun: str


BOUND_SOURCES: Dict[str, BoundSourceSpec] = {
    ASSEMBLY_FASTA_SOURCE: BoundSourceSpec(
        compares=False,
        datatype=ASSEMBLY_FASTA_DATATYPE,
        noun="genome",
    ),
    COMPARED_ASSEMBLY_FASTA_SOURCE: BoundSourceSpec(
        compares=True,
        datatype=ASSEMBLY_FASTA_DATATYPE,
        noun="genome, the assembly compared with",
    ),
    COMPARED_GENE_MODEL_GTF_SOURCE: BoundSourceSpec(
        compares=True,
        datatype=GENE_MODEL_GTF_DATATYPE,
        noun="donor gene model",
    ),
}


class DatasetProducerInput(_Record):
    """A single-dataset workflow input the publisher must supply."""

    kind: Literal["dataset"] = "dataset"
    label: Label
    datatype: Datatype
    source: DatasetInputSource = OPERATOR_SOURCE
    optional: bool = False
    upstream_producer: Optional[Slug] = None
    upstream_role: Optional[Slug] = None

    @model_validator(mode="after")
    def _validate_source(self) -> "DatasetProducerInput":
        where = f"input {self.label}"
        if self.source == BUNDLE_OUTPUT_SOURCE:
            if self.upstream_producer is None or self.upstream_role is None:
                raise ValueError(
                    f"{where}: bundle_output requires upstream_producer and "
                    "upstream_role"
                )
        elif self.upstream_producer is not None or self.upstream_role is not None:
            raise ValueError(
                f"{where}: upstream_producer/upstream_role require source bundle_output"
            )
        spec = BOUND_SOURCES.get(self.source)
        if spec is not None and self.datatype != spec.datatype:
            article = "an" if self.source[0] in "aeiou" else "a"
            raise ValueError(
                f"{where}: {article} {self.source} input is "
                f"{spec.datatype}, not {self.datatype}"
            )
        return self


class CollectionProducerInput(_Record):
    """A dataset-collection workflow input the publisher must supply."""

    kind: Literal["collection"] = "collection"
    label: Label
    datatype: Datatype
    source: CollectionInputSource = OPERATOR_SOURCE
    optional: bool = False
    collection_type: Literal["list"] = "list"
    match_panel_members: MatchPanelMembers = "none"

    @model_validator(mode="after")
    def _validate_source(self) -> "CollectionProducerInput":
        where = f"input {self.label}"
        if self.source == PANEL_ASSEMBLY_FASTAS_SOURCE:
            if self.datatype != ASSEMBLY_FASTA_DATATYPE:
                raise ValueError(
                    f"{where}: a {self.source} input is "
                    f"{ASSEMBLY_FASTA_DATATYPE}, not {self.datatype}"
                )
            if self.optional:
                raise ValueError(f"{where}: a {self.source} input cannot be optional")
            if self.match_panel_members != "none":
                raise ValueError(
                    f"{where}: a {self.source} input cannot set match_panel_members"
                )
        return self


class ParameterProducerInput(_Record):
    """A scalar workflow parameter input (fixed or bound to panel metadata)."""

    kind: Literal["parameter"] = "parameter"
    label: Label
    source: ParameterInputSource = OPERATOR_SOURCE
    param_type: ProducerParameterType
    value: Optional[RecipeParameterValue] = None

    @model_validator(mode="after")
    def _validate_source(self) -> "ParameterProducerInput":
        where = f"input {self.label}"
        if self.source == OPERATOR_SOURCE:
            if self.value is None:
                raise ValueError(f"{where}: a fixed parameter input requires a value")
            actual = _parameter_type_name(self.value, where)
            if actual != self.param_type:
                raise ValueError(
                    f"{where}: value must be {self.param_type}, not {actual}"
                )
        else:
            if self.param_type != "string":
                raise ValueError(f"{where}: {self.source} requires param_type 'string'")
            if self.value is not None:
                raise ValueError(
                    f"{where}: {self.source} cannot also set a fixed value"
                )
        return self


def _producer_input_kind(value: Any) -> Optional[str]:
    # Legacy producer YAMLs omit `kind` for single-dataset inputs.
    if isinstance(value, Mapping):
        kind = value.get("kind", "dataset")
        return kind if isinstance(kind, str) else None
    kind = getattr(value, "kind", None)
    return kind if isinstance(kind, str) else None


ProducerInput = Annotated[
    Union[
        Annotated[DatasetProducerInput, Tag("dataset")],
        Annotated[CollectionProducerInput, Tag("collection")],
        Annotated[ParameterProducerInput, Tag("parameter")],
    ],
    Discriminator(_producer_input_kind),
]


class ProducerOutputIndex(_Record):
    """An output's index, published from one of the dataset's metadata files."""

    metadata_file: MetadataName
    filename: Filename


class ProducerOutput(_Record):
    """A workflow output and the role and filename it's published under."""

    label: Label
    role: Slug
    filename: Filename
    datatype: Datatype
    index: Optional[ProducerOutputIndex] = None


def _output_filenames(outputs: Iterable[ProducerOutput]) -> Iterable[str]:
    for output in outputs:
        yield output.filename
        if output.index is not None:
            yield output.index.filename


class Producer(_Record):
    """One version of a producer, as registered in app/data/assets/producers/."""

    id: Slug
    # Bumped whenever the workflow, its tools or its parameters change.
    version: Version
    title: Annotated[str, Field(min_length=1)]
    scope: Literal["assembly", "panel"] = "assembly"
    workflow: ProducerWorkflow
    inputs: Annotated[List[ProducerInput], Field(min_length=1)]
    outputs: Annotated[List[ProducerOutput], Field(min_length=1)]
    properties: List[ProducerProperty] = Field(default_factory=list)
    property_extractor: Optional[Slug] = None

    @model_validator(mode="after")
    def _unique(self) -> "Producer":
        _require_unique("input labels", (i.label for i in self.inputs))
        _require_unique("output labels", (o.label for o in self.outputs))
        _require_unique("roles", (o.role for o in self.outputs))
        _require_unique("filenames", _output_filenames(self.outputs))
        _require_unique("property names", (p.name for p in self.properties))
        if len(self.properties) > MAX_BUNDLE_PROPERTIES:
            raise ValueError(
                f"a producer may declare at most {MAX_BUNDLE_PROPERTIES} properties"
            )
        if self.property_extractor is not None and not self.properties:
            raise ValueError(
                "property_extractor requires at least one declared property"
            )
        if self.properties and self.property_extractor is None:
            raise ValueError("declared properties require a property_extractor")
        # Caught here rather than an hour into a publish, when the manifest
        # adds the crate and finds the clash.
        if any(o.role == RO_CRATE_ROLE for o in self.outputs):
            raise ValueError(f"role {RO_CRATE_ROLE} is reserved for the RO-Crate")
        if RO_CRATE_FILENAME in _output_filenames(self.outputs):
            raise ValueError(
                f"filename {RO_CRATE_FILENAME} is reserved for the RO-Crate"
            )
        if not any(
            isinstance(i, (DatasetProducerInput, CollectionProducerInput))
            for i in self.inputs
        ):
            raise ValueError(
                "a producer must declare at least one dataset or collection input"
            )
        if self.for_panel:
            for inp in self.inputs:
                if inp.source in BOUND_SOURCES:
                    raise ValueError(
                        f"panel producer input {inp.label} cannot use assembly "
                        f"source {inp.source!r}"
                    )
        else:
            for inp in self.inputs:
                if (
                    inp.source in PANEL_ONLY_SOURCES
                    or inp.source == BUNDLE_OUTPUT_SOURCE
                    or (
                        isinstance(inp, CollectionProducerInput)
                        and inp.match_panel_members != "none"
                    )
                ):
                    raise ValueError(
                        f"assembly producer input {inp.label} cannot use panel "
                        f"binding {inp.source!r}"
                    )
        return self

    @property
    def for_panel(self) -> bool:
        """Whether the producer targets a curated comparative panel."""
        return self.scope == "panel"

    @property
    def compares(self) -> bool:
        """Whether the producer compares or pairs its assembly with another:
        it has an input bound to the compared assembly."""
        return any(
            spec.compares
            for i in self.inputs
            if (spec := BOUND_SOURCES.get(i.source)) is not None
        )

    @property
    def dataset_inputs(self) -> Dict[str, DatasetProducerInput]:
        return {i.label: i for i in self.inputs if isinstance(i, DatasetProducerInput)}

    @property
    def collection_inputs(self) -> Dict[str, CollectionProducerInput]:
        return {
            i.label: i for i in self.inputs if isinstance(i, CollectionProducerInput)
        }

    @property
    def parameter_inputs(self) -> Dict[str, ParameterProducerInput]:
        return {
            i.label: i for i in self.inputs if isinstance(i, ParameterProducerInput)
        }

    @property
    def optional_input_labels(self) -> Set[str]:
        return {
            i.label
            for i in self.inputs
            if isinstance(i, (DatasetProducerInput, CollectionProducerInput))
            and i.optional
        }

    @property
    def bundle_output_inputs(self) -> Dict[str, DatasetProducerInput]:
        return {
            label: spec
            for label, spec in self.dataset_inputs.items()
            if spec.source == BUNDLE_OUTPUT_SOURCE
        }


def check_properties(
    properties: Optional[Mapping[str, PropertyValue]],
    producer: Producer,
) -> None:
    """Check a bundle's properties match its producer's declared schema."""
    if not producer.properties:
        if properties is not None:
            raise ValueError("has properties, but the producer declares none")
        return
    if properties is None:
        raise ValueError("is missing properties declared by the producer")
    specs = {p.name: p for p in producer.properties}
    if set(properties) != set(specs):
        raise ValueError(
            f"its properties are {sorted(properties)}, "
            f"but the producer's are {sorted(specs)}"
        )
    for name, spec in specs.items():
        validate_property_value(name, properties[name], spec)
