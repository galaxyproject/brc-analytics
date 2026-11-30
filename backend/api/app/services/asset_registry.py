"""The producer registry, and checking a bundle against its producer.

Producers are YAML files in app/data/assets/producers/, one per producer
version, named `<id>-v<version>.yml`. Each names a gxformat2 workflow under
app/data/assets/; loading checks that the workflow is there and declares the
inputs and outputs the producer relies on. Where manifests live, and reading
and writing them, is asset_store's.
"""

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import yaml
from pydantic import ValidationError

from app.models.assets import (
    RO_CRATE_DATATYPE,
    RO_CRATE_FILENAME,
    RO_CRATE_ROLE,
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
    "TOOLSHED_ID",
    "ProducerRegistry",
    "RegistryError",
    "UnknownProducer",
    "bundle_id",
    "check_bundle",
    "load_producer",
    "pinned_tools",
    "recipe_hash",
    "run_hash",
    "workflow_labels",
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


# A tool shed tool's id: <shed>/repos/<owner>/<repository>/<tool>/<version>.
TOOLSHED_ID = re.compile(r"^[^/]+/repos/[^/]+/[^/]+/[^/]+/(?P<version>[^/]+)$")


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
    So is a step pinning a version of a tool that isn't a tool shed tool:
    Galaxy's job API gives no tool_version, so the publisher reads the
    version a job ran from its tool shed id, and would refuse every run.
    """
    document = _read_yaml(path)
    if not isinstance(document, dict) or document.get("class") != "GalaxyWorkflow":
        raise RegistryError(f"{path}: not a gxformat2 workflow")
    for step in _steps(document, path):
        if isinstance(step, dict) and (
            "run" in step or step.get("type") == "subworkflow"
        ):
            raise RegistryError(f"{path}: subworkflow steps aren't supported")
    for tool_id, version in pinned_tools(document, path).items():
        if version is not None and not TOOLSHED_ID.match(tool_id):
            raise RegistryError(
                f"{path}: {tool_id} isn't a tool shed tool, so the version it "
                f"pins ({version}) can't be confirmed from Galaxy's jobs; "
                "leave its tool_version out"
            )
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
    the same role, filename, datatype and index. Its RO-Crate is published
    under the reserved role and filename every bundle's crate has.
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
    crate = manifest.ro_crate
    expected_crate = (RO_CRATE_ROLE, RO_CRATE_FILENAME, RO_CRATE_DATATYPE)
    if (crate.role, crate.filename, crate.datatype) != expected_crate:
        raise RegistryError(
            f"{where}: its RO-Crate is {crate.role} {crate.filename} "
            f"({crate.datatype}), but every bundle publishes it as "
            f"{RO_CRATE_ROLE} {RO_CRATE_FILENAME} ({RO_CRATE_DATATYPE})"
        )
    if crate.index is not None:
        raise RegistryError(f"{where}: its RO-Crate has an index")
