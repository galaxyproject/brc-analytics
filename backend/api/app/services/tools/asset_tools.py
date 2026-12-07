"""Shared Galaxy asset catalog tools for the Analysis Assistant and MCP server.

Reads published bundle manifests and their scalar `properties` directly from
the in-memory AssetCatalog -- zero Galaxy HTTP calls at query time.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Dict, List

from pydantic import TypeAdapter, ValidationError

from app.core.errors import CallerInputError
from app.models.assets import Accession, BundleManifest
from app.services.asset_catalog import stable_url

if TYPE_CHECKING:
    from app.services.asset_catalog import AssetCatalog
    from app.services.tools.catalog_tools import AssistantDeps

_accession_adapter = TypeAdapter(Accession)


def _check_accession(accession: str) -> str:
    try:
        return _accession_adapter.validate_python(accession)
    except ValidationError:
        raise CallerInputError(
            f"Not a valid assembly accession: '{accession}'"
        ) from None


def _summarize_files(manifest: BundleManifest) -> List[Dict[str, Any]]:
    files: List[Dict[str, Any]] = []
    for file in manifest.files:
        entry: Dict[str, Any] = {
            "role": file.role,
            "filename": file.filename,
            "datatype": file.datatype,
            "size": file.size,
            "stable_url": stable_url(manifest.bundle_id, file.filename),
        }
        if file.index is not None:
            entry["index"] = {
                "filename": file.index.filename,
                "size": file.index.size,
                "stable_url": stable_url(manifest.bundle_id, file.index.filename),
            }
        files.append(entry)
    return files


def _summarize_bundle(
    manifest: BundleManifest, *, include_inputs: bool = False
) -> Dict[str, Any]:
    summary: Dict[str, Any] = {
        "bundle_id": manifest.bundle_id,
        "producer": {
            "id": manifest.producer.id,
            "version": manifest.producer.version,
        },
        "subject": {
            "assembly": manifest.subject.assembly,
            "compared_to": manifest.subject.compared_to,
        },
        "published_at": manifest.published_at.isoformat(),
        "properties": manifest.properties,
        "files": _summarize_files(manifest),
        "ro_crate": {
            "filename": manifest.ro_crate.filename,
            "size": manifest.ro_crate.size,
            "stable_url": stable_url(manifest.bundle_id, manifest.ro_crate.filename),
        },
    }
    if include_inputs:
        summary["inputs"] = {
            label: {"source": inp.source, "size": inp.size}
            for label, inp in manifest.recipe.inputs.items()
        }
    return summary


def list_assembly_assets_dict(
    asset_catalog: AssetCatalog, accession: str
) -> Dict[str, Any]:
    """Latest published asset bundle per producer/comparison for an assembly."""
    valid_accession = _check_accession(accession)
    entries: List[Dict[str, Any]] = []
    for group in asset_catalog.groups(valid_accession):
        latest = group.bundles[0]
        entry = _summarize_bundle(latest)
        entry["side"] = group.side(valid_accession)
        entry["bundle_count"] = len(group.bundles)
        entries.append(entry)
    return {
        "accession": valid_accession,
        "count": len(entries),
        "assets": entries,
    }


def get_asset_bundle_dict(
    asset_catalog: AssetCatalog, bundle_id: str
) -> Dict[str, Any]:
    """Full metadata, files, input sources, and scalar properties for one bundle."""
    manifest = asset_catalog.bundle(bundle_id)
    if manifest is None:
        raise CallerInputError(f"No published asset bundle found with id '{bundle_id}'")
    return _summarize_bundle(manifest, include_inputs=True)


def list_assembly_assets(deps: AssistantDeps, accession: str) -> str:
    """List published Galaxy-generated asset bundles for a genome assembly.

    Returns each producer's latest bundle for the assembly (including two-assembly
    comparisons like genome alignments or projected gene annotations), its
    downloadable files and RO-Crate at stable URLs, and any structured scalar
    metrics recorded in `properties` (for example Liftoff gene transfer counts,
    coverage, identity, and quality flags).

    Args:
        accession: the genome assembly accession (e.g. GCA_001599455.1)
    """
    if deps.asset_catalog is None:
        return "Published asset catalog is not available."
    try:
        result = list_assembly_assets_dict(deps.asset_catalog, accession)
    except CallerInputError as exc:
        return str(exc)
    return json.dumps(result, indent=2)


def get_asset_bundle(deps: AssistantDeps, bundle_id: str) -> str:
    """Get full details for one published Galaxy asset bundle by bundle_id.

    Returns the bundle's producer, subject, input sources, downloadable files,
    Workflow Run RO-Crate URL, and structured scalar `properties`.

    Args:
        bundle_id: the bundle identifier returned by list_assembly_assets
    """
    if deps.asset_catalog is None:
        return "Published asset catalog is not available."
    try:
        result = get_asset_bundle_dict(deps.asset_catalog, bundle_id)
    except CallerInputError as exc:
        return str(exc)
    return json.dumps(result, indent=2)
