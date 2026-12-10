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
from typing import Any, Callable, Dict, List, Optional

from pydantic import ValidationError

from app.models.assets import (
    BundleManifest,
    Subject,
    assembly_id_prefix,
    recipe_id_prefix,
)
from app.services.asset_registry import (
    ASSETS_DIR,
    RegistryError,
    format_validation_error,
)

BUNDLES_DIR = ASSETS_DIR / "bundles"
PANELS_SUBDIR = "panels"


def _root_dir(bundles_dir: Path, root_key: str, *, is_panel: bool = False) -> Path:
    if is_panel:
        return bundles_dir / PANELS_SUBDIR / root_key
    return bundles_dir / root_key


def subject_dir(bundles_dir: Path, subject: Subject) -> Path:
    """Directory holding manifests for subject:
    bundles_dir/<accession> or bundles_dir/panels/<panel_id>."""
    return _root_dir(bundles_dir, subject.root_key, is_panel=subject.is_panel)


def bundle_path(
    bundles_dir: Path, root_key: str, bundle: str, *, is_panel: bool = False
) -> Path:
    """Where a bundle's manifest belongs:
    bundles_dir/<accession>/<bundle_id>.json or
    bundles_dir/panels/<panel_id>/<bundle_id>.json."""
    return _root_dir(bundles_dir, root_key, is_panel=is_panel) / f"{bundle}.json"


def manifest_path(bundles_dir: Path, manifest: BundleManifest) -> Path:
    """Where a manifest belongs under bundles_dir."""
    return subject_dir(bundles_dir, manifest.subject) / f"{manifest.bundle_id}.json"


def manifest_paths(bundles_dir: Path) -> List[Path]:
    """Every manifest file under bundles_dir, sorted; none if it's missing.
    Lock files and partial writes are dotfiles that don't end in .json."""
    return sorted(bundles_dir.rglob("*.json")) if bundles_dir.is_dir() else []


def recipe_lock_path(
    bundles_dir: Path,
    producer_id: str,
    version: int,
    root_key: str,
    recipe: str,
    *,
    is_panel: bool = False,
) -> Path:
    """The lock a publish of this recipe holds: a dotfile, not .json, so
    nothing reading the bundles dir takes it for a manifest."""
    base = _root_dir(bundles_dir, root_key, is_panel=is_panel)
    return base / f".{producer_id}-v{version}-{recipe}.lock"


def load_manifest(path: Path) -> BundleManifest:
    """Load and check one manifest file, which must be named for its bundle."""
    try:
        # Bytes, not text: pydantic reports invalid UTF-8 as a ValidationError.
        manifest = BundleManifest.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        # Without the rejected values: a source refused for carrying a
        # credential mustn't come back in the error.
        raise RegistryError(f"{path}: {format_validation_error(exc)}") from exc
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
    *,
    is_panel: bool = False,
    subject: Optional[Subject] = None,
) -> List[Path]:
    """The manifests already published for a producer version run on these
    inputs for this assembly or panel, whatever Galaxy or invocation made them.

    Matched by filename and then by the manifest's own recipe hash. A
    manifest with the right name that doesn't load is counted too: better
    to refuse a publish than to miss that it's a duplicate. A directory
    that can't be read raises OSError, for the same reason.
    """
    panel_flag = subject.is_panel if subject is not None else is_panel
    root = subject.root_key if subject is not None else accession
    directory = _root_dir(bundles_dir, root, is_panel=panel_flag)
    prefix = recipe_id_prefix(producer_id, version, root, recipe)
    found = []
    for path in _named(directory, prefix):
        try:
            manifest = load_manifest(path)
        except (RegistryError, OSError):
            found.append(path)
            continue
        same = (
            manifest.producer.id,
            manifest.producer.version,
            manifest.subject.is_panel,
            manifest.subject.root_key,
            manifest.recipe.recipe_hash,
        ) == (producer_id, version, panel_flag, root, recipe)
        if same and (subject is None or manifest.subject == subject):
            found.append(path)
    return found


def _subject_manifests(
    bundles_dir: Path,
    subject: Subject,
    prefix: str,
    keep: Callable[[BundleManifest], bool],
) -> List[BundleManifest]:
    found: List[BundleManifest] = []
    for path in _named(subject_dir(bundles_dir, subject), prefix):
        manifest = load_manifest(path)
        if keep(manifest):
            found.append(manifest)
    return found


def _matches_upstream_subject(manifest_subject: Subject, target: Subject) -> bool:
    if target.panel is not None:
        return (
            manifest_subject.panel is not None
            and manifest_subject.panel.panel_id == target.panel.panel_id
            and manifest_subject.panel.membership_sha256
            == target.panel.membership_sha256
        )
    return manifest_subject == target


def manifests_for_subject(
    bundles_dir: Path, producer_id: str, version: int, subject: Subject
) -> List[BundleManifest]:
    """The manifests already published for a producer version about this
    subject (assembly, comparison, or panel), whatever inputs they were made
    from, oldest first.

    A manifest named for this producer version and subject root that doesn't
    load raises RegistryError rather than being skipped: it might be this
    subject's, and either guess could be wrong. For the same reason, a
    directory that can't be read raises OSError.
    """
    prefix = assembly_id_prefix(producer_id, version, subject.root_key)
    found = _subject_manifests(
        bundles_dir,
        subject,
        prefix,
        lambda m: (m.producer.id, m.producer.version, m.subject)
        == (producer_id, version, subject),
    )
    return sorted(found, key=lambda m: (m.published_at, m.bundle_id))


def manifests_for_producer(
    bundles_dir: Path, producer_id: str, subject: Subject
) -> List[BundleManifest]:
    """Published manifests of any version of `producer_id` for `subject`,
    ordered oldest/lowest-version first. For panel subjects, matches on
    `(panel_id, membership_sha256)` so upstream resolution rejects
    mixed-composition chains while tolerating cosmetic metadata edits."""
    prefix = f"{producer_id}-v"
    found = _subject_manifests(
        bundles_dir,
        subject,
        prefix,
        lambda m: m.producer.id == producer_id
        and _matches_upstream_subject(m.subject, subject),
    )
    return sorted(
        found, key=lambda m: (m.producer.version, m.published_at, m.bundle_id)
    )


def _dump_manifest(manifest: BundleManifest) -> str:
    """Serialize a manifest cleanly, keeping schema_version 1 byte-identical to
    earlier manifests by omitting empty/absent v2 and optional fields."""
    exclude: Dict[str, Any] = {}
    if manifest.subject.is_panel:
        exclude["subject"] = {"assembly", "compared_to"}
    else:
        subject_excl = {"panel"}
        if manifest.subject.compared_to is None:
            subject_excl.add("compared_to")
        exclude["subject"] = subject_excl
    recipe_excl: Dict[str, Any] = {}
    if not manifest.recipe.collections:
        recipe_excl["collections"] = True
    if not manifest.recipe.parameters:
        recipe_excl["parameters"] = True
    if not manifest.recipe.omitted_inputs:
        recipe_excl["omitted_inputs"] = True
    no_upstream = {
        label: {"upstream_bundle_id"}
        for label, inp in manifest.recipe.inputs.items()
        if inp.upstream_bundle_id is None
    }
    if no_upstream:
        recipe_excl["inputs"] = no_upstream
    if recipe_excl:
        exclude["recipe"] = recipe_excl
    if manifest.properties is None:
        exclude["properties"] = True
    return manifest.model_dump_json(indent=2, exclude=exclude or None) + "\n"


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
    text = _dump_manifest(manifest)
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
