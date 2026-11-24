"""The producer registry, and reading and writing bundle manifests.

Producers are YAML files in app/data/assets/producers/, one per producer
version, named `<id>-v<version>.yml`. Each names a gxformat2 workflow under
app/data/assets/; loading checks that the workflow is there and declares the
inputs and outputs the producer relies on. Manifests are JSON, one per bundle,
at app/data/assets/bundles/<accession>/<bundle_id>.json.
"""

import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import yaml
from pydantic import ValidationError

from app.models.assets import (
    BundleManifest,
    Producer,
    bundle_id,
    recipe_hash,
    run_hash,
)

ASSETS_DIR = Path(__file__).resolve().parents[1] / "data" / "assets"

# Re-exported so callers building a manifest need only this module.
__all__ = [
    "ASSETS_DIR",
    "ProducerRegistry",
    "RegistryError",
    "UnknownProducer",
    "bundle_id",
    "check_bundle",
    "load_manifest",
    "manifests_for_recipe",
    "load_producer",
    "manifest_path",
    "pinned_tools",
    "recipe_hash",
    "run_hash",
    "workflow_labels",
    "write_manifest",
]


class RegistryError(ValueError):
    """A producer, its workflow or a manifest is invalid."""


class UnknownProducer(LookupError):
    """No producer is registered under that id and version."""


def _read_yaml(path: Path) -> Any:
    # UnicodeError too: it isn't a YAMLError, and the catalog only falls back
    # to empty on a RegistryError.
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except UnicodeError as exc:
        raise RegistryError(f"{path}: not UTF-8: {exc}") from exc
    except yaml.YAMLError as exc:
        raise RegistryError(f"{path}: not valid YAML: {exc}") from exc


def _labels(section: Any, path: Path, name: str) -> Set[str]:
    """The labels a gxformat2 `inputs` or `outputs` section declares.

    gxformat2 allows a mapping keyed by label or a list of entries carrying
    `label` or `id`.
    """
    if section is None:
        return set()
    if isinstance(section, dict):
        labels = set()
        for key, entry in section.items():
            label = entry.get("label") if isinstance(entry, dict) else None
            labels.add(str(label or key))
        return labels
    if isinstance(section, list):
        labels = set()
        for entry in section:
            label = None
            if isinstance(entry, dict):
                label = entry.get("label") or entry.get("id")
            elif isinstance(entry, str):
                label = entry
            if not label:
                raise RegistryError(f"{path}: an entry in {name} has no label")
            labels.add(str(label))
        return labels
    raise RegistryError(f"{path}: {name} is neither a mapping nor a list")


def _steps(document: Any, path: Path) -> List[Any]:
    steps = document.get("steps")
    if steps is None:
        return []
    if isinstance(steps, dict):
        return list(steps.values())
    if isinstance(steps, list):
        return steps
    raise RegistryError(f"{path}: steps is neither a mapping nor a list")


def pinned_tools(document: Any, path: Path) -> Dict[str, Optional[str]]:
    """The tool ids a gxformat2 workflow's steps run, each with the version
    it pins (None if it pins none)."""
    tools: Dict[str, Optional[str]] = {}
    for step in _steps(document, path):
        if isinstance(step, dict) and step.get("tool_id"):
            version = step.get("tool_version")
            tools[str(step["tool_id"])] = None if version is None else str(version)
    return tools


def workflow_labels(path: Path) -> Tuple[Set[str], Set[str]]:
    """The input and output labels a gxformat2 workflow declares.

    Only top-level `inputs` and `outputs` count: in gxformat2 that's where
    workflow outputs are declared. Subworkflow steps are refused: the
    publisher waits on and checks only the top-level invocation's jobs, and
    Galaxy doesn't list a subworkflow's jobs under its parent invocation.
    """
    document = _read_yaml(path)
    if not isinstance(document, dict) or document.get("class") != "GalaxyWorkflow":
        raise RegistryError(f"{path}: not a gxformat2 workflow")
    for step in _steps(document, path):
        if isinstance(step, dict) and (
            "run" in step or step.get("type") == "subworkflow"
        ):
            raise RegistryError(f"{path}: subworkflow steps aren't supported")
    return (
        _labels(document.get("inputs"), path, "inputs"),
        _labels(document.get("outputs"), path, "outputs"),
    )


def load_producer(path: Path, assets_dir: Path = ASSETS_DIR) -> Producer:
    """Load and check one producer file.

    A workflow may declare more inputs and outputs than the producer uses
    (optional inputs, unpublished outputs); every one the producer names must
    be declared.
    """
    try:
        producer = Producer.model_validate(_read_yaml(path))
    except ValidationError as exc:
        raise RegistryError(f"{path}: {exc}") from exc
    expected_name = f"{producer.id}-v{producer.version}"
    if path.stem != expected_name:
        raise RegistryError(f"{path}: a producer file must be named {expected_name}")

    root = assets_dir.resolve()
    workflow = (root / producer.workflow.file).resolve()
    if not workflow.is_relative_to(root):
        raise RegistryError(f"{path}: the workflow file is outside {root}")
    if not workflow.is_file():
        raise RegistryError(f"{path}: workflow file {workflow} doesn't exist")

    inputs, outputs = workflow_labels(workflow)
    missing_inputs = sorted({i.label for i in producer.inputs} - inputs)
    if missing_inputs:
        raise RegistryError(
            f"{path}: the workflow has no input labelled {', '.join(missing_inputs)}"
        )
    missing_outputs = sorted({o.label for o in producer.outputs} - outputs)
    if missing_outputs:
        raise RegistryError(
            f"{path}: the workflow has no output labelled {', '.join(missing_outputs)}"
        )
    return producer


class ProducerRegistry:
    """Registered producers, by id and version."""

    def __init__(self, producers: Iterable[Producer]):
        self._producers: Dict[Tuple[str, int], Producer] = {}
        for producer in producers:
            key = (producer.id, producer.version)
            if key in self._producers:
                raise RegistryError(
                    f"producer {producer.id} v{producer.version} is registered twice"
                )
            self._producers[key] = producer

    @classmethod
    def load(cls, assets_dir: Path = ASSETS_DIR) -> "ProducerRegistry":
        """Load every producer in assets_dir/producers/."""
        paths = sorted((assets_dir / "producers").glob("*.yml"))
        return cls(load_producer(path, assets_dir) for path in paths)

    def get(self, producer_id: str, version: int) -> Producer:
        try:
            return self._producers[(producer_id, version)]
        except KeyError:
            raise UnknownProducer(
                f"no producer {producer_id} v{version} is registered"
            ) from None

    def producers(self) -> List[Producer]:
        return [self._producers[key] for key in sorted(self._producers)]


def check_bundle(manifest: BundleManifest, producer: Producer) -> None:
    """Check a manifest publishes exactly what its producer declares.

    The manifest model checks the manifest is consistent with itself; this
    checks it against the producer: the same inputs, and for every output
    the same role, filename, datatype and index.
    """
    where = f"bundle {manifest.bundle_id}"
    if (manifest.producer.id, manifest.producer.version) != (
        producer.id,
        producer.version,
    ):
        raise RegistryError(f"{where}: made by a different producer")
    expected_inputs = {i.label for i in producer.inputs}
    if set(manifest.recipe.inputs) != expected_inputs:
        raise RegistryError(
            f"{where}: its inputs are {sorted(manifest.recipe.inputs)}, "
            f"but the producer's are {sorted(expected_inputs)}"
        )
    files = {f.role: f for f in manifest.files}
    expected_roles = {o.role for o in producer.outputs}
    if set(files) != expected_roles:
        raise RegistryError(
            f"{where}: its roles are {sorted(files)}, "
            f"but the producer's are {sorted(expected_roles)}"
        )
    for output in producer.outputs:
        file = files[output.role]
        if (file.filename, file.datatype) != (output.filename, output.datatype):
            raise RegistryError(
                f"{where}: {output.role} is {file.filename} ({file.datatype}), "
                f"but the producer publishes {output.filename} ({output.datatype})"
            )
        expected_index = output.index.filename if output.index else None
        index = file.index.filename if file.index else None
        if index != expected_index:
            raise RegistryError(
                f"{where}: {output.role}'s index is {index}, "
                f"but the producer's is {expected_index}"
            )


def manifest_path(bundles_dir: Path, manifest: BundleManifest) -> Path:
    """Where a manifest belongs: bundles_dir/<accession>/<bundle_id>.json."""
    return bundles_dir / manifest.subject.assembly / f"{manifest.bundle_id}.json"


def load_manifest(path: Path) -> BundleManifest:
    """Load and check one manifest file, which must be named for its bundle."""
    try:
        # Bytes, not text: pydantic reports invalid UTF-8 as a ValidationError.
        manifest = BundleManifest.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        raise RegistryError(f"{path}: {exc}") from exc
    if path.name != f"{manifest.bundle_id}.json":
        raise RegistryError(f"{path}: should be named {manifest.bundle_id}.json")
    return manifest


def manifests_for_recipe(
    bundles_dir: Path, producer_id: str, version: int, accession: str, recipe: str
) -> List[Path]:
    """The manifests already published for a producer version run on these
    inputs for this assembly, whatever Galaxy or invocation made them.

    Matched by filename and then by the manifest's own recipe hash. A
    manifest with the right name that doesn't load is counted too: better
    to refuse a publish than to miss that it's a duplicate.
    """
    prefix = f"{producer_id}-v{version}-{accession}-{recipe[:12]}-"
    directory = bundles_dir / accession
    if not directory.is_dir():
        return []
    found = []
    for path in sorted(directory.glob(f"{prefix}*.json")):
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
        if same:
            found.append(path)
    return found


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
    text = manifest.model_dump_json(indent=2) + "\n"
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
