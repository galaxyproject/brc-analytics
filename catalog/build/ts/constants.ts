/**
 * Names of columns that are expected to be in the TSV output by the initial build script, regardless of configuration.
 */
export const CORE_SOURCE_GENOME_KEYS = [
  "accession",
  "annotationStatus",
  "chromosomeCount",
  "coverage",
  "galaxyDatacacheUrl",
  "gcPercent",
  "geneModelUrl",
  "isRef",
  "length",
  "level",
  "lineageTaxonomyIds",
  "otherNames",
  "ploidy",
  "releaseDate",
  "scaffoldCount",
  "scaffoldL50",
  "scaffoldN50",
  "species",
  "speciesTaxonomyId",
  "strain",
  "taxonomyId",
  "ucscBrowser",
] as const;

export const SOURCE_GENOME_KEYS = [
  ...CORE_SOURCE_GENOME_KEYS,
  "assemblyName",
  "collectionLocation",
  "isolate",
  "otherTaxa",
  "taxonomicGroup",
  "taxonomicLevelClass",
  "taxonomicLevelFamily",
  "taxonomicLevelGenus",
  "taxonomicLevelKingdom",
  "taxonomicLevelOrder",
  "taxonomicLevelPhylum",
  "taxonomicLevelRealm",
  "taxonomicLevelSpecies",
  "taxonomicLevelStrain",
  "taxonomicLevelSerotype",
  "taxonomicLevelIsolate",
  "taxonomicLevelDomain",
] as const;

/**
 * Assembly names that say nothing beyond the accession. Each pattern matches the
 * whole name:
 * - NCBI's placeholders (ASM1484367v1, ViralProj253339, ViralMultiSegProj12345)
 *   and accessions (GCA_000002765), each with or without a version
 *   (ViralProj14675.1, GCF_000006355.2);
 * - a version alone, in any case (version 1, v2.0, V1.0);
 * - a BioProject accession (PRJEB22701).
 */
export const PLACEHOLDER_ASSEMBLY_NAMES = [
  /^(ASM\d+v\d+|Viral(MultiSeg)?Proj\d+|GC[AF]_\d+)(\.\d+)?$/,
  /^v(er(sion)?)?[ ._-]?\d+([._]\d+)*$/i,
  /^PRJ[A-Z]{2}\d+$/,
];

/**
 * INSDC's terms for a missing value, and "nd" (not determined), as BioSamples
 * write them in geo_loc_name.
 * "missing:" may also be followed by a reason, such as "missing: lab stock".
 */
export const MISSING_VALUE_TERMS = new Set([
  "missing",
  "nd",
  "not applicable",
  "not collected",
  "not determined",
  "not provided",
  "restricted access",
]);
