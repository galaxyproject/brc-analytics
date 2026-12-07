"""Shared Galaxy asset catalog tools for the Analysis Assistant and MCP server.

Reads published bundle manifests and their scalar `properties` directly from
the in-memory AssetCatalog -- zero Galaxy HTTP calls at query time.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from app.core.config import get_settings
from app.core.errors import CallerInputError
from app.models.assets import BundleManifest, is_accession
from app.services.asset_catalog import resolve_bundle

if TYPE_CHECKING:
    from app.services.asset_catalog import AssetCatalog
    from app.services.tools.catalog_tools import AssistantDeps

DEFAULT_ASSET_LIMIT = 50
MAX_ASSET_LIMIT = 200

# Viewers get direct Galaxy URLs; people and LLMs get stable resolver URLs
# (plan principle 5), so strip Galaxy dataset URLs/ids from tool responses.
_TOOL_BUNDLE_EXCLUDE: Dict[str, Any] = {
    "schema_version": True,
    "galaxy": True,
    "files": {"__all__": {"url": True, "dataset_id": True, "index": {"url": True}}},
    "ro_crate": {"url": True, "dataset_id": True, "index": True},
}
_LIST_BUNDLE_EXCLUDE: Dict[str, Any] = {**_TOOL_BUNDLE_EXCLUDE, "recipe": True}


def _check_accession(accession: str) -> str:
    if not is_accession(accession):
        raise CallerInputError(f"Not a valid assembly accession: '{accession}'")
    return accession


def _public_base_url(base_url: Optional[str]) -> str:
    if base_url is not None:
        return base_url.rstrip("/")
    return (get_settings().FRONTEND_URL or "").rstrip("/")


def _error_json(message: str, **extra: Any) -> str:
    return json.dumps({"error": message, **extra})


def _serialize_bundle(
    manifest: BundleManifest,
    *,
    include_recipe: bool = False,
    base_url: Optional[str] = None,
) -> Dict[str, Any]:
    resolved = resolve_bundle(manifest, base_url=_public_base_url(base_url))
    exclude = _TOOL_BUNDLE_EXCLUDE if include_recipe else _LIST_BUNDLE_EXCLUDE
    return resolved.model_dump(mode="json", exclude=exclude)


def list_assembly_assets_dict(
    asset_catalog: AssetCatalog,
    accession: str,
    *,
    producer: Optional[str] = None,
    limit: int = DEFAULT_ASSET_LIMIT,
    base_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Latest published asset bundle per producer/comparison for an assembly."""
    valid_accession = _check_accession(accession)
    clamped = max(1, min(limit, MAX_ASSET_LIMIT))
    groups = asset_catalog.groups(valid_accession)
    if producer:
        groups = [g for g in groups if g.producer == producer]
    total = len(groups)
    entries: List[Dict[str, Any]] = []
    for group in groups[:clamped]:
        latest = group.bundles[0]
        entry = _serialize_bundle(latest, include_recipe=False, base_url=base_url)
        entry["side"] = group.side(valid_accession)
        entry["bundle_count"] = len(group.bundles)
        if len(group.bundles) > 1:
            entry["older_bundle_ids"] = [b.bundle_id for b in group.bundles[1:]]
        entries.append(entry)
    return {
        "accession": valid_accession,
        "total": total,
        "count": len(entries),
        "truncated": total > len(entries),
        "assets": entries,
    }


def get_asset_bundle_dict(
    asset_catalog: AssetCatalog,
    bundle_id: str,
    *,
    base_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Full metadata, files, recipe inputs, and scalar properties for one bundle."""
    manifest = asset_catalog.bundle(bundle_id)
    if manifest is None:
        raise CallerInputError(f"No published asset bundle found with id '{bundle_id}'")
    return _serialize_bundle(manifest, include_recipe=True, base_url=base_url)


def list_assembly_assets(
    deps: AssistantDeps,
    accession: str,
    producer: Optional[str] = None,
    limit: int = DEFAULT_ASSET_LIMIT,
) -> str:
    """List published Galaxy-generated asset bundles for a genome assembly.

    Returns each producer's latest bundle for the assembly (including two-assembly
    comparisons like genome alignments or projected gene annotations), its
    downloadable files and RO-Crate at stable URLs, and any structured scalar
    metrics recorded in `properties` (for example Liftoff gene transfer counts,
    coverage, identity, and quality flags).

    Args:
        accession: the genome assembly accession (e.g. GCA_001599455.1)
        producer: optional producer id filter (e.g. annotation-liftover)
        limit: maximum bundles to return (default 50, max 200)
    """
    if deps.asset_catalog is None or not deps.asset_catalog.is_available():
        return _error_json("Published asset catalog is not available.", available=False)
    try:
        result = list_assembly_assets_dict(
            deps.asset_catalog, accession, producer=producer, limit=limit
        )
    except CallerInputError as exc:
        return _error_json(str(exc))
    return json.dumps(result, indent=2)


def get_asset_bundle(deps: AssistantDeps, bundle_id: str) -> str:
    """Get full details for one published Galaxy asset bundle by bundle_id.

    Returns the bundle's producer, subject, recipe inputs, downloadable files,
    Workflow Run RO-Crate URL, and structured scalar `properties`.

    Args:
        bundle_id: the bundle identifier returned by list_assembly_assets
    """
    if deps.asset_catalog is None or not deps.asset_catalog.is_available():
        return _error_json("Published asset catalog is not available.", available=False)
    try:
        result = get_asset_bundle_dict(deps.asset_catalog, bundle_id)
    except CallerInputError as exc:
        return _error_json(str(exc))
    return json.dumps(result, indent=2)
