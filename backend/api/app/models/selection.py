"""Response models for HyphAeon selection reports and comparative panel
orthogroup endpoints. JSON fields are camelCase to match /api/v1/genes.
"""

from datetime import datetime
from typing import Annotated, Any, Dict, List, Optional
from uuid import UUID

from pydantic import BeforeValidator, ConfigDict, Field, StrictBool, StrictInt

from app.models.asset_primitives import (
    CamelModel,
    FiniteFloat,
    PanelRank,
    PropertyValue,
)


def _none_to_empty_list(value: Any) -> Any:
    return [] if value is None else value


class _StrictCamelModel(CamelModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


class HyphaeonSite(_StrictCamelModel):
    """Per-codon episodic selection statistics from HyphAeon MEME."""

    site: StrictInt = Field(ge=1)
    hyphaeon_lrt: FiniteFloat = Field(ge=0.0)
    p_value: FiniteFloat = Field(ge=0.0, le=1.0)
    q_value: FiniteFloat = Field(ge=0.0, le=1.0)
    is_invariable: StrictBool = False


class HyphaeonDrivingSpecies(_StrictCamelModel):
    """One taxon driving selection signal at a site via counterfactual Delta-LRT."""

    taxon: str
    taxon_index: StrictInt = Field(ge=0)
    observed_codon: str
    observed_aa: str
    consensus_codon: str
    consensus_aa: str
    delta_lrt: FiniteFloat
    pct_signal_explained: FiniteFloat
    mean_patristic_depth: Optional[FiniteFloat] = None


class HyphaeonSelectionTiming(_StrictCamelModel):
    """Evolutionary epoch decomposition for an attributed codon site."""

    evolutionary_epoch: str
    mode_of_adaptation: str
    weighted_patristic_depth: Optional[FiniteFloat] = None
    tree_depth_ratio: Optional[FiniteFloat] = None


class HyphaeonSiteAttribution(_StrictCamelModel):
    """Mechanistic single-taxon attribution for one candidate codon site."""

    site_0indexed: StrictInt = Field(ge=0)
    site_1indexed: StrictInt = Field(ge=1)
    predicted_lrt: FiniteFloat = Field(ge=0.0)
    consensus_codon: str
    consensus_aa: str
    num_mutated_taxa: StrictInt = Field(ge=0)
    driving_species: Annotated[
        List[HyphaeonDrivingSpecies], BeforeValidator(_none_to_empty_list)
    ] = Field(default_factory=list)
    when_selection_occurred: Optional[HyphaeonSelectionTiming] = None


class HyphaeonDownloads(CamelModel):
    """Stable resolver URLs for a HyphAeon selection bundle's published files."""

    report_json: str
    report_csv: Optional[str] = None
    msa_fasta: Optional[str] = None
    ro_crate: str


class OrthogroupMemberGene(CamelModel):
    """One member gene belonging to a comparative-panel orthogroup."""

    assembly: str
    locus_tag: str
    gene_uid: Optional[UUID] = None
    taxon: Optional[str] = None
    in_gene_catalog: bool = False


class SelectionAlternative(CamelModel):
    """Another selection analysis available for the same gene (e.g. a broader
    genus panel, another strain panel, or a single-gene bundle)."""

    panel_id: Optional[str] = None
    panel_title: Optional[str] = None
    rank: Optional[PanelRank] = None
    orthogroup_id: Optional[str] = None
    orthogroup_class: Optional[str] = None
    bundle_id: str


class HyphaeonSelectionReport(CamelModel):
    """Full site-level HyphAeon MEME selection report for a gene or orthogroup."""

    bundle_id: str
    # Populated for gene requests and reference-anchored orthogroups; omitted
    # when requested at orthogroup level with no single focal gene.
    assembly: Optional[str] = None
    locus_tag: Optional[str] = None
    gene_uid: Optional[UUID] = None
    published_at: datetime
    producer_version: int
    properties: Dict[str, PropertyValue] = Field(default_factory=dict)
    taxa_count: int
    codon_count: int
    runtime_sec: Optional[FiniteFloat] = None
    filter_enabled: bool = False
    artifacts_masked: List[Dict[str, Any]] = Field(default_factory=list)
    attribution_enabled: bool = False
    attributions: Dict[str, HyphaeonSiteAttribution] = Field(default_factory=dict)
    sites: List[HyphaeonSite]
    downloads: HyphaeonDownloads
    # Comparative-panel / orthogroup context populated when served from a
    # multi-genome curated dataset bundle.
    panel_id: Optional[str] = None
    panel_title: Optional[str] = None
    orthogroup_id: Optional[str] = None
    orthogroup_class: Optional[str] = None
    member_genes: List[OrthogroupMemberGene] = Field(default_factory=list)
    # Comparative drawer payloads from selection_hyphaeon (epistasis, splits).
    focal_taxon: Optional[str] = None
    epistasis_edges: List[Dict[str, Any]] = Field(default_factory=list)
    epistasis_sectors: List[Dict[str, Any]] = Field(default_factory=list)
    splits: Optional[Dict[str, Any]] = None
    # All available selection analyses for the focal gene across panels / bundles.
    alternatives: List[SelectionAlternative] = Field(default_factory=list)


class PanelOrthogroupSummary(CamelModel):
    """One orthogroup row from a comparative panel's gene_selection table."""

    orthogroup_id: str
    orthogroup_class: Optional[str] = None
    ref_gene_id: Optional[str] = None
    chrom: Optional[str] = None
    start: Optional[int] = None
    end: Optional[int] = None
    strand: Optional[str] = None
    n_strains: Optional[int] = None
    max_copies: Optional[int] = None
    clique: Optional[float] = None
    density: Optional[float] = None
    codon_count: Optional[int] = None
    selected_sites_nominal05: int = 0
    selected_sites_fdr10: int = 0
    epistatic_sectors_count: int = 0
    escape_hatch_codons_count: int = 0
    mean_intrinsic_plasticity: Optional[float] = None
    primary_split_eigengap: Optional[float] = None
    dominant_epoch: Optional[str] = None
    member_genes: List[OrthogroupMemberGene] = Field(default_factory=list)


class PanelOrthogroupsResponse(CamelModel):
    """Paginated, filterable orthogroup table for one comparative panel bundle."""

    panel_id: str
    panel_title: str
    bundle_id: str
    is_current_composition: bool
    total: int
    offset: int
    limit: int
    available_classes: List[str] = Field(default_factory=list)
    orthogroups: List[PanelOrthogroupSummary]
