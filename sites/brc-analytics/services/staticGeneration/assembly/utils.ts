import { type BRCDataCatalogGenome } from "@brc/apis/assembly";
import { type PangenomeMember } from "@brc/apis/pangenome";
import { config } from "@brc/config/config";
import { loadPangenomes } from "@brc/services/staticGeneration/organism/pangenomes";
import { getEntities } from "@repo/shared/services/staticGeneration/entities/utils";
import { type BRCAssemblyDetail } from "./types";

const ENTITY_LIST_TYPE = "assemblies";

let namesPromise: Promise<Map<string, Record<string, string>>> | null = null;

/**
 * Attaches the names of the assembly's species' assemblies, so the page can
 * label a published comparison with one of them without loading the whole
 * assemblies catalog in the browser.
 * @param assembly - Assembly record.
 * @returns Assembly detail data.
 */
export async function augmentAssemblyDetail(
  assembly: BRCDataCatalogGenome
): Promise<BRCAssemblyDetail> {
  const names = await loadAssemblyNames();
  return {
    ...assembly,
    assemblyNames: names.get(assembly.speciesTaxonomyId) ?? {},
  };
}

/**
 * Assembly names by accession, grouped by species taxonomy ID. Built once
 * per build worker; the assemblies are already seeded by the page's own
 * static load.
 * @returns Names by accession, by species.
 */
function loadAssemblyNames(): Promise<Map<string, Record<string, string>>> {
  if (!namesPromise) {
    const entityConfig = config().entities.find(
      ({ route }) => route === ENTITY_LIST_TYPE
    );
    if (!entityConfig)
      return Promise.reject(
        new Error(`The ${ENTITY_LIST_TYPE} list is not configured.`)
      );
    const promise = Promise.all([
      getEntities<BRCDataCatalogGenome>(entityConfig),
      loadPangenomes(),
    ]).then(([{ hits }, pangenomes]) => groupNames(hits, pangenomes));
    // As with the pangenomes: a failed read isn't cached.
    promise.catch(() => (namesPromise = null));
    namesPromise = promise;
  }
  return namesPromise;
}

/**
 * Group assembly names by species: each catalog assembly's strain name, with
 * a pangenome member's name in its place. A pangenome member the catalog
 * lacks is named too, since it can still be compared with.
 * @param assemblies - Every catalog assembly.
 * @param pangenomes - Pangenomes by species taxonomy ID.
 * @returns Names by accession, by species.
 */
export function groupNames(
  assemblies: Pick<
    BRCDataCatalogGenome,
    "accession" | "speciesTaxonomyId" | "strainName"
  >[],
  pangenomes: Map<
    string,
    { members: Pick<PangenomeMember, "accession" | "name">[] }
  >
): Map<string, Record<string, string>> {
  const bySpecies = new Map<string, Record<string, string>>();
  const add = (species: string, accession: string, name: string): void => {
    const names = bySpecies.get(species) ?? {};
    names[accession] = name;
    bySpecies.set(species, names);
  };
  for (const { accession, speciesTaxonomyId, strainName } of assemblies)
    if (strainName) add(speciesTaxonomyId, accession, strainName);
  for (const [species, { members }] of pangenomes)
    for (const { accession, name } of members)
      if (name) add(species, accession, name);
  return bySpecies;
}
