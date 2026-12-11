"""Checking that published bundles are still what their manifests say, as
the public sees them.

Every file, index and RO-Crate a manifest lists must answer an anonymous
HEAD with 200 and its recorded size; a deep check also downloads each one
and compares its sha256. A file made private, purged or changed shows up
here before a viewer trips over it. No key is involved on purpose: the
check sees what anyone would. Each manifest is also checked against the
producer registry, as the catalog does at startup.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from app.models.assets import BundleManifest
from app.services.asset_catalog import (
    BUNDLE_ERRORS,
    _check_upstream_link_errors,
    load_bundle,
)
from app.services.asset_galaxy import AnonymousAccessError, AnonymousClient
from app.services.asset_panels import PanelRegistry
from app.services.asset_registry import ASSETS_DIR, ProducerRegistry, RegistryError
from app.services.asset_store import BUNDLES_DIR, manifest_paths


@dataclass(frozen=True)
class Problem:
    """One thing wrong: in a bundle (or a path, when there's no bundle to
    name), optionally in one of its files."""

    where: str
    message: str
    filename: Optional[str] = None

    def __str__(self) -> str:
        if self.filename is None:
            return f"{self.where}: {self.message}"
        return f"{self.where} {self.filename}: {self.message}"


@dataclass
class CheckReport:
    deep: bool = False
    bundles: int = 0
    files: int = 0
    problems: List[Problem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def summary(self) -> str:
        kind = "deep-checked" if self.deep else "checked"
        bundles = "bundle" if self.bundles == 1 else "bundles"
        files = "file" if self.files == 1 else "files"
        found = (
            "no problems"
            if self.ok
            else f"{len(self.problems)} problem{'' if len(self.problems) == 1 else 's'}"
        )
        return f"{kind} {self.bundles} {bundles}, {self.files} {files}: {found}"


def _one_line(exc: BaseException) -> str:
    # Pydantic's validation errors span several lines; a report line can't.
    lines = (line.strip() for line in str(exc).splitlines())
    return "; ".join(line for line in lines if line)


def check_file(
    client: AnonymousClient, url: str, size: int, sha256: str, deep: bool = False
) -> Optional[str]:
    """What's wrong with one published file, or None if nothing is."""
    try:
        problem = client.size_problem(url, size)
    except AnonymousAccessError as exc:
        return str(exc)
    if problem is not None or not deep:
        return problem

    try:
        digest, downloaded = client.digest(url)
    except AnonymousAccessError as exc:
        return str(exc)
    if downloaded != size:
        return f"downloaded {downloaded} bytes, the manifest says {size}"
    if digest != sha256:
        return f"sha256 is {digest}, the manifest says {sha256}"
    return None


def check_bundles(
    client: AnonymousClient,
    bundles_dir: Path = BUNDLES_DIR,
    registry: Optional[ProducerRegistry] = None,
    bundle_id: Optional[str] = None,
    deep: bool = False,
    panels: Optional[PanelRegistry] = None,
) -> CheckReport:
    """Check every manifest in bundles_dir, or only bundle_id's, and every
    file each one publishes. Never raises for a bad manifest, an
    unreachable Galaxy or a missing file; each is a problem in the report.
    Without registries, the shipped ones are loaded."""
    report = CheckReport(deep=deep)
    if registry is None:
        try:
            registry = ProducerRegistry.load()
        except (RegistryError, OSError) as exc:
            report.problems.append(Problem("producer registry", _one_line(exc)))
            return report
    if panels is None:
        try:
            panels = PanelRegistry.load(ASSETS_DIR)
        except (RegistryError, OSError) as exc:
            report.problems.append(Problem("panel registry", _one_line(exc)))
            return report
    if not bundles_dir.is_dir():
        report.problems.append(Problem(str(bundles_dir), "no such directory"))
        return report

    paths = manifest_paths(bundles_dir)
    target_paths = paths
    if bundle_id is not None:
        # By filename, so a manifest too broken to load is still found.
        target_paths = [path for path in paths if path.stem == bundle_id]
        if not target_paths:
            report.problems.append(
                Problem(bundle_id, f"no manifest for it in {bundles_dir}")
            )
            return report

    loaded_by_path: Dict[Path, BundleManifest] = {}
    load_errors: Dict[Path, str] = {}
    for path in paths:
        try:
            loaded_by_path[path] = load_bundle(path, bundles_dir, registry, panels)
        except BUNDLE_ERRORS as exc:
            load_errors[path] = _one_line(exc)

    _, upstream_errors = _check_upstream_link_errors(
        list(loaded_by_path.values()), registry
    )

    for path in target_paths:
        report.bundles += 1
        if path in load_errors:
            report.problems.append(
                Problem(path.stem, f"invalid manifest: {load_errors[path]}")
            )
            continue
        manifest = loaded_by_path[path]
        upstream_err = upstream_errors.get(manifest.bundle_id)
        if upstream_err is not None:
            report.problems.append(
                Problem(manifest.bundle_id, f"invalid manifest: {upstream_err}")
            )
            continue
        for file in manifest.published():
            report.files += 1
            message = check_file(client, file.url, file.size, file.sha256, deep=deep)
            if message is not None:
                report.problems.append(
                    Problem(manifest.bundle_id, message, filename=file.filename)
                )
    return report
