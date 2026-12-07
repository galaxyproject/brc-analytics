"""The bundles directory: where each bundle's manifest lives, and reading
and writing manifests there.

A manifest is JSON at `<bundles dir>/<accession>/<bundle_id>.json`, named for
its bundle; the shipped directory is app/data/assets/bundles/. A publish in
progress holds a lock file beside its assembly's manifests. Everything that
knows this layout is here, so keeping bundles somewhere else means changing
this module and nothing that reads or publishes them.
"""

import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from app.models.assets import (
    BundleManifest,
    Subject,
    assembly_id_prefix,
    recipe_id_prefix,
)
from app.services.asset_registry import ASSETS_DIR, RegistryError

BUNDLES_DIR = ASSETS_DIR / "bundles"


def bundle_path(bundles_dir: Path, accession: str, bundle: str) -> Path:
    """Where a bundle's manifest belongs:
    bundles_dir/<accession>/<bundle_id>.json."""
    return bundles_dir / accession / f"{bundle}.json"


def manifest_path(bundles_dir: Path, manifest: BundleManifest) -> Path:
    """Where a manifest belongs: bundles_dir/<accession>/<bundle_id>.json."""
    return bundle_path(bundles_dir, manifest.subject.assembly, manifest.bundle_id)


def manifest_paths(bundles_dir: Path) -> List[Path]:
    """Every manifest file under bundles_dir, sorted; none if it's missing.
    Lock files and partial writes are dotfiles that don't end in .json."""
    return sorted(bundles_dir.rglob("*.json")) if bundles_dir.is_dir() else []


def recipe_lock_path(
    bundles_dir: Path,
    producer_id: str,
    version: int,
    accession: str,
    recipe: str,
    subject: Optional[Subject] = None,
) -> Path:
    """The lock a publish of this recipe holds: a dotfile, not .json, so
    nothing reading the bundles dir takes it for a manifest. Gene-scoped and
    comparison subjects include a discriminator so distinct subjects with
    identical inputs don't collide on one lock."""
    suffix = ""
    if subject is not None:
        if subject.gene is not None:
            suffix = f"-{subject.gene.gene_uid}"
        elif subject.compared_to is not None:
            suffix = f"-vs-{subject.compared_to}"
    return bundles_dir / accession / f".{producer_id}-v{version}-{recipe}{suffix}.lock"


def load_manifest(path: Path) -> BundleManifest:
    """Load and check one manifest file, which must be named for its bundle."""
    try:
        # Bytes, not text: pydantic reports invalid UTF-8 as a ValidationError.
        manifest = BundleManifest.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        # Without the rejected values: a source refused for carrying a
        # credential mustn't come back in the error.
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
            for error in exc.errors(include_input=False, include_url=False)
        )
        raise RegistryError(f"{path}: {problems}") from exc
    if path.name != f"{manifest.bundle_id}.json":
        raise RegistryError(f"{path}: should be named {manifest.bundle_id}.json")
    return manifest


def _named(directory: Path, prefix: str) -> List[Path]:
    """The manifests in an assembly's directory whose names start with
    prefix, sorted; none if there's no directory. One that can't be read
    raises OSError, since what it holds is unknown (is_dir and glob would
    take it for an empty one)."""
    try:
        with os.scandir(directory) as entries:
            names = sorted(entry.name for entry in entries)
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [
        directory / name
        for name in names
        if name.startswith(prefix) and name.endswith(".json")
    ]


def manifests_for_recipe(
    bundles_dir: Path,
    producer_id: str,
    version: int,
    accession: str,
    recipe: str,
    subject: Optional[Subject] = None,
) -> List[Path]:
    """The manifests already published for a producer version run on these
    inputs for this assembly (and, when given, this exact subject), whatever
    Galaxy or invocation made them.

    Matched by filename and then by the manifest's own recipe hash. A
    manifest with the right name that doesn't load is counted too: better
    to refuse a publish than to miss that it's a duplicate. A directory
    that can't be read raises OSError, for the same reason.
    """
    prefix = recipe_id_prefix(producer_id, version, accession, recipe)
    found = []
    for path in _named(bundles_dir / accession, prefix):
        try:
            manifest = load_manifest(path)
        except (RegistryError, OSError):
            found.append(path)
            continue
        same = (
            manifest.producer.id,
            manifest.producer.version,
            manifest.subject.assembly,
            manifest.recipe.recipe_hash,
        ) == (producer_id, version, accession, recipe)
        if same and (subject is None or manifest.subject == subject):
            found.append(path)
    return found


def manifests_for_subject(
    bundles_dir: Path, producer_id: str, version: int, subject: Subject
) -> List[BundleManifest]:
    """The manifests already published for a producer version about this
    subject (the assembly, and the compared one for a comparison), whatever
    inputs they were made from, oldest first.

    A manifest named for this producer version and assembly that doesn't
    load raises RegistryError rather than being skipped: it might be this
    subject's, and either guess could be wrong. For the same reason, a
    directory that can't be read raises OSError.
    """
    prefix = assembly_id_prefix(producer_id, version, subject.assembly)
    found = []
    for path in _named(bundles_dir / subject.assembly, prefix):
        manifest = load_manifest(path)
        same = (
            manifest.producer.id,
            manifest.producer.version,
            manifest.subject,
        ) == (producer_id, version, subject)
        if same:
            found.append(manifest)
    return sorted(found, key=lambda m: m.published_at)


def write_manifest(manifest: BundleManifest, path: Path) -> Path:
    """Write a new manifest, all at once, never over an existing one.

    Readers see no file or the whole file. If a manifest is already at path,
    even one written by another publisher a moment ago, this raises
    FileExistsError and leaves it alone: a bundle id names one publication,
    and the site and RO-Crates cite its URLs.
    """
    if path.name != f"{manifest.bundle_id}.json":
        raise RegistryError(f"{path}: should be named {manifest.bundle_id}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    # compared_to, gene and properties are left out, not null, when absent, so
    # a manifest without them is written identically to earlier schema_version 1
    # manifests.
    exclude: Dict[str, Any] = {}
    unset_subject = {
        name
        for name in ("compared_to", "gene")
        if getattr(manifest.subject, name) is None
    }
    if unset_subject:
        exclude["subject"] = unset_subject
    if manifest.properties is None:
        exclude["properties"] = True
    text = manifest.model_dump_json(indent=2, exclude=exclude or None) + "\n"
    # In the target's directory, so the link stays on one filesystem.
    fd, name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".partial"
    )
    partial = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        # mkstemp makes it 0600; manifests ship with the code and are read
        # by other users.
        partial.chmod(0o644)
        # Unlike os.replace, os.link fails if path exists, and checks and
        # creates in one step, so two publishers can't both win.
        os.link(partial, path)
    finally:
        partial.unlink(missing_ok=True)
    return path
