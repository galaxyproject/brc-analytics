import { formatCount } from "@brc/views/GenesView/utils";
import { type GeneCoverage } from "@repo/shared/services/genes/types";

/**
 * What the gene data covers, in a sentence.
 * @param coverage - The gene data's coverage.
 * @returns E.g. "Gene pages for 4 assemblies of 4 species in 3 genera, 16,364
 * genes in all, read from NCBI's annotations and checked against NCBI's own
 * GTF files."
 */
export function describeCoverage(coverage: GeneCoverage): string {
  const assemblies = formatCount(
    coverage.assemblyCount,
    "assembly",
    "assemblies"
  );
  const species = formatCount(coverage.speciesCount, "species", "species");
  const genera = formatCount(coverage.genusCount, "genus", "genera");
  const genes = formatCount(coverage.geneCount, "gene", "genes");
  return `Gene pages for ${assemblies} of ${species} in ${genera}, ${genes} in all, read from NCBI's annotations and checked against NCBI's own GTF files.`;
}
