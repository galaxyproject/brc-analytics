/**
* Possible ploidies of an organism.
*/
export enum OrganismPloidy {
    
    DIPLOID = "DIPLOID",
    HAPLOID = "HAPLOID",
    POLYPLOID = "POLYPLOID",
};
/**
* Possible priorities of an outbreak.
*/
export enum OutbreakPriority {
    
    HIGHEST = "HIGHEST",
    CRITICAL = "CRITICAL",
    HIGH = "HIGH",
    MODERATE_HIGH = "MODERATE_HIGH",
    MODERATE = "MODERATE",
};
/**
* Possible types of an outbreak resource.
*/
export enum OutbreakResourceType {
    
    PUBLICATION = "PUBLICATION",
    REFERENCE = "REFERENCE",
    NEWS = "NEWS",
    WORKFLOW = "WORKFLOW",
    DATA = "DATA",
    OTHER = "OTHER",
    HGPHYLOPLACE = "HGPHYLOPLACE",
};
/**
* Set of IDs of workflow categories.
*/
export enum WorkflowCategoryId {
    
    VARIANT_CALLING = "VARIANT_CALLING",
    TRANSCRIPTOMICS = "TRANSCRIPTOMICS",
    REGULATION = "REGULATION",
    ASSEMBLY = "ASSEMBLY",
    GENOME_COMPARISONS = "GENOME_COMPARISONS",
    PROTEIN_FOLDING = "PROTEIN_FOLDING",
    CONSENSUS_SEQUENCES = "CONSENSUS_SEQUENCES",
    ANNOTATION = "ANNOTATION",
    COMPARATIVE_GENOMICS = "COMPARATIVE_GENOMICS",
    OTHER = "OTHER",
};
/**
* Galaxy collection types supported for collection_spec in workflow parameters.
Currently only 'list' collections are supported, which represent a simple ordered list of datasets.
*/
export enum CollectionType {
    
    /** A simple ordered list of datasets. Each element in the collection is a separate dataset. */
    list = "list",
};
/**
* Possible variables that can be inserted into workflow parameters.
*/
export enum WorkflowParameterVariable {
    
    ASSEMBLY_ID = "ASSEMBLY_ID",
    ASSEMBLY_FASTA_URL = "ASSEMBLY_FASTA_URL",
    FASTA_COLLECTION = "FASTA_COLLECTION",
    GENE_MODEL_URL = "GENE_MODEL_URL",
    SANGER_READ_RUN_FORWARD_FILE = "SANGER_READ_RUN_FORWARD_FILE",
    SANGER_READ_RUN_PAIRED = "SANGER_READ_RUN_PAIRED",
    SANGER_READ_RUN_REVERSE_FILE = "SANGER_READ_RUN_REVERSE_FILE",
    SANGER_READ_RUN_SINGLE = "SANGER_READ_RUN_SINGLE",
    SANGER_READ_RUN_SINGLE_FILE = "SANGER_READ_RUN_SINGLE_FILE",
};
/**
* Possible ploidies supported by workflows.
*/
export enum WorkflowPloidy {
    
    ANY = "ANY",
    DIPLOID = "DIPLOID",
    HAPLOID = "HAPLOID",
    POLYPLOID = "POLYPLOID",
};
/**
* The scope level at which a workflow operates, determining its display context and required inputs.
*/
export enum WorkflowScope {
    
    /** Workflow operates on a specific genome assembly and requires assembly selection as the first step. */
    ASSEMBLY = "ASSEMBLY",
    /** Workflow operates at the organism level, either requiring no specific assembly or working across multiple assemblies. */
    ORGANISM = "ORGANISM",
    /** Workflow operates on a user-provided sequence (e.g., single gene) rather than a full genome assembly. */
    SEQUENCE = "SEQUENCE",
};
/**
* Enumeration of possible library layouts for sequencing data.
*/
export enum LibraryLayout {
    
    /** Paired-end sequencing reads */
    PAIRED = "PAIRED",
    /** Single-end sequencing reads */
    SINGLE = "SINGLE",
};
/**
* Enumeration of possible library sources for sequencing data.
*/
export enum LibrarySource {
    
    /** Genomic DNA (includes PCR products from genomic DNA) */
    GENOMIC = "GENOMIC",
    /** Genomic DNA from a single cell */
    GENOMIC_SINGLE_CELL = "GENOMIC SINGLE CELL",
    /** Transcription products or non-genomic DNA (EST, cDNA, RT-PCR, screened libraries) */
    TRANSCRIPTOMIC = "TRANSCRIPTOMIC",
    /** Transcription products from a single cell */
    TRANSCRIPTOMIC_SINGLE_CELL = "TRANSCRIPTOMIC SINGLE CELL",
    /** Mixed material from metagenome */
    METAGENOMIC = "METAGENOMIC",
    /** Transcription products from community targets */
    METATRANSCRIPTOMIC = "METATRANSCRIPTOMIC",
    /** Synthetic DNA */
    SYNTHETIC = "SYNTHETIC",
    /** Viral RNA */
    VIRAL_RNA = "VIRAL RNA",
    /** Other, unspecified, or unknown library source material */
    OTHER = "OTHER",
};
/**
* Enumeration of possible library strategies for sequencing data.
*/
export enum LibraryStrategy {
    
    /** Whole genome sequencing */
    WGS = "WGS",
    /** Whole genome amplification */
    WGA = "WGA",
    /** Whole exome sequencing */
    WXS = "WXS",
    /** RNA sequencing */
    RNA_Seq = "RNA-Seq",
    /** Small nuclear RNA sequencing */
    snRNA_seq = "snRNA-seq",
    /** Single-stranded RNA sequencing */
    ssRNA_seq = "ssRNA-seq",
    /** microRNA sequencing */
    miRNA_Seq = "miRNA-Seq",
    /** Non-coding RNA sequencing */
    ncRNA_Seq = "ncRNA-Seq",
    /** Full-length cDNA sequencing */
    FL_cDNA = "FL-cDNA",
    /** Expressed sequence tag */
    EST = "EST",
    /** Chromosome conformation capture */
    Hi_C = "Hi-C",
    /** Assay for transposase-accessible chromatin sequencing */
    ATAC_seq = "ATAC-seq",
    /** Whole chromosome sequencing */
    WCS = "WCS",
    /** Restriction site associated DNA sequencing */
    RAD_Seq = "RAD-Seq",
    /** Clone sequencing */
    CLONE = "CLONE",
    /** Pooled clone sequencing */
    POOLCLONE = "POOLCLONE",
    /** Amplicon sequencing */
    AMPLICON = "AMPLICON",
    /** Clone end sequencing */
    CLONEEND = "CLONEEND",
    /** Sequencing intended to close gaps in a genome assembly */
    FINISHING = "FINISHING",
    /** Chromatin immunoprecipitation sequencing */
    ChIP_Seq = "ChIP-Seq",
    /** Micrococcal nuclease sequencing */
    MNase_Seq = "MNase-Seq",
    /** Ribosome profiling */
    Ribo_Seq = "Ribo-Seq",
    /** DNase hypersensitivity sequencing */
    DNase_Hypersensitivity = "DNase-Hypersensitivity",
    /** Bisulfite sequencing */
    Bisulfite_Seq = "Bisulfite-Seq",
    /** Concatenated tag sequencing */
    CTS = "CTS",
    /** ChIPmentation combines chromatin immunoprecipitation with sequencing library preparation by Tn5 transposase */
    ChM_Seq = "ChM-Seq",
    /** Genotyping by sequencing */
    GBS = "GBS",
    /** Methylation-sensitive restriction enzyme sequencing */
    MRE_Seq = "MRE-Seq",
    /** Methylated DNA immunoprecipitation sequencing */
    MeDIP_Seq = "MeDIP-Seq",
    /** Methyl-CpG binding domain sequencing */
    MBD_Seq = "MBD-Seq",
    /** Nucleosome occupancy and methylome sequencing */
    NOMe_Seq = "NOMe-Seq",
    /** Quantitatively determine fitness of bacterial genes based on how many times a purposely seeded transposon gets inserted into each gene of a colony after some time. */
    Tn_Seq = "Tn-Seq",
    /** Independent experiment to re-evaluate putative variants */
    VALIDATION = "VALIDATION",
    /** Formaldehyde-assisted isolation of regulatory elements sequencing */
    FAIRE_seq = "FAIRE-seq",
    /** Systematic evolution of ligands by exponential enrichment sequencing */
    SELEX = "SELEX",
    /** RNA immunoprecipitation sequencing */
    RIP_Seq = "RIP-Seq",
    /** Direct sequencing of proximity-ligated chromatin immunoprecipitates */
    ChIA_PET = "ChIA-PET",
    /** Binning and barcoding of large DNA fragments to facilitate assembly of the fragment */
    Synthetic_Long_Read = "Synthetic-Long-Read",
    /** Enrichment of a targeted subset of loci */
    Targeted_Capture = "Targeted-Capture",
    /** Tethered chromosome conformation capture */
    Tethered_Chromatin_Conformation_Capture = "Tethered Chromatin Conformation Capture",
    /** Other, unspecified, or unknown library strategy */
    OTHER = "OTHER",
};


/**
 * Root object containing a collection of genomic assembly definitions for the BRC Analytics platform.
 */
export interface Assemblies {
    /** Collection of genomic assembly entries that will be available for analysis in the BRC Analytics platform. */
    assemblies: Assembly[],
}


/**
 * Definition of a genomic assembly with its unique identifier.
 */
export interface Assembly {
    /** The unique accession identifier for the assembly (e.g., GCA_000001405.28 for GRCh38), used to retrieve the assembly data from public repositories. */
    accession: string,
}


/**
 * Root object containing the annotation files that the gene snapshot is built from.
 */
export interface GeneSources {
    /** The annotation file of each assembly in the gene snapshot. */
    gene_sources: GeneSource[],
}


/**
 * The annotation file that an assembly's genes are read from.
 */
export interface GeneSource {
    /** The accession of the assembly, with its version (e.g., GCF_000002765.6); the assembly must be in the catalog. */
    accession: string,
    /** The URL of NCBI's GFF3 for the assembly; NCBI's GTF and coding DNA (_cds_from_genomic.fna.gz) must be beside it. */
    gff3: string,
}


/**
 * Root object containing a collection of organism definitions for the BRC Analytics platform.
 */
export interface Organisms {
    /** Collection of organism entries that will be available in the BRC Analytics platform. */
    organisms: Organism[],
}


/**
 * Definition of an organism with its taxonomic and genetic characteristics.
 */
export interface Organism {
    /** An NCBI Taxonomy ID at rank 'species'. */
    taxonomy_id: number,
    /** The possible ploidy states (number of chromosome sets) that the organism may have, which determines compatible workflows. */
    ploidy: OrganismPloidy[],
}


/**
 * Root object containing a collection of pathogen definitions for the BRC Analytics platform to highlight as outbreaks/priority pathogens.
 */
export interface Outbreaks {
    /** Collection of pathogen entries that will be displayed in the BRC Analytics platform as outbreaks/priority pathogens. */
    outbreaks: Outbreak[],
}


/**
 * Definition of a priority pathogen with its taxonomic classification, priority level, and associated resources.
 */
export interface Outbreak {
    /** The display name of the pathogen as it will appear in the BRC Analytics interface. */
    name: string,
    /** The NCBI Taxonomy ID for the pathogen. Used to link to relevant genomic data and workflows. */
    taxonomy_id: number,
    /** The priority level of the pathogen, which determines its visibility and prominence in the BRC Analytics interface. */
    priority: OutbreakPriority,
    /** Collection of external resources (references, tools, databases) related to the pathogen. */
    resources: OutbreakResource[],
    /** Reference to a markdown file containing detailed information about the pathogen. */
    description: MarkdownFileReference,
    /** Boolean flag that determines if the pathogen should be included in the BRC Analytics interface. Used to manage visibility as pathogen relevance changes over time. */
    active: boolean,
    /** List of NCBI Taxonomy IDs for descendant taxa (e.g., specific strains or serotypes) that should be highlighted within the outbreak category. */
    highlight_descendant_taxonomy_ids?: number[] | null,
}


/**
 * Definition of an external resource (reference, tool, database) associated with a priority pathogen.
 */
export interface OutbreakResource {
    /** The complete URL (including http/https protocol) to the external resource. */
    url: string,
    /** The display title for the resource link as it will appear in the BRC Analytics interface. */
    title: string,
    /** The category or type of the resource (e.g., REFERENCE, TOOL, DATABASE), which determines how it is displayed and organized. */
    type: OutbreakResourceType,
}


/**
 * A reference to a markdown file containing detailed content about a priority pathogen.
 */
export interface MarkdownFileReference {
    /** Relative path to the markdown file from the project root. Must end with .md extension. */
    path: string,
}


/**
 * Root object containing a collection of pangenome definitions for the BRC Analytics platform.
 */
export interface Pangenomes {
    /** Collection of pangenome entries that will be available in the BRC Analytics platform. */
    pangenomes: Pangenome[],
}


/**
 * Definition of a pangenome with its unique identifier.
 */
export interface Pangenome {
    /** The unique identifier for the pangenome. */
    id: string,
}


/**
 * Root object containing a collection of curated taxon entries for the BRC Analytics platform.
 */
export interface Taxa {
    /** Collection of taxon entries supplying curated information that supplements NCBI's taxonomic data. */
    taxa: Taxon[],
}


/**
 * Curated information about a taxon, identified by NCBI Taxonomy ID. Curated values apply to the identified taxon alone; they reach an assembly when the taxon is the assembly's own taxon or one of its ancestors up to rank 'species', and reach an organism when they reach any of that organism's assemblies. A taxon above species rank therefore has no effect on assemblies.
 */
export interface Taxon {
    /** An NCBI Taxonomy ID at any rank. In particular, this may be an infraspecific taxon, which `Organism.taxonomy_id` cannot express; SARS-CoV-2 (2697049) is the motivating case, sitting below its species in NCBI's taxonomy while the catalog's organism is the species. */
    taxonomy_id: number,
    /** Curated alternative names for the taxon, such as abbreviations and colloquial names that NCBI doesn't supply. Merged into the taxon's NCBI-derived other names in the built catalog. Should be given as display forms; consumers are responsible for normalizing case and punctuation as appropriate. */
    other_names: string[],
}


/**
 * Root object containing a collection of workflow category definitions used to organize workflows in the BRC Analytics platform.
 */
export interface WorkflowCategories {
    /** Collection of workflow category entries that will be used to group and organize workflows in the BRC Analytics interface. */
    workflow_categories: WorkflowCategory[],
}


/**
 * Definition of a workflow category used to group related workflows for organization and display purposes.
 */
export interface WorkflowCategory {
    /** The unique identifier for the workflow category, used to link workflows to their respective categories. */
    category: WorkflowCategoryId,
    /** The human-readable display name of the workflow category as it will appear in the BRC Analytics interface. */
    name: string,
    /** A detailed description of the workflow category explaining its purpose and the types of workflows it contains. */
    description: string,
    /** Boolean flag that determines whether to display a 'Coming Soon' indicator for this category in the BRC Analytics interface when workflows in this category are not yet available. */
    show_coming_soon: boolean,
}


/**
 * Placeholder type that allows for arbitrary data structures; used to avoid unnecessary restrictions on the `type_guide` slot in workflow parameters.
 */
export interface Any {
}


/**
 * Root object containing a collection of Galaxy workflow definitions for the BRC Analytics platform.
 */
export interface Workflows {
    /** Collection of workflow entries that will be available to users in the BRC Analytics platform. */
    workflows: Workflow[],
}


/**
 * Definition of a Galaxy workflow with its metadata, parameters, and organism compatibility information.
 */
export interface Workflow {
    /** The Tool Repository Service (TRS) identifier for the workflow, used to locate and retrieve the workflow from a Galaxy server. */
    trs_id: string,
    /** List of category identifiers that this workflow belongs to, determining how it is organized and displayed in the BRC Analytics interface. */
    categories: WorkflowCategoryId[],
    /** The human-readable display name of the workflow as it will appear in the BRC Analytics interface. */
    workflow_name: string,
    /** A detailed description of the workflow's purpose, functionality, and expected outputs for users. */
    workflow_description: string,
    /** The ploidy state (number of chromosome sets) that this workflow is designed to work with, ensuring compatibility with organism data. */
    ploidy: WorkflowPloidy,
    /** The scope level at which this workflow operates, determining where it is displayed in the UI and what the first configuration step should be. Defaults to ASSEMBLY for backward compatibility. */
    scope?: WorkflowScope | null,
    /** The minimum number of genome assemblies a user must select for this workflow. Defaults to 1 for ASSEMBLY-scope workflows; must be set explicitly for ORGANISM and SEQUENCE scope. Use 0 for workflows that take no user-selected assemblies (e.g. assembly-building or curated-FASTA workflows). */
    assembly_count_min?: number | null,
    /** The maximum number of genome assemblies a user may select for this workflow. Null/absent means no upper limit. Defaults to 1 for ASSEMBLY-scope workflows; must be set explicitly for ORGANISM and SEQUENCE scope. */
    assembly_count_max?: number | null,
    /** The NCBI Taxonomy ID of the organism this workflow is designed for. If specified, the workflow will be available for all assemblies with this ID in their taxonomic lineage. */
    taxonomy_id?: number | null,
    /** Collection of input parameters that will be passed to the workflow when it is executed, including data sources and configuration options. */
    parameters: WorkflowParameter[],
    /** Boolean flag that determines if the workflow should be included in the BRC Analytics interface. Used to manage visibility of workflows that may be under development or deprecated. */
    active: boolean,
    /** The Intergalactic Workflow Commission (IWC) identifier for the workflow, used to link to the workflow's page on the IWC website. */
    iwc_id: string,
}


/**
 * Specification of data requirements for a workflow parameter, such as library strategy and layout.
 */
export interface WorkflowDataRequirements {
    /** The library strategy values that are acceptable for this parameter (e.g., 'WGS', 'RNA-Seq'). */
    library_strategy?: LibraryStrategy[] | null,
    /** The library layout that is required for this parameter (e.g., 'PAIRED', 'SINGLE'). */
    library_layout?: LibraryLayout | null,
    /** The library source values that are acceptable for this parameter (e.g., 'GENOMIC', 'TRANSCRIPTOMIC SINGLE CELL'). */
    library_source?: LibrarySource[] | null,
    /** A descriptive text to provide additional context about the data requirements, useful for non-standard library strategies like 'OTHER'. */
    description?: string | null,
}


/**
 * Definition of a collection-based data source for a workflow parameter, allowing multiple files to be grouped into a Galaxy collection.

Example usage for hard-coded FASTA references:
```yaml
collection_spec:
  collection_type: list
  name: Influenza Segment References
  elements:
    - ext: fasta
      src: url
      url: https://zenodo.org/record/123/files/segment1.fasta
      md5: abc123...
    - ext: fasta
      src: url
      url: https://zenodo.org/record/123/files/segment2.fasta
      md5: def456...
```
 */
export interface WorkflowCollectionSpec {
    /** The type of Galaxy collection to create. Currently only 'list' is supported. Determines the structure of the collection. */
    collection_type: CollectionType,
    /** Array of URL specifications that will become elements in the collection. Each element represents a file to include in the collection. Must contain at least one element. */
    elements: WorkflowUrlSpec[],
    /** Optional identifier for the collection, used as the collection name in Galaxy. If not provided, defaults to 'Collection'. */
    name?: string | null,
}


/**
 * Definition of an input parameter for a Galaxy workflow, specifying how the parameter value should be determined when the workflow is executed.
 */
export interface WorkflowParameter {
    /** The identifier for the parameter as expected by the Galaxy workflow, used to map the parameter value to the correct input. */
    key: string,
    /** A predefined variable that will be substituted as the value of the parameter at runtime, such as assembly information. */
    variable?: WorkflowParameterVariable | null,
    /** A collection specification for the parameter, allowing multiple files from external sources to be provided as a Galaxy collection. */
    collection_spec?: WorkflowCollectionSpec | null,
    /** A direct URL specification for the parameter, allowing for external data sources to be provided to the workflow. */
    url_spec?: WorkflowUrlSpec | null,
    /** Specifications for the data requirements of this parameter, such as library strategy and layout. */
    data_requirements?: WorkflowDataRequirements | null,
    /** Arbitrary data describing the expected type and format of the parameter, intended as a reference for catalog maintainers and not used in workflow execution. */
    type_guide?: Any | null,
}


/**
 * Definition of a URL-based data source for a workflow parameter, typically used for reference data or external resources.
 */
export interface WorkflowUrlSpec {
    /** The file extension of the resource at the URL, which determines how Galaxy will interpret the data (e.g., 'fasta', 'gff', 'tabular'). */
    ext: string,
    /** The source type for the parameter, typically 'url' to indicate an external URL source rather than a Galaxy dataset or other source type. */
    src: string,
    /** The complete URL (including http/https protocol) to the external resource that will be used as input to the workflow. */
    url: string,
    /** Optional database key (genome build) to associate with this file, used by Galaxy to link the file to a specific reference genome. */
    db_key?: string | null,
    /** Optional MD5 checksum hash for file integrity verification. */
    md5?: string | null,
}



