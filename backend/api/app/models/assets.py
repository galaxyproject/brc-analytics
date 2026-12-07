"""The Galaxy asset catalog's records: producer registry entries and bundle
manifests.

A producer is a pinned Galaxy workflow whose labelled outputs are published
as files under fixed roles and filenames. A bundle is one run of a producer
for one assembly, or for one gene of an assembly; its manifest records the
run's inputs, where in Galaxy it ran, and every published file's URL, size
and sha256.
"""

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import (
    Annotated,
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
    StrictInt,
    model_validator,
)

# [0-9], not \d, which also matches non-ASCII digits.
ACCESSION_PATTERN = r"^GC[AF]_[0-9]{9}\.[0-9]+$"

Accession = Annotated[str, Field(pattern=ACCESSION_PATTERN)]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
# Producer ids and roles.
Slug = Annotated[str, Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)]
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
# A gene's locus tag, e.g. PF3D7_1343700 or PVP01_0934200. It ends up in gene
# snapshot row ids, API responses and log lines, so keep a conservative charset.
LocusTag = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$", max_length=64)]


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
# bound to the assembly / compared assembly via the catalog's UCSC URLs.
OPERATOR_SOURCE = "operator"
ASSEMBLY_FASTA_SOURCE = "assembly_fasta"
COMPARED_ASSEMBLY_FASTA_SOURCE = "compared_assembly_fasta"
COMPARED_GENE_MODEL_GTF_SOURCE = "compared_gene_model_gtf"
# What a bound genome or gene-model input is stored as. The hub serves gzip;
# the publisher has Galaxy decompress it, since tools take plain FASTA/GTF and
# an implicit conversion would run a job the workflow doesn't pin.
ASSEMBLY_FASTA_DATATYPE = "fasta"
GENE_MODEL_GTF_DATATYPE = "gtf"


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


class ProducerInput(_Record):
    """A workflow input the publisher must supply."""

    label: Label
    datatype: Datatype
    source: Literal[
        "operator",
        "assembly_fasta",
        "compared_assembly_fasta",
        "compared_gene_model_gtf",
    ] = OPERATOR_SOURCE

    @model_validator(mode="after")
    def _bound_datatype(self) -> "ProducerInput":
        spec = BOUND_SOURCES.get(self.source)
        if spec is not None and self.datatype != spec.datatype:
            article = "an" if self.source[0] in "aeiou" else "a"
            raise ValueError(
                f"input {self.label}: {article} {self.source} input is "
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
    # Whether bundles target an assembly (default) or a single gene of one.
    scope: Literal["assembly", "gene"] = "assembly"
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
        if self.for_gene and self.compares:
            raise ValueError("a gene-scoped producer can't also compare two assemblies")
        return self

    @property
    def for_gene(self) -> bool:
        """Whether the producer works on a single gene of its assembly."""
        return self.scope == "gene"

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
    source isn't part of the recipe hash, which covers only the digest."""

    source: InputSource


def recipe_hash(
    producer_id: str, version: int, inputs: Mapping[str, InputDigest]
) -> str:
    """The sha256 identifying a run of a producer version on these inputs.

    Bundle ids embed it and are persisted, so the canonical form (these key
    names, sorted keys, no whitespace, json.dumps' default ASCII escaping)
    must never change.
    """
    canonical = {
        "inputs": {
            label: {"sha256": digest.sha256, "size": digest.size}
            for label, digest in inputs.items()
        },
        "producer": {"id": producer_id, "version": version},
    }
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


# The gene snapshot's namespace for gene UIDs.
GENE_UID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://brc-analytics.org/genes")


def gene_uid(accession: str, locus_tag: str) -> uuid.UUID:
    """The gene snapshot's UID for the gene with this locus tag: what
    catalog_build.genes.build_gene_snapshot.gene_uid gives for its GFF3 row
    id, `gene-<locus tag>` in NCBI's annotation.

    Kept as a copy because the backend cannot import catalog_build (which pulls
    in pandas). Both sides' tests pin the same Kelch13 vector so they cannot
    drift.
    """
    return uuid.uuid5(GENE_UID_NAMESPACE, f"{accession}:gene-{locus_tag}")


class GeneSubject(_Record):
    """The gene a bundle is about: its locus tag, and its gene snapshot UID,
    which the gene page and API are keyed on."""

    locus_tag: LocusTag
    gene_uid: uuid.UUID


class Subject(_Record):
    """What a bundle is about: its assembly, and either, for a producer that
    compares two, the assembly it's compared with, or, for a gene-scoped
    producer, that gene. The bundle belongs to the assembly; a comparison is
    listed under both assemblies, and a gene's bundle under the gene only."""

    assembly: Accession
    compared_to: Optional[Accession] = None
    gene: Optional[GeneSubject] = None

    @model_validator(mode="after")
    def _consistent(self) -> "Subject":
        if self.compared_to == self.assembly:
            raise ValueError("an assembly can't be compared with itself")
        if self.gene is not None:
            if self.compared_to is not None:
                raise ValueError("a subject is a comparison or a gene, not both")
            expected = gene_uid(self.assembly, self.gene.locus_tag)
            if self.gene.gene_uid != expected:
                raise ValueError(
                    f"gene {self.gene.locus_tag} of {self.assembly} has UID "
                    f"{expected}, not {self.gene.gene_uid}"
                )
        return self


class Recipe(_Record):
    """The inputs a bundle was made from, by workflow input label."""

    inputs: Annotated[Dict[Label, RecipeInput], Field(min_length=1)]
    recipe_hash: Sha256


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

    schema_version: Literal[1]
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
        expected_hash = recipe_hash(
            self.producer.id, self.producer.version, self.recipe.inputs
        )
        if self.recipe.recipe_hash != expected_hash:
            raise ValueError(
                f"recipe_hash is {self.recipe.recipe_hash}, but the producer "
                f"and inputs hash to {expected_hash}"
            )
        expected_id = bundle_id(
            self.producer.id,
            self.producer.version,
            self.subject.assembly,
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


class GeneProducerBundles(_Record):
    """One producer's bundles about a gene, latest first: highest producer
    version, then newest published."""

    producer: Slug
    assembly: Accession
    gene: GeneSubject
    latest: str
    bundles: List[BundleResponse]


class GeneAssetsResponse(_Record):
    """The bundles published about a gene, by producer."""

    gene_uid: uuid.UUID
    producers: List[GeneProducerBundles]
