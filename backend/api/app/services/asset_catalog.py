"""The published bundles, loaded from their manifests and indexed for the
asset API.

Every manifest under app/data/assets/bundles/<accession>/ or
app/data/assets/bundles/panels/<panel_id>/ is checked on its own and against
the producer and panel registries. At runtime a manifest that fails is logged
and left out, so one bad bundle can't take the API down; strict loading, used
by the tests over the shipped data, raises instead.

Bundles are grouped by tagged subject keys:
- ("assembly", assembly, producer, compared_to): assembly and comparison
  bundles, listed under both accessions for comparisons.
- ("panel", panel_id, producer): comparative panel bundles, indexed by panel
  and cross-indexed from member assemblies without bloating assembly
  `producers` listings.
"""

import logging
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Literal, Optional, Set, Tuple, Union

from app.models.assets import (
    BUNDLE_OUTPUT_SOURCE,
    BundleManifest,
    DatasetProducerInput,
    PanelDefinition,
    Producer,
)
from app.services.asset_panels import PanelRegistry, UnknownPanel
from app.services.asset_registry import (
    ASSETS_DIR,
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

# Tagged group keys keep assembly and panel subjects completely disjoint.
AssemblyGroupKey = Tuple[Literal["assembly"], str, str, Optional[str]]
PanelGroupKey = Tuple[Literal["panel"], str, str]
GroupKey = Union[AssemblyGroupKey, PanelGroupKey]


@dataclass(frozen=True)
class BundleGroup:
    """One producer's bundles for one assembly or assembly pair, latest first."""

    producer: str
    assembly: str
    compared_to: Optional[str]
    bundles: List[BundleManifest]

    def side(self, accession: str) -> str:
        """Which of the subject's fields accession is: `assembly` or
        `compared_to`."""
        return "compared_to" if accession == self.compared_to else "assembly"


@dataclass(frozen=True)
class PanelBundleGroup:
    """One producer's bundles for one comparative panel, latest first."""

    producer: str
    panel_id: str
    bundles: List[BundleManifest]


def _group_key(manifest: BundleManifest) -> GroupKey:
    subject = manifest.subject
    if subject.panel is not None:
        return ("panel", subject.panel.panel_id, manifest.producer.id)
    assert subject.assembly is not None
    return ("assembly", subject.assembly, manifest.producer.id, subject.compared_to)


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
BUNDLE_ERRORS = (RegistryError, UnknownProducer, UnknownPanel, OSError)


def load_bundle(
    path: Path,
    bundles_dir: Path,
    registry: ProducerRegistry,
    panels: Optional[PanelRegistry] = None,
) -> BundleManifest:
    """Load one manifest under bundles_dir and check it's where it belongs and
    publishes what its producer declares; raises one of BUNDLE_ERRORS."""
    manifest = load_manifest(path)
    expected = manifest_path(bundles_dir, manifest)
    if path != expected:
        raise RegistryError(f"{path}: should be at {expected}")
    if manifest.subject.panel is not None:
        panel_registry = (
            panels if panels is not None else PanelRegistry.load(ASSETS_DIR)
        )
        panel_registry.get(manifest.subject.panel.panel_id)
    check_bundle(
        manifest, registry.get(manifest.producer.id, manifest.producer.version)
    )
    return manifest


def _check_upstream_link_errors(
    manifests: List[BundleManifest],
    registry: ProducerRegistry,
) -> Tuple[List[BundleManifest], Dict[str, str]]:
    """Verify bundle_output inputs point at a loaded upstream bundle on the
    same panel with matching producer, role, sha256, size, and
    membership_sha256. Returns (valid_manifests, {bundle_id: error_msg})."""
    producers_by_bundle: Dict[str, Producer] = {}
    errors: Dict[str, str] = {}
    valid: Dict[str, BundleManifest] = {}
    for manifest in manifests:
        try:
            producers_by_bundle[manifest.bundle_id] = registry.get(
                manifest.producer.id, manifest.producer.version
            )
            valid[manifest.bundle_id] = manifest
        except UnknownProducer as exc:
            errors[manifest.bundle_id] = str(exc)

    # Repeat until fixed point so a downstream bundle depending on an invalid
    # upstream bundle is also dropped.
    while True:
        dropped: List[str] = []
        for b_id, manifest in sorted(valid.items()):
            producer = producers_by_bundle[b_id]
            error = _upstream_error(manifest, producer, valid)
            if error is not None:
                errors[b_id] = error
                dropped.append(b_id)
        if not dropped:
            break
        for b_id in dropped:
            valid.pop(b_id, None)

    return [m for m in manifests if m.bundle_id in valid], errors


def _check_upstream_links(
    manifests: List[BundleManifest],
    registry: ProducerRegistry,
) -> Tuple[List[BundleManifest], List[str]]:
    valid, errors = _check_upstream_link_errors(manifests, registry)
    return valid, [f"bundle {b_id}: {err}" for b_id, err in sorted(errors.items())]


def _upstream_error(
    manifest: BundleManifest,
    producer: Producer,
    loaded: Dict[str, BundleManifest],
) -> Optional[str]:
    for spec in producer.inputs:
        if (
            not isinstance(spec, DatasetProducerInput)
            or spec.source != BUNDLE_OUTPUT_SOURCE
        ):
            continue
        if spec.label in manifest.recipe.omitted_inputs:
            continue
        recorded = manifest.recipe.inputs.get(spec.label)
        if recorded is None:
            return f"input {spec.label} is missing from recipe.inputs"
        upstream_id = recorded.upstream_bundle_id
        if upstream_id is None:
            return f"input {spec.label} is missing upstream_bundle_id"
        upstream = loaded.get(upstream_id)
        if upstream is None:
            return (
                f"input {spec.label} references unknown upstream bundle {upstream_id}"
            )
        if upstream.producer.id != spec.upstream_producer:
            return (
                f"input {spec.label} expects upstream producer "
                f"{spec.upstream_producer}, got {upstream.producer.id}"
            )
        if manifest.subject.panel is not None:
            if upstream.subject.panel is None:
                return (
                    f"input {spec.label} upstream bundle {upstream_id} is not a panel"
                )
            if upstream.subject.panel.panel_id != manifest.subject.panel.panel_id:
                return (
                    f"input {spec.label} upstream bundle {upstream_id} belongs to "
                    f"panel {upstream.subject.panel.panel_id}, not "
                    f"{manifest.subject.panel.panel_id}"
                )
            if (
                upstream.subject.panel.membership_sha256
                != manifest.subject.panel.membership_sha256
            ):
                return (
                    f"input {spec.label} upstream bundle {upstream_id} has a "
                    "different panel membership_sha256 (mixed-composition chain)"
                )
        matched_file = next(
            (f for f in upstream.files if f.role == spec.upstream_role), None
        )
        if matched_file is None:
            return (
                f"input {spec.label} upstream bundle {upstream_id} has no "
                f"{spec.upstream_role} output"
            )
        if (matched_file.sha256, matched_file.size) != (
            recorded.sha256,
            recorded.size,
        ):
            return (
                f"input {spec.label} ({recorded.sha256}, {recorded.size} bytes) "
                f"doesn't match upstream {upstream_id} {spec.upstream_role} "
                f"({matched_file.sha256}, {matched_file.size} bytes)"
            )
    return None


class AssetCatalog:
    """Published bundles, by bundle id, by assembly, by panel, and by producer."""

    def __init__(
        self,
        manifests: Iterable[BundleManifest],
        panels: Optional[PanelRegistry] = None,
    ):
        self._panels: PanelRegistry = (
            panels if panels is not None else PanelRegistry([])
        )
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
        # (group key + version) -> that version's bundles, newest first.
        self._by_version: Dict[Tuple[GroupKey, int], List[BundleManifest]] = (
            defaultdict(list)
        )
        for key, bundles in self._groups.items():
            for manifest in bundles:
                self._by_version[(key, manifest.producer.version)].append(manifest)

        # accession -> assembly/comparison groups listed under it.
        listed: Dict[str, List[Tuple[Tuple[str, int, str], AssemblyGroupKey]]] = (
            defaultdict(list)
        )
        # panel_id -> producer_id -> PanelGroupKey.
        self._panel_groups: Dict[str, Dict[str, PanelGroupKey]] = defaultdict(dict)
        assembly_panel_sets: Dict[str, Set[str]] = defaultdict(set)

        for key in self._groups:
            if key[0] == "panel":
                _, panel_id, producer_id = key
                self._panel_groups[panel_id][producer_id] = key
                latest_panel = self._groups[key][0].subject.panel
                assert latest_panel is not None
                for member in latest_panel.members:
                    assembly_panel_sets[member.accession].add(panel_id)
                continue
            _, assembly, producer_id, compared_to = key
            listed[assembly].append(((producer_id, 0, compared_to or ""), key))
            if compared_to is not None:
                listed[compared_to].append(((producer_id, 1, assembly), key))

        # Also cross-index member assemblies from current PanelDefinitions for
        # any panel that has at least one published bundle.
        for panel_id in self._panel_groups:
            if panel_id in self._panels:
                for member in self._panels.get(panel_id).members:
                    assembly_panel_sets[member.accession].add(panel_id)

        self._listed: Dict[str, List[AssemblyGroupKey]] = {
            accession: [key for _, key in sorted(entries)]
            for accession, entries in listed.items()
        }
        self._assembly_panels: Dict[str, List[str]] = {
            accession: sorted(panel_ids)
            for accession, panel_ids in assembly_panel_sets.items()
        }

    @classmethod
    def load(
        cls,
        bundles_dir: Path = BUNDLES_DIR,
        registry: Optional[ProducerRegistry] = None,
        panels: Optional[PanelRegistry] = None,
        strict: bool = False,
    ) -> "AssetCatalog":
        """Load every manifest in bundles_dir, which may be missing.

        Without a registry or panel registry, the shipped ones are loaded.
        Non-strict, a manifest that fails is logged and skipped, and a
        registry that fails to load leaves the catalog empty; strict, either
        raises, naming every manifest that failed.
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
        if panels is None:
            try:
                panels = PanelRegistry.load(ASSETS_DIR, strict=strict)
            except (RegistryError, OSError) as exc:
                if strict:
                    raise
                logger.error(
                    "Panel registry failed; panel bundles will be skipped: %s", exc
                )
                panels = PanelRegistry([])

        manifests = []
        failures = []
        paths = manifest_paths(bundles_dir)
        for path in paths:
            try:
                manifest = load_bundle(path, bundles_dir, registry, panels)
            except BUNDLE_ERRORS as exc:
                failures.append(f"{path}: {exc}")
                continue
            manifests.append(manifest)

        manifests, upstream_failures = _check_upstream_links(manifests, registry)
        failures.extend(upstream_failures)

        if failures:
            if strict:
                raise RegistryError(
                    f"{len(failures)} invalid manifest(s):\n" + "\n".join(failures)
                )
            for failure in failures:
                logger.error("Skipping an invalid asset manifest: %s", failure)
        catalog = cls(manifests, panels=panels)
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

    def groups(self, accession: str) -> List[BundleGroup]:
        """Every group of bundles listed under an assembly: its own, and
        the comparisons it's in on either side."""
        groups = []
        for key in self._listed.get(accession, []):
            _, assembly, producer_id, compared_to = key
            groups.append(
                BundleGroup(
                    producer=producer_id,
                    assembly=assembly,
                    compared_to=compared_to,
                    bundles=list(self._groups[key]),
                )
            )
        return groups

    def _bundles_for(self, key: GroupKey) -> List[BundleManifest]:
        return list(self._groups.get(key, []))

    def _version_bundles_for(self, key: GroupKey, version: int) -> List[BundleManifest]:
        return list(self._by_version.get((key, version), []))

    def _latest_for(self, key: GroupKey) -> Optional[BundleManifest]:
        bundles = self._groups.get(key)
        return bundles[0] if bundles else None

    def bundles(
        self, accession: str, producer_id: str, compared_to: Optional[str] = None
    ) -> List[BundleManifest]:
        """A producer's bundles for an assembly, compared with compared_to
        (None for a producer that compares nothing), latest first."""
        return self._bundles_for(("assembly", accession, producer_id, compared_to))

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
        return self._version_bundles_for(
            ("assembly", accession, producer_id, compared_to), version
        )

    def latest(
        self, accession: str, producer_id: str, compared_to: Optional[str] = None
    ) -> Optional[BundleManifest]:
        """The highest producer version's newest bundle for an assembly,
        compared with compared_to."""
        return self._latest_for(("assembly", accession, producer_id, compared_to))

    # Panel queries

    def panel_definition(self, panel_id: str) -> Optional[PanelDefinition]:
        """Registered panel definition for panel_id, or None."""
        return self._panels.get(panel_id) if panel_id in self._panels else None

    def published_panel_ids(self) -> List[str]:
        """Sorted ids of panels with at least one published bundle."""
        return sorted(self._panel_groups)

    def panel_groups(self, panel_id: str) -> List[PanelBundleGroup]:
        """Every producer's bundles for a panel, ordered by producer id."""
        by_producer = self._panel_groups.get(panel_id, {})
        return [
            PanelBundleGroup(
                producer=producer_id,
                panel_id=panel_id,
                bundles=list(self._groups[by_producer[producer_id]]),
            )
            for producer_id in sorted(by_producer)
        ]

    def panel_bundles(self, panel_id: str, producer_id: str) -> List[BundleManifest]:
        """A producer's bundles for a panel, latest first."""
        return self._bundles_for(("panel", panel_id, producer_id))

    def panel_version_bundles(
        self, panel_id: str, producer_id: str, version: int
    ) -> List[BundleManifest]:
        """A producer version's bundles for a panel, newest first."""
        return self._version_bundles_for(("panel", panel_id, producer_id), version)

    def panel_latest(self, panel_id: str, producer_id: str) -> Optional[BundleManifest]:
        """The highest producer version's newest bundle for a panel."""
        return self._latest_for(("panel", panel_id, producer_id))

    def assembly_panels(self, accession: str) -> List[str]:
        """Sorted ids of published panels that include accession."""
        return list(self._assembly_panels.get(accession, []))

    def is_current_composition(self, manifest: BundleManifest) -> bool:
        """Whether a panel bundle's snapshotted membership_sha256 matches the
        panel's current registry YAML definition."""
        panel = manifest.subject.panel
        if panel is None:
            return True
        definition = self.panel_definition(panel.panel_id)
        if definition is None:
            return False
        return panel.membership_sha256 == definition.membership_sha256
