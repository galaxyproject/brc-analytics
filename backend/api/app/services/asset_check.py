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
from typing import Iterator, List, Optional, Tuple

import httpx

from app.models.assets import BundleManifest
from app.services.asset_catalog import BUNDLE_ERRORS, BUNDLES_DIR, load_bundle
from app.services.asset_publisher import AnonymousAccessError, AnonymousClient
from app.services.asset_registry import ProducerRegistry, RegistryError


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


def _published_files(
    manifest: BundleManifest,
) -> Iterator[Tuple[str, str, int, str]]:
    """Every file, index and the RO-Crate: filename, URL, size, sha256."""
    for file in [*manifest.files, manifest.ro_crate]:
        yield file.filename, file.url, file.size, file.sha256
        if file.index is not None:
            index = file.index
            yield index.filename, index.url, index.size, index.sha256


def check_file(
    client: AnonymousClient, url: str, size: int, sha256: str, deep: bool = False
) -> Optional[str]:
    """What's wrong with one published file, or None if nothing is."""
    try:
        head = client.head(url)
    # HTTPError too: a redirect loop isn't a TransportError.
    except (AnonymousAccessError, httpx.HTTPError) as exc:
        return str(exc)
    if head.status_code != 200:
        return f"anonymous HEAD {url} -> {head.status_code}"
    length = head.headers.get("content-length")
    if length is None:
        return f"anonymous HEAD {url} gives no Content-Length"
    try:
        head_size = int(length)
    except ValueError:
        return f"anonymous HEAD {url} gives Content-Length {length!r}"
    if head_size != size:
        return f"size is {head_size} bytes, the manifest says {size}"
    if not deep:
        return None

    try:
        digest, downloaded = client.digest(url)
    except (AnonymousAccessError, httpx.HTTPError) as exc:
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
) -> CheckReport:
    """Check every manifest in bundles_dir, or only bundle_id's, and every
    file each one publishes. Never raises for a bad manifest, an
    unreachable Galaxy or a missing file; each is a problem in the report.
    Without a registry, the shipped one is loaded."""
    report = CheckReport(deep=deep)
    if registry is None:
        try:
            registry = ProducerRegistry.load()
        except (RegistryError, OSError) as exc:
            report.problems.append(Problem("producer registry", _one_line(exc)))
            return report
    if not bundles_dir.is_dir():
        report.problems.append(Problem(str(bundles_dir), "no such directory"))
        return report

    paths = sorted(bundles_dir.rglob("*.json"))
    if bundle_id is not None:
        # By filename, so a manifest too broken to load is still found.
        paths = [path for path in paths if path.stem == bundle_id]
        if not paths:
            report.problems.append(
                Problem(bundle_id, f"no manifest for it in {bundles_dir}")
            )
            return report

    for path in paths:
        report.bundles += 1
        try:
            manifest = load_bundle(path, bundles_dir, registry)
        except BUNDLE_ERRORS as exc:
            report.problems.append(
                Problem(path.stem, f"invalid manifest: {_one_line(exc)}")
            )
            continue
        for filename, url, size, sha256 in _published_files(manifest):
            report.files += 1
            message = check_file(client, url, size, sha256, deep=deep)
            if message is not None:
                report.problems.append(
                    Problem(manifest.bundle_id, message, filename=filename)
                )
    return report
