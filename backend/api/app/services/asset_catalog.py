"""The published bundles, loaded from their manifests and indexed for the
asset API.

Every manifest under app/data/assets/bundles/<accession>/ is checked on its
own and against the producer registry. At runtime a manifest that fails is
logged and left out, so one bad bundle can't take the API down; strict
loading, used by the tests over the shipped data, raises instead.

Bundles are grouped by their subject and producer: (assembly, producer,
compared assembly), the last None unless the producer compares two
assemblies. Latest and per-version lookups stay inside one group, so two
comparisons of an assembly are never mixed up. A comparison's group is
listed under both of its accessions.
"""

import logging
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from app.models.assets import (
    BundleManifest,
    BundleResponse,
    ResolvedFile,
    ResolvedIndexFile,
)
from app.services.asset_registry import (
    ProducerRegistry,
    RegistryError,
    UnknownProducer,
    check_bundle,
)
from app.services.asset_store import (
    BUNDLES_DIR,
    load_manifest,
    manifest_path,
    manifest_paths,
)

logger = logging.getLogger(__name__)

ASSETS_PREFIX = "/api/v1/assets"

# (assembly, producer, compared assembly or None): one group of bundles.
GroupKey = Tuple[str, str, Optional[str]]


def stable_url(bundle_id: str, filename: str, base_url: str = "") -> str:
    """The stable resolver URL of a file in a bundle (host-relative unless
    `base_url` is supplied)."""
    prefix = base_url.rstrip("/")
    return f"{prefix}{ASSETS_PREFIX}/files/bundles/{bundle_id}/{filename}"


def resolve_bundle(manifest: BundleManifest, *, base_url: str = "") -> BundleResponse:
    """Attach stable resolver URLs to every file, index, and RO-Crate in a bundle."""

    def resolve(file) -> ResolvedFile:
        index = None
        if file.index is not None:
            index = ResolvedIndexFile(
                **file.index.model_dump(),
                stable_url=stable_url(
                    manifest.bundle_id, file.index.filename, base_url=base_url
                ),
            )
        return ResolvedFile(
            **file.model_dump(exclude={"index"}),
            index=index,
            stable_url=stable_url(manifest.bundle_id, file.filename, base_url=base_url),
        )

    return BundleResponse(
        **manifest.model_dump(exclude={"files", "ro_crate"}),
        files=[resolve(f) for f in manifest.files],
        ro_crate=resolve(manifest.ro_crate),
    )


@dataclass(frozen=True)
class BundleGroup:
    """One producer's bundles with one subject, latest first."""

    producer: str
    assembly: str
    compared_to: Optional[str]
    bundles: List[BundleManifest]

    def side(self, accession: str) -> str:
        """Which of the subject's fields accession is: `assembly` or
        `compared_to`."""
        return "compared_to" if accession == self.compared_to else "assembly"


def _group_key(manifest: BundleManifest) -> GroupKey:
    subject = manifest.subject
    return (subject.assembly, manifest.producer.id, subject.compared_to)


def _newest_first(manifests: Iterable[BundleManifest]) -> List[BundleManifest]:
    """Highest producer version, then newest published; bundle id breaks
    ties so the order never depends on the filesystem's."""
    ordered = sorted(manifests, key=lambda m: m.bundle_id)
    return sorted(
        ordered,
        key=lambda m: (m.producer.version, m.published_at),
        reverse=True,
    )


def _file_urls(manifest: BundleManifest) -> Dict[str, str]:
    """Each filename the bundle publishes -- files, their indexes and the
    RO-Crate -- to its Galaxy URL. The manifest model guarantees the
    filenames are unique."""
    return {file.filename: file.url for file in manifest.published()}


# What load_bundle raises for a manifest that fails.
BUNDLE_ERRORS = (RegistryError, UnknownProducer, OSError)


def load_bundle(
    path: Path, bundles_dir: Path, registry: ProducerRegistry
) -> BundleManifest:
    """Load one manifest under bundles_dir and check it's where it belongs and
    publishes what its producer declares; raises one of BUNDLE_ERRORS."""
    manifest = load_manifest(path)
    expected = manifest_path(bundles_dir, manifest)
    if path != expected:
        raise RegistryError(f"{path}: should be at {expected}")
    check_bundle(
        manifest, registry.get(manifest.producer.id, manifest.producer.version)
    )
    return manifest


class AssetCatalog:
    """Published bundles, by bundle id, by assembly, and by producer."""

    def __init__(self, manifests: Iterable[BundleManifest]):
        self._bundles: Dict[str, BundleManifest] = {}
        self._urls: Dict[str, Dict[str, str]] = {}
        grouped: Dict[GroupKey, List[BundleManifest]] = defaultdict(list)
        for manifest in manifests:
            if manifest.bundle_id in self._bundles:
                raise RegistryError(f"bundle {manifest.bundle_id} is listed twice")
            self._bundles[manifest.bundle_id] = manifest
            self._urls[manifest.bundle_id] = _file_urls(manifest)
            grouped[_group_key(manifest)].append(manifest)

        # group -> its bundles, latest first.
        self._groups: Dict[GroupKey, List[BundleManifest]] = {
            key: _newest_first(bundles) for key, bundles in grouped.items()
        }
        # (assembly, producer, compared, version) -> that version's bundles,
        # newest first.
        self._by_version: Dict[
            Tuple[str, str, Optional[str], int], List[BundleManifest]
        ] = defaultdict(list)
        for key, bundles in self._groups.items():
            for manifest in bundles:
                self._by_version[(*key, manifest.producer.version)].append(manifest)
        # accession -> the groups listed under it: by producer, then those
        # it's the assembly of before those it's compared in, then by the
        # other accession.
        listed: Dict[str, List[Tuple[Tuple[str, int, str], GroupKey]]] = defaultdict(
            list
        )
        for key in self._groups:
            assembly, producer_id, compared_to = key
            listed[assembly].append(((producer_id, 0, compared_to or ""), key))
            if compared_to is not None:
                listed[compared_to].append(((producer_id, 1, assembly), key))
        self._listed: Dict[str, List[GroupKey]] = {
            accession: [key for _, key in sorted(entries)]
            for accession, entries in listed.items()
        }

    @classmethod
    def load(
        cls,
        bundles_dir: Path = BUNDLES_DIR,
        registry: Optional[ProducerRegistry] = None,
        strict: bool = False,
    ) -> "AssetCatalog":
        """Load every manifest in bundles_dir, which may be missing.

        Without a registry, the shipped one is loaded. Non-strict, a manifest
        that fails is logged and skipped, and a registry that fails to load
        leaves the catalog empty; strict, either raises, naming every
        manifest that failed.
        """
        if registry is None:
            try:
                registry = ProducerRegistry.load()
            except (RegistryError, OSError) as exc:
                if strict:
                    raise
                logger.error(
                    "Asset catalog is empty: the producer registry failed: %s", exc
                )
                return cls([])

        manifests = []
        failures = []
        paths = manifest_paths(bundles_dir)
        for path in paths:
            try:
                manifest = load_bundle(path, bundles_dir, registry)
            except BUNDLE_ERRORS as exc:
                failures.append(f"{path}: {exc}")
                continue
            manifests.append(manifest)

        if failures:
            if strict:
                raise RegistryError(
                    f"{len(failures)} invalid manifest(s):\n" + "\n".join(failures)
                )
            for failure in failures:
                logger.error("Skipping an invalid asset manifest: %s", failure)
        catalog = cls(manifests)
        logger.info("Asset catalog loaded: %d bundles", len(manifests))
        return catalog

    def __len__(self) -> int:
        return len(self._bundles)

    def is_available(self) -> bool:
        """Whether at least one published asset bundle is loaded."""
        return len(self._bundles) > 0

    def bundle(self, bundle_id: str) -> Optional[BundleManifest]:
        return self._bundles.get(bundle_id)

    def file_url(self, bundle_id: str, filename: str) -> Optional[str]:
        """The Galaxy URL of a file, index or RO-Crate in a bundle, by its
        filename."""
        return self._urls.get(bundle_id, {}).get(filename)

    def groups(self, accession: str) -> List[BundleGroup]:
        """Every group of bundles listed under an assembly: its own, and
        the comparisons it's in on either side."""
        groups = []
        for key in self._listed.get(accession, []):
            assembly, producer_id, compared_to = key
            groups.append(
                BundleGroup(
                    producer=producer_id,
                    assembly=assembly,
                    compared_to=compared_to,
                    bundles=list(self._groups[key]),
                )
            )
        return groups

    def bundles(
        self, accession: str, producer_id: str, compared_to: Optional[str] = None
    ) -> List[BundleManifest]:
        """A producer's bundles for an assembly, compared with compared_to
        (None for a producer that compares nothing), latest first."""
        return list(self._groups.get((accession, producer_id, compared_to), []))

    def version_bundles(
        self,
        accession: str,
        producer_id: str,
        version: int,
        compared_to: Optional[str] = None,
    ) -> List[BundleManifest]:
        """A producer version's bundles for an assembly, compared with
        compared_to, newest first. More than one when the version was re-run
        on other inputs."""
        key = (accession, producer_id, compared_to, version)
        return list(self._by_version.get(key, []))

    def latest(
        self, accession: str, producer_id: str, compared_to: Optional[str] = None
    ) -> Optional[BundleManifest]:
        """The highest producer version's newest bundle for an assembly,
        compared with compared_to."""
        bundles = self._groups.get((accession, producer_id, compared_to))
        return bundles[0] if bundles else None
