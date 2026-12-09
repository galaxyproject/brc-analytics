"""The curated panel registry: loading panel definitions from
app/data/assets/panels/<panel_id>.yml.

Each YAML defines one comparative panel's canonical metadata (title, rank,
taxon_id, UCSC hub URL) and its current ordered member list of
`{accession, label}` pairs. Published bundles snapshot their own member list
and membership_sha256 at publish time so historical manifests stay valid if a
panel's YAML later adds or removes a genome.
"""

import logging
from pathlib import Path
from typing import Dict, Iterable, List

from pydantic import ValidationError

from app.models.asset_panels import PanelDefinition
from app.services.asset_registry import (
    ASSETS_DIR,
    RegistryError,
    format_validation_error,
    read_yaml,
)

logger = logging.getLogger(__name__)


class UnknownPanel(LookupError):
    """No curated panel is registered under that id."""


def load_panel(path: Path) -> PanelDefinition:
    """Load and validate one panel definition YAML, named `<panel_id>.yml`."""
    try:
        panel = PanelDefinition.model_validate(read_yaml(path))
    except ValidationError as exc:
        raise RegistryError(f"{path}: {format_validation_error(exc)}") from exc
    if path.stem != panel.id:
        raise RegistryError(f"{path}: a panel file must be named {panel.id}.yml")
    return panel


class PanelRegistry:
    """Registered curated comparative panels, keyed by panel_id."""

    def __init__(self, panels: Iterable[PanelDefinition]):
        self._panels: Dict[str, PanelDefinition] = {}
        for panel in panels:
            if panel.id in self._panels:
                raise RegistryError(f"panel {panel.id} is registered twice")
            self._panels[panel.id] = panel

    @classmethod
    def load(
        cls, assets_dir: Path = ASSETS_DIR, *, strict: bool = True
    ) -> "PanelRegistry":
        """Load every panel YAML in assets_dir/panels/ (empty if missing)."""
        panels_dir = assets_dir / "panels"
        if not panels_dir.is_dir():
            return cls([])
        paths = sorted(panels_dir.glob("*.yml"))
        if strict:
            return cls(load_panel(path) for path in paths)
        loaded: Dict[str, PanelDefinition] = {}
        for path in paths:
            try:
                panel = load_panel(path)
            except (RegistryError, OSError) as exc:
                logger.error("Skipping invalid panel %s: %s", path, exc)
                continue
            if panel.id in loaded:
                logger.error("Skipping duplicate panel %s in %s", panel.id, path)
                continue
            loaded[panel.id] = panel
        return cls(loaded.values())

    def get(self, panel_id: str) -> PanelDefinition:
        try:
            return self._panels[panel_id]
        except KeyError:
            raise UnknownPanel(f"no panel {panel_id} is registered") from None

    def __contains__(self, panel_id: str) -> bool:
        return panel_id in self._panels

    def __len__(self) -> int:
        return len(self._panels)

    def panels(self) -> List[PanelDefinition]:
        return [self._panels[key] for key in sorted(self._panels)]
