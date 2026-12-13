import { type ORGANISM_PLOIDY } from "@repo/shared/apis/schema-types";
import { type BRCDataCatalogGenome } from "../../../sites/brc-analytics/apis/assembly";
import { type Outbreak } from "../../../sites/brc-analytics/apis/outbreak";
import { getGenomeId } from "../../../sites/brc-analytics/apis/utils";
import { SOURCE_GENOME_KEYS } from "./constants";
import { type SourceGenome } from "./entities";
import {
  getOutbreakMatchingLineage,
  getSpeciesStrainName,
  parseBoolean,
  parseCollectionLocation,
  parseInformativeAssemblyName,
  parseIsolateName,
  parseJsonList,
  parseList,
  parseListOrNull,
  parseNumber,
  parseNumberOrNull,
  parsePloidyForAssembly,
  parseRequiredString,
  parseStringOrNull,
  readValuesFile,
  verifyUniqueIds,
} from "./utils";

const SOURCE_PATH_GENOMES = "catalog/build/intermediate/genomes-from-ncbi.tsv";

export async function buildAssemblies(
  outbreaksByTaxonomyId: Map<number, Outbreak>
): Promise<BRCDataCatalogGenome[]> {
  const sourceRows = await readValuesFile<SourceGenome>(
    SOURCE_PATH_GENOMES,
    undefined,
    SOURCE_GENOME_KEYS
  );
  const mappedRows: BRCDataCatalogGenome[] = [];
  for (const row of sourceRows) {
    const ploidy = parsePloidyForAssembly(row);
    if (ploidy === null) continue;
    mappedRows.push(buildAssembly(row, ploidy, outbreaksByTaxonomyId));
  }
  const sortedRows = mappedRows.sort((a, b) =>
    a.accession.localeCompare(b.accession)
  );
  verifyUniqueIds("assembly", sortedRows, getGenomeId);
  return sortedRows;
}

/**
 * Builds one assembly from its row of NCBI's values.
 * @param row - Source row, with NCBI's values as written.
 * @param ploidy - The assembly's ploidy, already parsed from the row.
 * @param outbreaksByTaxonomyId - Priority pathogens by taxonomy ID.
 * @returns the assembly.
 */
export function buildAssembly(
  row: SourceGenome,
  ploidy: ORGANISM_PLOIDY[],
  outbreaksByTaxonomyId: Map<number, Outbreak>
): BRCDataCatalogGenome {
  const lineageTaxonomyIds = parseList(row.lineageTaxonomyIds);
  const outbreak = getOutbreakMatchingLineage(
    outbreaksByTaxonomyId,
    lineageTaxonomyIds
  );
  const strainName = parseStringOrNull(row.strain);
  const taxonomicLevelStrain = getSpeciesStrainName(
    row.taxonomicLevelSpecies,
    row.taxonomicLevelStrain,
    row.strain
  );
  const isolateName = parseIsolateName(
    row.isolate,
    row.taxonomicLevelIsolate,
    strainName
  );
  return {
    accession: row.accession,
    annotationStatus: parseStringOrNull(row.annotationStatus),
    assemblyName: parseInformativeAssemblyName(row.assemblyName, [
      row.taxonomicLevelSpecies,
      strainName,
      taxonomicLevelStrain,
      isolateName,
    ]),
    chromosomes: parseNumberOrNull(row.chromosomeCount),
    collectionLocation: parseCollectionLocation(row.collectionLocation),
    coverage: parseStringOrNull(row.coverage),
    galaxyDatacacheUrl: parseStringOrNull(row.galaxyDatacacheUrl),
    gcPercent: parseNumberOrNull(row.gcPercent),
    geneModelUrl: parseStringOrNull(row.geneModelUrl),
    isRef: parseBoolean(row.isRef),
    isolateName,
    length: parseNumber(row.length),
    level: row.level,
    lineageTaxonomyIds,
    ncbiTaxonomyId: row.taxonomyId,
    otherNames: parseJsonList(row.otherNames),
    otherTaxa: parseListOrNull(row.otherTaxa),
    ploidy,
    priority: outbreak?.priority ?? null,
    priorityPathogenName: outbreak?.name ?? null,
    releaseDate: row.releaseDate,
    scaffoldCount: parseNumberOrNull(row.scaffoldCount),
    scaffoldL50: parseNumberOrNull(row.scaffoldL50),
    scaffoldN50: parseNumberOrNull(row.scaffoldN50),
    speciesTaxonomyId: row.speciesTaxonomyId,
    strainName,
    taxonomicGroup: parseList(row.taxonomicGroup),
    taxonomicLevelClass: parseStringOrNull(row.taxonomicLevelClass),
    taxonomicLevelDomain: parseStringOrNull(row.taxonomicLevelDomain),
    taxonomicLevelFamily: parseStringOrNull(row.taxonomicLevelFamily),
    taxonomicLevelGenus: parseStringOrNull(row.taxonomicLevelGenus),
    taxonomicLevelIsolate: parseStringOrNull(row.taxonomicLevelIsolate),
    taxonomicLevelKingdom: parseStringOrNull(row.taxonomicLevelKingdom),
    taxonomicLevelOrder: parseStringOrNull(row.taxonomicLevelOrder),
    taxonomicLevelPhylum: parseStringOrNull(row.taxonomicLevelPhylum),
    taxonomicLevelRealm: parseStringOrNull(row.taxonomicLevelRealm),
    taxonomicLevelSerotype: parseStringOrNull(row.taxonomicLevelSerotype),
    taxonomicLevelSpecies: parseRequiredString(
      row.taxonomicLevelSpecies,
      "taxonomicLevelSpecies"
    ),
    taxonomicLevelStrain,
    ucscBrowserUrl: parseStringOrNull(row.ucscBrowser),
  };
}
