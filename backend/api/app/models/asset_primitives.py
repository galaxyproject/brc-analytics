"""Shared scalar types, base record config, and property/parameter validation
primitives for the Galaxy asset catalog models."""

import math
import re
import uuid
from pathlib import PurePosixPath
from typing import Annotated, Any, Iterable, List, Literal, Optional, Union

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from pydantic.alias_generators import to_camel

ASSETS_PREFIX = "/api/v1/assets"


def stable_file_url(bundle_id: str, filename: str) -> str:
    """Stable resolver URL for one published bundle file."""
    return f"{ASSETS_PREFIX}/files/bundles/{bundle_id}/{filename}"


def bundle_member_url(bundle_id: str, member_rel_path: str) -> str:
    """Stable proxied download URL for one member inside a comparative ZIP."""
    return f"{ASSETS_PREFIX}/files/bundles/{bundle_id}/members/{member_rel_path}"


class CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


def _reject_bool_float(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("a numeric field may not be a boolean")
    return value


FiniteFloat = Annotated[float, BeforeValidator(_reject_bool_float)]

# The gene snapshot's namespace for deterministic gene UIDs.
GENE_UID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://brc-analytics.org/genes")


def gene_uid(accession: str, locus_tag: str) -> uuid.UUID:
    """The gene snapshot's UID for the gene with this locus tag: what
    catalog_build.genes.build_gene_snapshot.gene_uid gives for its GFF3 row
    id, `gene-<locus tag>` in NCBI's annotation."""
    return uuid.uuid5(GENE_UID_NAMESPACE, f"{accession}:gene-{locus_tag}")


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


def _check_orthogroup_id(value: str) -> str:
    if ".." in value:
        raise ValueError("an orthogroup id may not contain '..'")
    return value


OrthogroupId = Annotated[
    str,
    Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"),
    AfterValidator(_check_orthogroup_id),
]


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

ACCESSION_ADAPTER: TypeAdapter[str] = TypeAdapter(Accession)
SLUG_ADAPTER: TypeAdapter[str] = TypeAdapter(Slug)
FILENAME_ADAPTER: TypeAdapter[str] = TypeAdapter(Filename)
ORTHOGROUP_ID_ADAPTER: TypeAdapter[str] = TypeAdapter(OrthogroupId)


def is_valid_primitive(adapter: TypeAdapter[str], value: str) -> bool:
    """Return whether `value` satisfies a primitive TypeAdapter without echoing it."""
    try:
        adapter.validate_python(value)
    except ValidationError:
        return False
    return True


def _check_workflow_file(path: str) -> str:
    parts = PurePosixPath(path)
    if parts.is_absolute() or ".." in parts.parts or "\\" in path:
        raise ValueError("the workflow file must be a relative path inside assets/")
    return path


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


ProducerParameterType = Literal["string", "integer", "boolean"]
# Strict workflow parameter scalar: bool, int (not bool), or str.
RecipeParameterValue = Union[StrictBool, StrictInt, StrictStr]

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


def validate_property_value(
    name: str, value: PropertyValue, spec: Optional[ProducerProperty] = None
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
