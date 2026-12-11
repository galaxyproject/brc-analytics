"""Curated comparative panel models and membership hashing."""

import hashlib
import json
from typing import Annotated, Any, Dict, Iterable, List, Optional

from pydantic import Field, model_validator

from app.models.asset_primitives import (
    Accession,
    PanelMemberLabel,
    PanelRank,
    Sha256,
    Slug,
    TaxonId,
    Url,
    _Record,
    _require_unique,
)


class PanelMember(_Record):
    """One genome assembly belonging to a comparative panel, with its stable
    short label used for collection element identifiers and table headers."""

    accession: Accession
    label: PanelMemberLabel


def membership_sha256(
    members: Iterable[PanelMember], reference_assembly: Optional[str] = None
) -> str:
    """Canonical sha256 over a panel's ordered member list and optional
    reference assembly. Used to detect composition drift between a panel's
    current registry definition and historical published bundles."""
    canonical: Dict[str, Any] = {
        "members": [{"accession": m.accession, "label": m.label} for m in members]
    }
    if reference_assembly is not None:
        canonical["reference_assembly"] = reference_assembly
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validate_panel_members(
    members: List[PanelMember], reference_assembly: Optional[str]
) -> None:
    _require_unique("panel accessions", (m.accession for m in members))
    _require_unique("panel member labels", (m.label for m in members))
    if reference_assembly is not None and reference_assembly not in {
        m.accession for m in members
    }:
        raise ValueError(
            f"reference_assembly {reference_assembly} isn't in panel members"
        )


class PanelDefinition(_Record):
    """A curated comparative panel, as registered in app/data/assets/panels/."""

    id: Slug
    title: Annotated[str, Field(min_length=1, max_length=256)]
    description: Optional[Annotated[str, Field(min_length=1, max_length=1024)]] = None
    rank: Optional[PanelRank] = None
    taxon_id: Optional[TaxonId] = None
    reference_assembly: Optional[Accession] = None
    members: Annotated[List[PanelMember], Field(min_length=2)]
    ucsc_hub_url: Optional[Url] = None

    @model_validator(mode="after")
    def _consistent(self) -> "PanelDefinition":
        _validate_panel_members(self.members, self.reference_assembly)
        return self

    @property
    def membership_sha256(self) -> str:
        return membership_sha256(self.members, self.reference_assembly)

    def to_subject(self) -> "PanelSubject":
        """Build a self-describing manifest snapshot for this panel."""
        return PanelSubject(
            panel_id=self.id,
            members=list(self.members),
            reference_assembly=self.reference_assembly,
            taxon_id=self.taxon_id,
            rank=self.rank,
            membership_sha256=self.membership_sha256,
        )


class PanelSubject(_Record):
    """Snapshot of a comparative panel recorded on a published bundle manifest."""

    panel_id: Slug
    members: Annotated[List[PanelMember], Field(min_length=2)]
    reference_assembly: Optional[Accession] = None
    taxon_id: Optional[TaxonId] = None
    rank: Optional[PanelRank] = None
    membership_sha256: Sha256

    @model_validator(mode="after")
    def _consistent(self) -> "PanelSubject":
        _validate_panel_members(self.members, self.reference_assembly)
        expected = membership_sha256(self.members, self.reference_assembly)
        if self.membership_sha256 != expected:
            raise ValueError(
                f"membership_sha256 is {self.membership_sha256}, "
                f"but the panel members hash to {expected}"
            )
        return self

    def member_by_accession(self, accession: str) -> Optional[PanelMember]:
        return next((m for m in self.members if m.accession == accession), None)

    @property
    def reference_label(self) -> Optional[str]:
        if self.reference_assembly is None:
            return None
        member = self.member_by_accession(self.reference_assembly)
        return member.label if member is not None else None
