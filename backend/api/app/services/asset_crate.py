"""Rewriting Galaxy's Workflow Run RO-Crate exports before publication.

Strips job internals (command lines, output streams, tracebacks, object
stores) and dataset job-output info from Galaxy's model-store files, and
attaches declared bundle properties to the root ro-crate-metadata.json
as Schema.org PropertyValue entities referenced by the workflow CreateAction.
"""

import json
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Mapping, Optional, Sequence
from urllib.parse import quote

from app.models.assets import ProducerProperty, PropertyValue, RecipeInput

# Where Galaxy's model-store export keeps its job, dataset and RO-Crate records.
JOBS_ATTRS = "jobs_attrs.txt"
DATASETS_ATTRS = ("datasets_attrs.txt", "datasets_attrs.txt.provenance")
RO_CRATE_METADATA = "ro-crate-metadata.json"

# A job record's command line, output streams (job_messages quote them),
# traceback and object stores. The crate is public, and by default Galaxy
# shows command lines and tracebacks only to admins. Galaxy's import reads
# each with .get, so a crate without them still imports.
JOB_INTERNALS = frozenset(
    {
        "command_line",
        "job_messages",
        "job_stderr",
        "job_stdout",
        "object_store_id",
        "object_store_id_overrides",
        "tool_stderr",
        "tool_stdout",
        "traceback",
    }
)


class CrateError(ValueError):
    """Galaxy's exported RO-Crate is corrupt or missing expected records."""


def _records(content: bytes, name: str) -> List[Dict[str, Any]]:
    try:
        records = json.loads(content)
    except ValueError:
        records = None
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise CrateError(f"the RO-Crate's {name} isn't a JSON list of objects")
    return records


def _strip_jobs(content: bytes) -> bytes:
    """A crate's job records without JOB_INTERNALS; the bytes as they were
    if no record has any."""
    jobs = _records(content, JOBS_ATTRS)
    if not any(JOB_INTERNALS & job.keys() for job in jobs):
        return content
    stripped = [
        {key: value for key, value in job.items() if key not in JOB_INTERNALS}
        for job in jobs
    ]
    return json.dumps(stripped).encode()


def _blank_dataset_info(content: bytes, name: str) -> bytes:
    """A crate's dataset records with each info blanked: Galaxy appends a
    job's stdout and stderr to its outputs' info. Blanked rather than
    dropped, since Galaxy's import reads it as dataset_attrs["info"]. The
    bytes as they were if no info has anything in it."""
    datasets = _records(content, name)
    if not any(dataset.get("info") for dataset in datasets):
        return content
    blanked = [
        {**dataset, "info": ""} if dataset.get("info") else dataset
        for dataset in datasets
    ]
    return json.dumps(blanked).encode()


def _is_create_action(entity: Mapping[str, Any]) -> bool:
    entity_type = entity.get("@type")
    if isinstance(entity_type, str):
        return entity_type == "CreateAction"
    if isinstance(entity_type, list):
        return "CreateAction" in entity_type
    return False


def _ref_id(value: Any) -> Optional[str]:
    if isinstance(value, dict) and isinstance(value.get("@id"), str):
        return value["@id"]
    return None


def property_value_entities(
    properties: Mapping[str, PropertyValue],
    specs: Sequence[ProducerProperty],
) -> List[Dict[str, Any]]:
    """Build Schema.org PropertyValue JSON-LD nodes for a bundle's properties."""
    entities: List[Dict[str, Any]] = []
    for spec in specs:
        entity: Dict[str, Any] = {
            "@id": f"#brc-property-{spec.name}",
            "@type": "PropertyValue",
            "name": spec.name,
            "value": properties[spec.name],
            "description": spec.description,
        }
        if spec.unit is not None:
            entity["unitText"] = spec.unit
        if spec.property_id is not None:
            entity["propertyID"] = spec.property_id
        entities.append(entity)
    return entities


def upstream_bundle_entities(
    recipe_inputs: Mapping[str, RecipeInput],
) -> List[Dict[str, Any]]:
    """Build Schema.org PropertyValue JSON-LD nodes for upstream bundle inputs."""
    entities: List[Dict[str, Any]] = []
    for label, recorded in sorted(recipe_inputs.items()):
        if recorded.upstream_bundle_id is None:
            continue
        entities.append(
            {
                "@id": f"#brc-upstream-bundle-{quote(label, safe='')}",
                "@type": "PropertyValue",
                "name": "upstream_bundle_id",
                "propertyID": label,
                "value": recorded.upstream_bundle_id,
                "description": f"Upstream asset bundle ID for workflow input {label}.",
            }
        )
    return entities


def inject_crate_properties(
    content: bytes,
    extra_entities: Sequence[Mapping[str, Any]],
) -> bytes:
    """Attach Schema.org PropertyValue entities to the RO-Crate's workflow
    CreateAction via additionalProperty."""
    try:
        document = json.loads(content)
    except ValueError as exc:
        raise CrateError(
            f"the RO-Crate's {RO_CRATE_METADATA} isn't valid JSON: {exc}"
        ) from exc
    if not isinstance(document, dict) or not isinstance(document.get("@graph"), list):
        raise CrateError(f"the RO-Crate's {RO_CRATE_METADATA} has no @graph list")
    graph = document["@graph"]
    if not all(isinstance(node, dict) for node in graph):
        raise CrateError(
            f"the RO-Crate's {RO_CRATE_METADATA} @graph entries must be objects"
        )

    main_entity_id: Optional[str] = None
    existing_ids = set()
    actions: List[Dict[str, Any]] = []
    for node in graph:
        node_id = node.get("@id")
        if isinstance(node_id, str):
            existing_ids.add(node_id)
            if node_id == "./":
                main_entity_id = _ref_id(node.get("mainEntity"))
        if _is_create_action(node):
            actions.append(node)

    if not actions:
        raise CrateError(
            f"the RO-Crate's {RO_CRATE_METADATA} has no CreateAction to attach "
            "properties to"
        )
    # Galaxy's export gives the workflow run's CreateAction the mainEntity
    # as instrument; any other action is a tool step's.
    target_action = next(
        (
            action
            for action in actions
            if main_entity_id is not None
            and _ref_id(action.get("instrument")) == main_entity_id
        ),
        None,
    )
    if target_action is None:
        raise CrateError(
            f"the RO-Crate's {RO_CRATE_METADATA} has no CreateAction whose "
            f"instrument is its mainEntity ({main_entity_id}) to attach "
            "properties to"
        )

    existing_props = target_action.get("additionalProperty")
    if existing_props is None:
        prop_refs: List[Any] = []
    elif isinstance(existing_props, list):
        prop_refs = list(existing_props)
    else:
        prop_refs = [existing_props]

    for entity in extra_entities:
        node_id = entity["@id"]
        if node_id in existing_ids:
            raise CrateError(
                f"the RO-Crate's {RO_CRATE_METADATA} already has {node_id}"
            )
        graph.append(dict(entity))
        existing_ids.add(node_id)
        prop_refs.append({"@id": node_id})

    target_action["additionalProperty"] = prop_refs
    return json.dumps(document, indent=2, allow_nan=False).encode("utf-8")


def strip_crate(
    exported: Path,
    stripped: Path,
    extra_entities: Sequence[Mapping[str, Any]] = (),
) -> None:
    """Write Galaxy's RO-Crate export without its jobs' internals or the
    job output in its datasets' info, and with any extra PropertyValue
    entities added to root ro-crate-metadata.json. Every entry keeps its
    place, name, timestamp, attributes and compression."""
    saw_metadata = False
    try:
        with (
            zipfile.ZipFile(exported) as source,
            zipfile.ZipFile(stripped, "w") as target,
        ):
            for entry in source.infolist():
                content = source.read(entry)
                name = PurePosixPath(entry.filename).name
                if name == JOBS_ATTRS:
                    content = _strip_jobs(content)
                elif name in DATASETS_ATTRS:
                    content = _blank_dataset_info(content, name)
                elif entry.filename == RO_CRATE_METADATA and extra_entities:
                    saw_metadata = True
                    content = inject_crate_properties(content, extra_entities)
                info = zipfile.ZipInfo(entry.filename, date_time=entry.date_time)
                info.compress_type = entry.compress_type
                info.external_attr = entry.external_attr
                info.create_system = entry.create_system
                info.comment = entry.comment
                target.writestr(info, content)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError) as exc:
        raise CrateError(
            f"the RO-Crate Galaxy exported isn't a zip that opens: {exc}"
        ) from exc
    if extra_entities and not saw_metadata:
        raise CrateError(
            f"the RO-Crate Galaxy exported has no {RO_CRATE_METADATA} to "
            "record bundle properties in"
        )
