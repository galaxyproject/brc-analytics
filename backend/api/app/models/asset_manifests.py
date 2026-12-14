"""Published bundle manifest records, subject envelopes, and canonical
recipe/run/bundle id hashing."""

import hashlib
import json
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
    AwareDatetime,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from app.models.asset_panels import PanelSubject
from app.models.asset_primitives import (
    MAX_BUNDLE_PROPERTIES,
    MAX_BUNDLE_PROPERTIES_BYTES,
    Accession,
    Datatype,
    Filename,
    GalaxyId,
    InputSource,
    Label,
    PanelMemberLabel,
    PropertyName,
    PropertyValue,
    RecipeParameterValue,
    Sha256,
    Size,
    Slug,
    Url,
    Version,
    _parameter_type_name,
    _Record,
    _require_unique,
    validate_property_value,
)


class InputDigest(_Record):
    sha256: Sha256
    size: Size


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

    def file_for_role(self, role: str) -> Optional[BundleFile]:
        """Published file matching `role`, or None if absent."""
        return next((f for f in self.files if f.role == role), None)

    def published(self) -> Iterator[Union[BundleFile, BundleIndexFile]]:
        """Every file the bundle publishes, each followed by its index if it
        has one, and the RO-Crate last."""
        for file in [*self.files, self.ro_crate]:
            yield file
            if file.index is not None:
                yield file.index
