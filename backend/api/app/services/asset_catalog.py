"""The published bundles, loaded from their manifests and indexed for the
asset API.

Every manifest under app/data/assets/bundles/<accession>/ is checked on its
own and against the producer registry. At runtime a manifest that fails is
logged and left out, so one bad bundle can't take the API down; strict
loading, used by the tests over the shipped data, raises instead.
"""

import logging
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from app.models.assets import BundleManifest
from app.services.asset_registry import (
    ASSETS_DIR,
    ProducerRegistry,
    RegistryError,
    UnknownProducer,
    check_bundle,
    load_manifest,
    manifest_path,
)

logger = logging.getLogger(__name__)

BUNDLES_DIR = ASSETS_DIR / "bundles"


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
    urls = {}
    for file in [*manifest.files, manifest.ro_crate]:
        urls[file.filename] = file.url
        if file.index is not None:
            urls[file.index.filename] = file.index.url
    return urls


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
        by_producer: Dict[Tuple[str, str], List[BundleManifest]] = defaultdict(list)
        for manifest in manifests:
            if manifest.bundle_id in self._bundles:
                raise RegistryError(f"bundle {manifest.bundle_id} is listed twice")
            self._bundles[manifest.bundle_id] = manifest
            self._urls[manifest.bundle_id] = _file_urls(manifest)
            by_producer[(manifest.subject.assembly, manifest.producer.id)].append(
                manifest
            )

        # (accession, producer) -> its bundles, latest first.
        self._by_producer: Dict[Tuple[str, str], List[BundleManifest]] = {
            key: _newest_first(bundles) for key, bundles in by_producer.items()
        }
        # (accession, producer, version) -> that version's bundles, newest
        # first.
        self._by_version: Dict[Tuple[str, str, int], List[BundleManifest]] = (
            defaultdict(list)
        )
        for (accession, producer_id), bundles in self._by_producer.items():
            for manifest in bundles:
                key = (accession, producer_id, manifest.producer.version)
                self._by_version[key].append(manifest)
        # accession -> producer ids, sorted.
        self._producers: Dict[str, List[str]] = defaultdict(list)
        for accession, producer_id in sorted(self._by_producer):
            self._producers[accession].append(producer_id)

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
        paths = sorted(bundles_dir.rglob("*.json")) if bundles_dir.is_dir() else []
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

    def bundle(self, bundle_id: str) -> Optional[BundleManifest]:
        return self._bundles.get(bundle_id)

    def file_url(self, bundle_id: str, filename: str) -> Optional[str]:
        """The Galaxy URL of a file, index or RO-Crate in a bundle, by its
        filename."""
        return self._urls.get(bundle_id, {}).get(filename)

    def producers(self, accession: str) -> List[str]:
        """The ids of the producers with bundles for an assembly, sorted."""
        return list(self._producers.get(accession, []))

    def bundles(self, accession: str, producer_id: str) -> List[BundleManifest]:
        """A producer's bundles for an assembly, latest first."""
        return list(self._by_producer.get((accession, producer_id), []))

    def version_bundles(
        self, accession: str, producer_id: str, version: int
    ) -> List[BundleManifest]:
        """A producer version's bundles for an assembly, newest first. More
        than one when the version was re-run on other inputs."""
        return list(self._by_version.get((accession, producer_id, version), []))

    def latest(self, accession: str, producer_id: str) -> Optional[BundleManifest]:
        """The highest producer version's newest bundle for an assembly."""
        bundles = self._by_producer.get((accession, producer_id))
        return bundles[0] if bundles else None
