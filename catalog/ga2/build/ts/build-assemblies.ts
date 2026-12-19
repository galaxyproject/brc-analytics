import { type ORGANISM_PLOIDY } from "@repo/shared/apis/schema-types";
import {
  type GA2AssemblyEntity,
  type ImageData,
} from "../../../../sites/ga2/apis/assembly";
import { getAssemblyId } from "../../../../sites/ga2/apis/utils";
import {
  getSpeciesStrainName,
  parseBoolean,
  parseList,
  parseNumber,
  parseNumberOrNull,
  parsePloidyForAssembly,
  parseRequiredString,
  parseStringOrNull,
  readValuesFile,
  verifyUniqueIds,
} from "../../../build/ts/utils";
import { SOURCE_GENOME_KEYS } from "./constants";
import { type SourceGenome } from "./entities";

const SOURCE_PATH_GENOMES =
  "catalog/ga2/build/intermediate/genomes-from-ncbi.tsv";

const MISSING_IMAGE_MARKER = "missing_image";

export async function buildAssemblies(): Promise<GA2AssemblyEntity[]> {
  const sourceRows = await readValuesFile<SourceGenome>(
    SOURCE_PATH_GENOMES,
    undefined,
    SOURCE_GENOME_KEYS
  );

  const mappedRows: GA2AssemblyEntity[] = [];
  for (const row of sourceRows) {
    const ploidy = parsePloidyForAssembly(row);
    if (ploidy === null) continue;
    mappedRows.push(buildAssembly(row, ploidy));
  }

  const sortedRows = mappedRows.sort((a, b) =>
    a.accession.localeCompare(b.accession)
  );
  verifyUniqueIds("assembly", sortedRows, getAssemblyId);
  return sortedRows;
}

/**
 * Builds one assembly from its row of NCBI's values.
 * @param row - Source row, with NCBI's values as written.
 * @param ploidy - The assembly's ploidy, already parsed from the row.
 * @returns the assembly.
 */
export function buildAssembly(
  row: SourceGenome,
  ploidy: ORGANISM_PLOIDY[]
): GA2AssemblyEntity {
  const tolIds = parseList(row.tolId);
  if (tolIds.length > 1)
    console.log(
      `Warning: Multiple ToLIDs found for ${row.accession} (${tolIds.join(", ")})`
    );
  return {
    accession: row.accession,
    annotationStatus: parseStringOrNull(row.annotationStatus),
    chromosomes: parseNumberOrNull(row.chromosomeCount),
    coverage: parseStringOrNull(row.coverage),
    galaxyDatacacheUrl: parseStringOrNull(row.galaxyDatacacheUrl),
    gcPercent: parseNumberOrNull(row.gcPercent),
    geneModelUrl: parseStringOrNull(row.geneModelUrl),
    image: buildOrganismImage(row),
    isRef: parseBoolean(row.isRef),
    length: parseNumber(row.length),
    level: row.level,
    lineageTaxonomyIds: parseList(row.lineageTaxonomyIds),
    ncbiTaxonomyId: row.taxonomyId,
    ploidy,
    releaseDate: row.releaseDate,
    scaffoldCount: parseNumberOrNull(row.scaffoldCount),
    scaffoldL50: parseNumberOrNull(row.scaffoldL50),
    scaffoldN50: parseNumberOrNull(row.scaffoldN50),
    speciesTaxonomyId: row.speciesTaxonomyId,
    strainName: parseStringOrNull(row.strain),
    taxonomicGroup: parseList(row.taxonomicGroup),
    taxonomicLevelClass: parseStringOrNull(row.taxonomicLevelClass),
    taxonomicLevelDomain: parseStringOrNull(row.taxonomicLevelDomain),
    taxonomicLevelFamily: parseStringOrNull(row.taxonomicLevelFamily),
    taxonomicLevelGenus: parseStringOrNull(row.taxonomicLevelGenus),
    taxonomicLevelKingdom: parseStringOrNull(row.taxonomicLevelKingdom),
    taxonomicLevelOrder: parseStringOrNull(row.taxonomicLevelOrder),
    taxonomicLevelPhylum: parseStringOrNull(row.taxonomicLevelPhylum),
    taxonomicLevelSpecies: parseRequiredString(
      row.taxonomicLevelSpecies,
      "taxonomicLevelSpecies"
    ),
    taxonomicLevelStrain: getSpeciesStrainName(
      row.taxonomicLevelSpecies,
      row.taxonomicLevelStrain,
      row.strain
    ),
    thumbnailUrl: resolveOrganismImageUrl(row.organismThumbnailUrl),
    tolId: tolIds[0] ?? null,
    ucscBrowserUrl: parseStringOrNull(row.ucscBrowser),
  };
}

/**
 * Builds organism image data for a source row, or null when the row has no real
 * image (only the missing-image placeholder).
 * @param row - Source genome row.
 * @returns image data, or null when there is no real image.
 */
function buildOrganismImage(row: SourceGenome): ImageData | null {
  const url = resolveOrganismImageUrl(row.organismImageUrl);
  if (!url) return null;
  return {
    credit: row.organismImageCredit,
    license: row.organismImageLicense,
    sourceName: row.organismImageSourceName,
    sourceUrl: row.organismImageSourceUrl,
    url,
  };
}

/**
 * Converts a built organism-image path to its served URL, or null when it is
 * the missing-image placeholder — so the app can decide list-placeholder vs
 * detail-no-image rather than rendering the fallback everywhere.
 * @param path - Built image path (e.g. sites/ga2/public/organism_image/...).
 * @returns served URL (/organism_image/...), or null for a missing image.
 */
function resolveOrganismImageUrl(path: string): string | null {
  const basename = path.split("/").pop() ?? "";
  if (!path || basename.startsWith(MISSING_IMAGE_MARKER)) return null;
  return path.replace("sites/ga2/public/", "/");
}
