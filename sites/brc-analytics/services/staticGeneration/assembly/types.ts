import { type BRCDataCatalogGenome } from "@brc/apis/assembly";

export interface BRCAssemblyDetail extends BRCDataCatalogGenome {
  // Names of the same species' assemblies, by accession, for labelling
  // comparisons with them. Assemblies with no name are left out.
  assemblyNames: Record<string, string>;
}
