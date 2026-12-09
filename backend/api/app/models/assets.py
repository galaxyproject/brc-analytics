"""The Galaxy asset catalog's records: producer registry entries and bundle
manifests.

A producer is a pinned Galaxy workflow whose labelled outputs are published
as files under fixed roles and filenames. A bundle is one run of a producer
for one assembly; its manifest records the run's inputs, where in Galaxy it
ran, and every published file's URL, size and sha256.
"""

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import (
    Annotated,
    Any,
    Dict,
    Iterable,
    Iterator,
    List,
    Literal,
    Mapping,
    Optional,
    Union,
)

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    StrictBool,
    StrictInt,
    StrictStr,
    model_serializer,
    model_validator,
)

# [0-9], not \d, which also matches non-ASCII digits.
ACCESSION_PATTERN = r"^GC[AF]_[0-9]{9}\.[0-9]+$"

Accession = Annotated[str, Field(pattern=ACCESSION_PATTERN)]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
# Producer ids and roles.
Slug = Annotated[str, Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)]
# Panel member identifiers (Galaxy HDCA element identifiers and ortholog columns).
PanelMemberLabel = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$", max_length=64)
]
PanelRank = Literal["species", "genus", "clade", "custom"]
TaxonId = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,11}$")]
# Galaxy datatype extensions, e.g. fastqsanger.gz.
Datatype = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]
# Galaxy metadata element names, e.g. bam_index.
MetadataName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]
# Workflow input and output labels, as written in the workflow.
Label = Annotated[str, Field(min_length=1, max_length=255)]
# Galaxy encodes ids in 16-character blocks: 16 or 32 characters in practice.
GalaxyId = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{16})+$")]
# Kept a string rather than HttpUrl, which would rewrite it (e.g. add a
# trailing slash) and so change the manifest on a round trip. No "@" (or
# backslash) before the path: a URL carrying user:password would publish the
# password, and would let a client authenticate where anyone else can't.
Url = Annotated[str, Field(pattern=r"^https?://[^\s/?#@\\]+(?:[/?#]\S*)?$")]
Size = Annotated[StrictInt, Field(ge=0)]
Version = Annotated[StrictInt, Field(gt=0)]


def _check_filename(name: str) -> str:
    # The charset alone admits "a..b"; ".." is rejected outright so no
    # filename can read as a path step wherever it's joined into a URL.
    if ".." in name:
        raise ValueError("a filename may not contain '..'")
    return name


# Filenames become the last segment of the stable file URL, so only
# characters that need no escaping, and no leading dot.
Filename = Annotated[
    str,
    Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$", max_length=128),
    AfterValidator(_check_filename),
]


def _check_workflow_file(path: str) -> str:
    parts = PurePosixPath(path)
    if parts.is_absolute() or ".." in parts.parts or "\\" in path:
        raise ValueError("the workflow file must be a relative path inside assets/")
    return path


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _duplicates(values: Iterable[str]) -> List[str]:
    seen = set()
    duplicates = []
    for value in values:
        if value in seen and value not in duplicates:
            duplicates.append(value)
        seen.add(value)
    return duplicates


def _require_unique(kind: str, values: Iterable[str]) -> None:
    duplicates = _duplicates(values)
    if duplicates:
        raise ValueError(f"duplicate {kind}: {', '.join(duplicates)}")


# Producer registry

# What every bundle's RO-Crate is published as, beside its outputs.
RO_CRATE_ROLE = "ro-crate"
RO_CRATE_FILENAME = "ro-crate.zip"
RO_CRATE_DATATYPE = "zip"


class ProducerWorkflow(_Record):
    # Relative to app/data/assets/.
    file: Annotated[str, AfterValidator(_check_workflow_file)]


# Where a producer input comes from: given by whoever runs the producer, or
# bound to the assembly / compared assembly / panel via the catalog.
OPERATOR_SOURCE = "operator"
ASSEMBLY_FASTA_SOURCE = "assembly_fasta"
COMPARED_ASSEMBLY_FASTA_SOURCE = "compared_assembly_fasta"
COMPARED_GENE_MODEL_GTF_SOURCE = "compared_gene_model_gtf"
PANEL_ASSEMBLY_FASTAS_SOURCE = "panel_assembly_fastas"
BUNDLE_OUTPUT_SOURCE = "bundle_output"
PANEL_ID_SOURCE = "panel_id"
PANEL_REFERENCE_LABEL_SOURCE = "panel_reference_label"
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
ProducerParameterType = Literal["string", "integer", "boolean"]
ProducerInputSource = Literal[
    "operator",
    "assembly_fasta",
    "compared_assembly_fasta",
    "compared_gene_model_gtf",
    "panel_assembly_fastas",
    "bundle_output",
    "panel_id",
    "panel_reference_label",
]
MatchPanelMembers = Literal["none", "exact", "subset"]
# Strict workflow parameter scalar: bool, int (not bool), or str.
RecipeParameterValue = Union[StrictBool, StrictInt, StrictStr]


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

# Structured scalar properties carried on a bundle manifest and mirrored as
# Schema.org PropertyValue entities in its Workflow Run RO-Crate.
PropertyName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]
PropertyType = Literal["string", "integer", "number", "boolean", "string_list"]
PropertyValue = Union[bool, int, float, str, List[str]]

MAX_BUNDLE_PROPERTIES = 32
MAX_BUNDLE_PROPERTIES_BYTES = 4096
MAX_PROPERTY_LIST_ITEMS = 32
MAX_PROPERTY_STRING_LEN = 256
_HTML_FORBIDDEN = frozenset({"<", ">", "&"})


def _check_clean_string(value: str, where: str) -> None:
    if len(value) > MAX_PROPERTY_STRING_LEN:
        raise ValueError(f"{where} exceeds {MAX_PROPERTY_STRING_LEN} characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"{where} contains control characters")
    if any(c in _HTML_FORBIDDEN for c in value):
        raise ValueError(f"{where} may not contain HTML characters (<, >, &)")


def validate_property_value(
    name: str, value: PropertyValue, spec: Optional["ProducerProperty"] = None
) -> None:
    """Validate one bundle property value against general bounds and, when
    given, its producer's property spec."""
    where = f"property {name}"
    if isinstance(value, bool):
        actual_type = "boolean"
    elif isinstance(value, int):
        actual_type = "integer"
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{where} must be a finite number")
        actual_type = "number"
    elif isinstance(value, str):
        _check_clean_string(value, where)
        actual_type = "string"
    elif isinstance(value, list):
        if len(value) > MAX_PROPERTY_LIST_ITEMS:
            raise ValueError(f"{where} has more than {MAX_PROPERTY_LIST_ITEMS} items")
        for item in value:
            if not isinstance(item, str):
                raise ValueError(f"{where} must contain only strings")
            _check_clean_string(item, where)
        _require_unique(f"values in {where}", value)
        actual_type = "string_list"
    else:
        raise ValueError(f"{where} has an unsupported value type")

    if spec is None:
        return
    if spec.type == "number":
        if actual_type not in {"integer", "number"}:
            raise ValueError(f"{where} must be a number, not {actual_type}")
    elif actual_type != spec.type:
        raise ValueError(f"{where} must be {spec.type}, not {actual_type}")

    if spec.enum is not None:
        allowed = set(spec.enum)
        if isinstance(value, str) and value not in allowed:
            raise ValueError(f"{where} value {value!r} isn't in {spec.enum}")
        if isinstance(value, list):
            invalid = [v for v in value if v not in allowed]
            if invalid:
                raise ValueError(f"{where} values {invalid!r} aren't in {spec.enum}")


def check_properties(
    properties: Optional[Mapping[str, PropertyValue]],
    producer: "Producer",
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


class ProducerProperty(_Record):
    """One scalar metric a producer records on its bundles and RO-Crates."""

    name: PropertyName
    type: PropertyType
    description: Annotated[str, Field(min_length=1, max_length=256)]
    unit: Optional[Annotated[str, Field(min_length=1, max_length=64)]] = None
    enum: Optional[
        Annotated[
            List[Annotated[str, Field(min_length=1, max_length=64)]],
            Field(min_length=1, max_length=64),
        ]
    ] = None
    # Optional ontology IRI (e.g. EDAM / STATO / SIO), written as propertyID
    # on the Schema.org PropertyValue entity in ro-crate-metadata.json.
    property_id: Optional[Url] = None

    @model_validator(mode="after")
    def _valid_enum(self) -> "ProducerProperty":
        if self.enum is not None:
            if self.type not in {"string", "string_list"}:
                raise ValueError(
                    f"property {self.name}: enum is only valid for string "
                    "or string_list"
                )
            _require_unique(f"enum values on {self.name}", self.enum)
        return self


def _parameter_type_name(value: Any, where: str) -> ProducerParameterType:
    """Strict runtime type tag for a workflow parameter value.

    Checks bool before int because bool subclasses int in Python, and rejects
    floats and non-scalars outright so parameter hashes never collide.
    """
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, str):
        _check_clean_string(value, where)
        return "string"
    raise ValueError(
        f"{where} must be a string, integer, or boolean, got {type(value).__name__}"
    )


class ProducerInput(_Record):
    """A workflow input the publisher must supply."""

    label: Label
    kind: ProducerInputKind = "dataset"
    datatype: Optional[Datatype] = None
    source: ProducerInputSource = OPERATOR_SOURCE
    optional: bool = False
    collection_type: Optional[Literal["list"]] = None
    match_panel_members: MatchPanelMembers = "none"
    upstream_producer: Optional[Slug] = None
    upstream_role: Optional[Slug] = None
    param_type: Optional[ProducerParameterType] = None
    value: Optional[RecipeParameterValue] = None

    @model_validator(mode="after")
    def _validate_kind_and_source(self) -> "ProducerInput":
        where = f"input {self.label}"
        if self.kind == "parameter":
            if self.datatype is not None:
                raise ValueError(f"{where}: a parameter input has no datatype")
            if self.optional:
                raise ValueError(f"{where}: a parameter input cannot be optional")
            if self.collection_type is not None or self.match_panel_members != "none":
                raise ValueError(
                    f"{where}: collection fields are invalid on parameters"
                )
            if self.upstream_producer is not None or self.upstream_role is not None:
                raise ValueError(f"{where}: upstream fields are invalid on parameters")
            if self.param_type is None:
                raise ValueError(f"{where}: a parameter input requires param_type")
            if self.source == OPERATOR_SOURCE:
                if self.value is None:
                    raise ValueError(
                        f"{where}: a fixed parameter input requires a value"
                    )
                actual = _parameter_type_name(self.value, where)
                if actual != self.param_type:
                    raise ValueError(
                        f"{where}: value must be {self.param_type}, not {actual}"
                    )
            elif self.source in {PANEL_ID_SOURCE, PANEL_REFERENCE_LABEL_SOURCE}:
                if self.param_type != "string":
                    raise ValueError(
                        f"{where}: {self.source} requires param_type 'string'"
                    )
                if self.value is not None:
                    raise ValueError(
                        f"{where}: {self.source} cannot also set a fixed value"
                    )
            else:
                raise ValueError(
                    f"{where}: source {self.source!r} is invalid for a parameter input"
                )
            return self

        if self.param_type is not None or self.value is not None:
            raise ValueError(
                f"{where}: param_type and value are only valid on parameter inputs"
            )
        if self.datatype is None:
            raise ValueError(f"{where}: a {self.kind} input requires a datatype")

        if self.kind == "collection":
            if self.collection_type is None:
                object.__setattr__(self, "collection_type", "list")
            if self.upstream_producer is not None or self.upstream_role is not None:
                raise ValueError(
                    f"{where}: upstream fields are only valid on dataset inputs"
                )
            if self.source == PANEL_ASSEMBLY_FASTAS_SOURCE:
                if self.datatype != ASSEMBLY_FASTA_DATATYPE:
                    raise ValueError(
                        f"{where}: a {self.source} input is "
                        f"{ASSEMBLY_FASTA_DATATYPE}, not {self.datatype}"
                    )
                if self.optional:
                    raise ValueError(
                        f"{where}: a {self.source} input cannot be optional"
                    )
                if self.match_panel_members != "none":
                    raise ValueError(
                        f"{where}: a {self.source} input cannot set match_panel_members"
                    )
            elif self.source != OPERATOR_SOURCE:
                raise ValueError(
                    f"{where}: source {self.source!r} is invalid for a collection input"
                )
            return self

        # kind == "dataset"
        if self.collection_type is not None or self.match_panel_members != "none":
            raise ValueError(
                f"{where}: collection fields are only valid on collection inputs"
            )
        if self.source in PANEL_ONLY_SOURCES:
            raise ValueError(
                f"{where}: source {self.source!r} is invalid for a dataset input"
            )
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
        if not any(i.kind in {"dataset", "collection"} for i in self.inputs):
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
                    or inp.match_panel_members != "none"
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


def _output_filenames(outputs: Iterable[ProducerOutput]) -> Iterable[str]:
    for output in outputs:
        yield output.filename
        if output.index is not None:
            yield output.index.filename


# Bundle manifest


class InputDigest(_Record):
    sha256: Sha256
    size: Size


# Any scheme Galaxy fetched from (https, ftp, s3, drs, ...), with Url's rule
# against user:password before the path. No query or fragment either: a
# signed URL carries its credential there.
_SOURCE_URI_PATTERN = r"[A-Za-z][A-Za-z0-9+.-]*://[^\s/?#@\\]+(?:/[^\s?#]*)?"


def _check_source(source: str) -> str:
    if "://" in source:
        if not re.fullmatch(_SOURCE_URI_PATTERN, source):
            raise ValueError(
                "a source URI needs a host, no user name or password and no "
                "query or fragment, and may not contain whitespace"
            )
    elif (
        "/" in source
        or "\\" in source
        or source in {".", ".."}
        or any(ord(c) < 32 or ord(c) == 127 for c in source)
    ):
        # A local path would publish the layout of someone's machine.
        raise ValueError("a source is a URI or a bare file name, not a path")
    return source


# Where an input came from: the URI Galaxy fetched it from, or, for a file
# someone uploaded, the file's name only.
InputSource = Annotated[
    str, Field(min_length=1, max_length=2048), AfterValidator(_check_source)
]


class RecipeInput(InputDigest):
    """An input as a manifest records it: its digest, and its source. The
    source and optional upstream_bundle_id aren't part of the recipe hash,
    which covers only the digest."""

    source: InputSource
    upstream_bundle_id: Optional[
        Annotated[str, Field(min_length=1, max_length=256)]
    ] = None


class CollectionElementDigest(InputDigest):
    """One ordered element of a list dataset collection input."""

    identifier: PanelMemberLabel
    source: InputSource


class RecipeCollectionInput(_Record):
    """An ordered list collection input as a manifest records it."""

    collection_type: Literal["list"] = "list"
    elements: Annotated[List[CollectionElementDigest], Field(min_length=1)]

    @model_validator(mode="after")
    def _unique_identifiers(self) -> "RecipeCollectionInput":
        _require_unique("element identifiers", (e.identifier for e in self.elements))
        return self


def recipe_hash(
    producer_id: str,
    version: int,
    inputs: Mapping[str, InputDigest],
    *,
    collections: Optional[Mapping[str, RecipeCollectionInput]] = None,
    parameters: Optional[Mapping[str, RecipeParameterValue]] = None,
    omitted_inputs: Optional[Iterable[str]] = None,
) -> str:
    """The sha256 identifying a run of a producer version on these inputs.

    Bundle ids embed it and are persisted, so the canonical form for legacy
    dataset-only bundles (`inputs` and `producer`, sorted keys, no whitespace,
    json.dumps' default ASCII escaping) must never change. Collection,
    parameter, and omitted-input sections are included only when non-empty.
    """
    canonical: Dict[str, Any] = {
        "inputs": {
            label: {"sha256": digest.sha256, "size": digest.size}
            for label, digest in inputs.items()
        },
        "producer": {"id": producer_id, "version": version},
    }
    if collections:
        canonical["collections"] = {
            label: {
                "collection_type": col.collection_type,
                "elements": [
                    {
                        "identifier": element.identifier,
                        "sha256": element.sha256,
                        "size": element.size,
                    }
                    for element in col.elements
                ],
            }
            for label, col in collections.items()
        }
    if parameters:
        canonical["parameters"] = {
            label: {
                "type": _parameter_type_name(value, f"parameter {label}"),
                "value": value,
            }
            for label, value in parameters.items()
        }
    omitted = sorted(set(omitted_inputs or ()))
    if omitted:
        canonical["omitted_inputs"] = omitted
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def run_hash(base_url: str, invocation_id: str) -> str:
    """The sha256 identifying one Galaxy invocation: the Galaxy's base URL,
    exactly as the manifest records it, and the invocation id.

    Bundle ids embed it, so as with recipe_hash the canonical form must
    never change.
    """
    canonical = {"base_url": base_url, "invocation_id": invocation_id}
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def bundle_id(
    producer_id: str, version: int, accession: str, recipe: str, run: str
) -> str:
    """A bundle's id:
    `<producer>-v<version>-<accession>-<recipe hash[:12]>-<run hash[:8]>`.

    The run hash keeps the id from ever naming two publications: a re-run
    of the same recipe, or the same recipe published from another Galaxy,
    gets an id of its own.
    """
    return recipe_id_prefix(producer_id, version, accession, recipe) + run[:8]


def recipe_id_prefix(
    producer_id: str, version: int, accession: str, recipe: str
) -> str:
    """What every bundle id of one recipe starts with: all of bundle_id but
    the run hash."""
    return assembly_id_prefix(producer_id, version, accession) + f"{recipe[:12]}-"


def assembly_id_prefix(producer_id: str, version: int, accession: str) -> str:
    """What every bundle id of one producer version for one assembly starts
    with."""
    return f"{producer_id}-v{version}-{accession}-"


class ManifestProducer(_Record):
    id: Slug
    version: Version


class PanelMember(_Record):
    """One genome assembly belonging to a comparative panel, with its stable
    short label used for collection element identifiers and table headers."""

    accession: Accession
    label: PanelMemberLabel


def membership_sha256(
    members: Iterable[PanelMember], reference_assembly: Optional[str] = None
) -> str:
    """Canonical sha256 over a panel's ordered member list and optional
    reference assembly. Used to detect composition drift between a panel's
    current registry definition and historical published bundles."""
    canonical: Dict[str, Any] = {
        "members": [{"accession": m.accession, "label": m.label} for m in members]
    }
    if reference_assembly is not None:
        canonical["reference_assembly"] = reference_assembly
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validate_panel_members(
    members: List[PanelMember], reference_assembly: Optional[str]
) -> None:
    _require_unique("panel accessions", (m.accession for m in members))
    _require_unique("panel member labels", (m.label for m in members))
    if reference_assembly is not None and reference_assembly not in {
        m.accession for m in members
    }:
        raise ValueError(
            f"reference_assembly {reference_assembly} isn't in panel members"
        )


class PanelDefinition(_Record):
    """A curated comparative panel, as registered in app/data/assets/panels/."""

    id: Slug
    title: Annotated[str, Field(min_length=1, max_length=256)]
    description: Optional[Annotated[str, Field(min_length=1, max_length=1024)]] = None
    rank: Optional[PanelRank] = None
    taxon_id: Optional[TaxonId] = None
    reference_assembly: Optional[Accession] = None
    members: Annotated[List[PanelMember], Field(min_length=2)]
    ucsc_hub_url: Optional[Url] = None

    @model_validator(mode="after")
    def _consistent(self) -> "PanelDefinition":
        _validate_panel_members(self.members, self.reference_assembly)
        return self

    @property
    def membership_sha256(self) -> str:
        return membership_sha256(self.members, self.reference_assembly)

    def to_subject(self) -> "PanelSubject":
        """Build a self-describing manifest snapshot for this panel."""
        return PanelSubject(
            panel_id=self.id,
            members=list(self.members),
            reference_assembly=self.reference_assembly,
            taxon_id=self.taxon_id,
            rank=self.rank,
            membership_sha256=self.membership_sha256,
        )


class PanelSubject(_Record):
    """Snapshot of a comparative panel recorded on a published bundle manifest."""

    panel_id: Slug
    members: Annotated[List[PanelMember], Field(min_length=2)]
    reference_assembly: Optional[Accession] = None
    taxon_id: Optional[TaxonId] = None
    rank: Optional[PanelRank] = None
    membership_sha256: Sha256

    @model_validator(mode="after")
    def _consistent(self) -> "PanelSubject":
        _validate_panel_members(self.members, self.reference_assembly)
        expected = membership_sha256(self.members, self.reference_assembly)
        if self.membership_sha256 != expected:
            raise ValueError(
                f"membership_sha256 is {self.membership_sha256}, "
                f"but the panel members hash to {expected}"
            )
        return self

    def member_by_accession(self, accession: str) -> Optional[PanelMember]:
        return next((m for m in self.members if m.accession == accession), None)

    @property
    def reference_label(self) -> Optional[str]:
        if self.reference_assembly is None:
            return None
        member = self.member_by_accession(self.reference_assembly)
        return member.label if member is not None else None


class Subject(_Record):
    """What a bundle is about: either an assembly (optionally compared with
    another assembly) or a comparative panel. Exactly one root is set."""

    assembly: Optional[Accession] = None
    compared_to: Optional[Accession] = None
    panel: Optional[PanelSubject] = None

    @model_validator(mode="after")
    def _consistent(self) -> "Subject":
        if self.assembly is None and self.panel is None:
            raise ValueError("a subject must name an assembly or a panel")
        if self.assembly is not None and self.panel is not None:
            raise ValueError("a subject is an assembly or a panel, not both")
        if self.panel is not None:
            if self.compared_to is not None:
                raise ValueError("a panel subject can't also set compared_to")
            return self
        if self.compared_to == self.assembly:
            raise ValueError("an assembly can't be compared with itself")
        return self

    @property
    def is_panel(self) -> bool:
        return self.panel is not None

    @property
    def root_key(self) -> str:
        """Canonical non-empty identifier for bundle ids, paths, and locks:
        the assembly accession for assembly bundles, or panel_id for panels."""
        if self.panel is not None:
            return self.panel.panel_id
        assert self.assembly is not None
        return self.assembly

    @model_serializer(mode="wrap")
    def _serialize(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> Dict[str, Any]:
        del info
        data: Dict[str, Any] = handler(self)
        if self.panel is not None:
            data.pop("assembly", None)
            data.pop("compared_to", None)
        else:
            data.pop("panel", None)
        return data


class Recipe(_Record):
    """The inputs a bundle was made from, by workflow input label."""

    inputs: Dict[Label, RecipeInput] = Field(default_factory=dict)
    collections: Dict[Label, RecipeCollectionInput] = Field(default_factory=dict)
    parameters: Dict[Label, RecipeParameterValue] = Field(default_factory=dict)
    omitted_inputs: List[Label] = Field(default_factory=list)
    recipe_hash: Sha256

    @model_validator(mode="after")
    def _consistent(self) -> "Recipe":
        if not self.inputs and not self.collections:
            raise ValueError("a recipe must record at least one dataset or collection")
        _require_unique("omitted_inputs", self.omitted_inputs)
        all_labels = [
            *self.inputs.keys(),
            *self.collections.keys(),
            *self.parameters.keys(),
            *self.omitted_inputs,
        ]
        _require_unique("recipe input labels", all_labels)
        for label, value in self.parameters.items():
            _parameter_type_name(value, f"parameter {label}")
        return self

    @property
    def uses_v2_features(self) -> bool:
        return bool(
            self.collections
            or self.parameters
            or self.omitted_inputs
            or any(i.upstream_bundle_id is not None for i in self.inputs.values())
        )


class GalaxyRun(_Record):
    """Where in Galaxy the bundle's workflow ran."""

    base_url: Url
    invocation_id: GalaxyId
    history_id: GalaxyId
    workflow_id: GalaxyId


class BundleIndexFile(_Record):
    filename: Filename
    url: Url
    size: Size
    sha256: Sha256


class BundleFile(_Record):
    """A published file: a public Galaxy dataset, by its anonymous URL."""

    role: Slug
    filename: Filename
    datatype: Datatype
    dataset_id: GalaxyId
    url: Url
    size: Size
    sha256: Sha256
    index: Optional[BundleIndexFile] = None


class BundleManifest(_Record):
    """A published bundle, as written to app/data/assets/bundles/."""

    schema_version: Literal[1, 2]
    bundle_id: str
    published_at: AwareDatetime
    producer: ManifestProducer
    subject: Subject
    recipe: Recipe
    galaxy: GalaxyRun
    files: Annotated[List[BundleFile], Field(min_length=1)]
    # The Workflow Run RO-Crate, kept in the history as a public dataset.
    ro_crate: BundleFile
    # Optional scalar metrics mirrored as Schema.org PropertyValue nodes in the
    # RO-Crate so the API, MCP and assistant can read them with no Galaxy fetch.
    properties: Optional[Dict[PropertyName, PropertyValue]] = None

    @model_validator(mode="after")
    def _consistent(self) -> "BundleManifest":
        if self.schema_version == 1 and (
            self.subject.is_panel or self.recipe.uses_v2_features
        ):
            raise ValueError(
                "panel subjects and typed recipes require schema_version 2"
            )
        expected_hash = recipe_hash(
            self.producer.id,
            self.producer.version,
            self.recipe.inputs,
            collections=self.recipe.collections,
            parameters=self.recipe.parameters,
            omitted_inputs=self.recipe.omitted_inputs,
        )
        if self.recipe.recipe_hash != expected_hash:
            raise ValueError(
                f"recipe_hash is {self.recipe.recipe_hash}, but the producer "
                f"and inputs hash to {expected_hash}"
            )
        expected_id = bundle_id(
            self.producer.id,
            self.producer.version,
            self.subject.root_key,
            self.recipe.recipe_hash,
            run_hash(self.galaxy.base_url, self.galaxy.invocation_id),
        )
        if self.bundle_id != expected_id:
            raise ValueError(
                f"bundle_id is {self.bundle_id}, but its parts make {expected_id}"
            )
        _require_unique("roles", (f.role for f in [*self.files, self.ro_crate]))
        _require_unique("filenames", (f.filename for f in self.published()))
        if self.properties is not None:
            if len(self.properties) > MAX_BUNDLE_PROPERTIES:
                raise ValueError(
                    f"properties has more than {MAX_BUNDLE_PROPERTIES} entries"
                )
            for name, value in self.properties.items():
                validate_property_value(name, value)
            encoded = json.dumps(
                self.properties,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
            if len(encoded) > MAX_BUNDLE_PROPERTIES_BYTES:
                raise ValueError(
                    f"properties exceeds {MAX_BUNDLE_PROPERTIES_BYTES} bytes"
                )
        return self

    def published(self) -> Iterator[Union[BundleFile, BundleIndexFile]]:
        """Every file the bundle publishes, each followed by its index if it
        has one, and the RO-Crate last."""
        for file in [*self.files, self.ro_crate]:
            yield file
            if file.index is not None:
                yield file.index


# API responses


class ResolvedIndexFile(BundleIndexFile):
    """An index, with the resolver URL that redirects to it."""

    stable_url: str


class ResolvedFile(BundleFile):
    """A published file with its resolver URL. `url` stays the direct Galaxy
    URL, which in-browser viewers fetch without a redirect."""

    stable_url: str
    index: Optional[ResolvedIndexFile] = None


class BundleResponse(BundleManifest):
    """A bundle's manifest, with resolver URLs for its files."""

    files: List[ResolvedFile]
    ro_crate: ResolvedFile


class ProducerBundles(_Record):
    """One producer's bundles for an assembly, latest first: highest producer
    version, then newest published.

    For a producer that compares two assemblies, one entry per comparison:
    every bundle in it has the same subject, `assembly` compared with
    `compared_to`, and `side` says which of the two the requested accession
    is. Otherwise `compared_to` is null and `side` is `assembly`.
    """

    producer: Slug
    assembly: Accession
    compared_to: Optional[Accession] = None
    side: Literal["assembly", "compared_to"] = "assembly"
    latest: str
    bundles: List[BundleResponse]


class AssemblyAssetsResponse(_Record):
    """The bundles published for an assembly, by producer."""

    accession: Accession
    producers: List[ProducerBundles]


class PanelBundleResponse(BundleResponse):
    """A published panel bundle with resolver URLs and composition status."""

    is_current_composition: bool


class PanelProducerBundles(_Record):
    """One producer's published bundles for a comparative panel, latest first."""

    producer: Slug
    latest: str
    is_current_composition: bool
    bundles: List[PanelBundleResponse]


class PanelAssetsResponse(_Record):
    """Full curated panel metadata and published bundles by producer."""

    panel_id: Slug
    title: str
    description: Optional[str] = None
    rank: Optional[PanelRank] = None
    taxon_id: Optional[TaxonId] = None
    reference_assembly: Optional[Accession] = None
    members: List[PanelMember]
    membership_sha256: Sha256
    ucsc_hub_url: Optional[Url] = None
    producers: List[PanelProducerBundles]


class PanelSummary(_Record):
    """Summary of a published panel for listing and assembly cross-links."""

    panel_id: Slug
    title: str
    description: Optional[str] = None
    rank: Optional[PanelRank] = None
    taxon_id: Optional[TaxonId] = None
    reference_assembly: Optional[Accession] = None
    member_count: int
    membership_sha256: Sha256
    ucsc_hub_url: Optional[Url] = None
    producers: List[PanelProducerBundles]


class PanelsListResponse(_Record):
    """Published comparative panels in the asset catalog."""

    panels: List[PanelSummary]
