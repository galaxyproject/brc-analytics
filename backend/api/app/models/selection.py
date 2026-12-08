"""Response models for HyphAeon MEME selection reports (/api/v1/genes/*/selection).

JSON fields are camelCase to match the rest of /api/v1/genes.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.models.assets import PropertyValue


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
    """One member gene belonging to the same comparative-panel orthogroup."""

    assembly: str
    locus_tag: str
    gene_uid: Optional[UUID] = None
    taxon: Optional[str] = None
    in_gene_catalog: bool = False


class HyphaeonSelectionReport(_CamelModel):
    """Full site-level HyphAeon MEME selection report for one gene."""

    bundle_id: str
    assembly: str
    locus_tag: str
    gene_uid: UUID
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
    # Optional comparative-panel / orthogroup context populated when served from
    # a multi-genome curated dataset bundle.
    panel_id: Optional[str] = None
    panel_title: Optional[str] = None
    orthogroup_id: Optional[str] = None
    orthogroup_class: Optional[str] = None
    member_genes: List[OrthogroupMemberGene] = Field(default_factory=list)


class AssemblySelectionGene(_CamelModel):
    """Manifest-only summary of one gene's latest HyphAeon selection bundle."""

    bundle_id: str
    assembly: str
    locus_tag: str
    gene_uid: UUID
    published_at: datetime
    producer_version: int
    properties: Dict[str, PropertyValue] = Field(default_factory=dict)
    downloads: HyphaeonDownloads


class AssemblySelectionResponse(_CamelModel):
    """All genes of an assembly with published HyphAeon selection bundles."""

    accession: str
    genes: List[AssemblySelectionGene]
