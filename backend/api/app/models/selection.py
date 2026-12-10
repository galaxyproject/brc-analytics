"""Response models for HyphAeon selection reports and comparative panel
orthogroup endpoints.

JSON fields are camelCase to match the rest of /api/v1/genes and the frontend
TypeScript interfaces in packages/shared/services/genes/selectionTypes.ts.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.models.asset_primitives import PanelRank, PropertyValue


class _CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class HyphaeonSite(_CamelModel):
    """Per-codon episodic selection statistics from HyphAeon MEME."""

    site: int
    hyphaeon_lrt: float
    p_value: float
    q_value: float
    is_invariable: bool


class HyphaeonDrivingSpecies(_CamelModel):
    """One taxon driving selection signal at a site via counterfactual Delta-LRT."""

    taxon: str
    taxon_index: int
    observed_codon: str
    observed_aa: str
    consensus_codon: str
    consensus_aa: str
    delta_lrt: float
    pct_signal_explained: float
    mean_patristic_depth: Optional[float] = None


class HyphaeonSelectionTiming(_CamelModel):
    """Evolutionary epoch decomposition for an attributed codon site."""

    evolutionary_epoch: str
    mode_of_adaptation: str
    weighted_patristic_depth: Optional[float] = None
    tree_depth_ratio: Optional[float] = None


class HyphaeonSiteAttribution(_CamelModel):
    """Mechanistic single-taxon attribution for one candidate codon site."""

    site_0indexed: int
    site_1indexed: int
    predicted_lrt: float
    consensus_codon: str
    consensus_aa: str
    num_mutated_taxa: int
    driving_species: List[HyphaeonDrivingSpecies] = Field(default_factory=list)
    when_selection_occurred: Optional[HyphaeonSelectionTiming] = None


class HyphaeonDownloads(_CamelModel):
    """Stable resolver URLs for a HyphAeon selection bundle's published files."""

    report_json: str
    report_csv: Optional[str] = None
    msa_fasta: Optional[str] = None
    ro_crate: str


class OrthogroupMemberGene(_CamelModel):
    """One member gene belonging to a comparative-panel orthogroup."""

    assembly: str
    locus_tag: str
    gene_uid: Optional[UUID] = None
    taxon: Optional[str] = None
    in_gene_catalog: bool = False


class SelectionAlternative(_CamelModel):
    """Another selection analysis available for the same gene (e.g. a broader
    genus panel, another strain panel, or a single-gene bundle)."""

    panel_id: Optional[str] = None
    panel_title: Optional[str] = None
    rank: Optional[PanelRank] = None
    orthogroup_id: Optional[str] = None
    orthogroup_class: Optional[str] = None
    bundle_id: str


class HyphaeonSelectionReport(_CamelModel):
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
    runtime_sec: Optional[float] = None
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


class PanelOrthogroupSummary(_CamelModel):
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


class PanelOrthogroupsResponse(_CamelModel):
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
