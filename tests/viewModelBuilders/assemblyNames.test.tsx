import type { BRCDataCatalogGenome } from "@brc/apis/assembly";
import { buildGenomeSpecies } from "@brc/viewModelBuilders/viewModelBuilders";
import type { AssemblyContract } from "@repo/shared/apis/types";
import {
  buildAssemblyDetails,
  getAssemblyLabel,
  getGenomeIsolateText,
} from "@repo/shared/viewModelBuilders/viewModelBuilders";

// The BRC viewModelBuilders module pulls in the real api-client, which imports
// ky, an ESM-only package Jest can't parse. Nothing here calls it.
jest.mock("@repo/shared/services/api-client/api-client", () => ({
  apiClient: {},
}));

// An assembly with none of the names set.
const NO_NAMES = {
  accession: "GCA_900093545.1",
  assemblyName: null,
  collectionLocation: null,
  isolateName: null,
  strainName: null,
  taxonomicLevelIsolate: null,
  taxonomicLevelSerotype: null,
  taxonomicLevelSpecies: "Plasmodium vivax",
  taxonomicLevelStrain: null,
} as unknown as AssemblyContract;

/**
 * The assembly with some names set.
 * @param names - Names to set.
 * @returns assembly.
 */
function withNames(names: Partial<AssemblyContract>): AssemblyContract {
  return { ...NO_NAMES, ...names };
}

/**
 * The assembly with some names set, as a BRC genome for the species cell.
 * @param names - Names to set.
 * @returns genome.
 */
function genomeWithNames(
  names: Partial<AssemblyContract>
): BRCDataCatalogGenome {
  return {
    ...withNames(names),
    taxonomicGroup: [],
  } as unknown as BRCDataCatalogGenome;
}

describe("getAssemblyLabel", () => {
  test.each([
    [
      "strain",
      { strainName: "Sal-1", taxonomicLevelSerotype: "O1" },
      "Strain: Sal-1",
    ],
    [
      "serotype",
      { isolateName: "NB45", taxonomicLevelSerotype: "O1" },
      "Serotype: O1",
    ],
    [
      "isolate",
      { assemblyName: "PvMHC087", isolateName: "NB45" },
      "Isolate: NB45",
    ],
    ["assembly name", { assemblyName: "PvT01" }, "Assembly name: PvT01"],
  ])("labels the %s, taken first", (_, names, label) => {
    expect(getAssemblyLabel(withNames(names), "Unspecified")).toBe(label);
  });

  test("gives the default when the assembly has no names", () => {
    expect(getAssemblyLabel(NO_NAMES, "Unspecified")).toBe("Unspecified");
  });
});

describe("getGenomeIsolateText", () => {
  test("gives the isolate name", () => {
    expect(getGenomeIsolateText(withNames({ isolateName: "NB45" }))).toBe(
      "NB45"
    );
  });

  test("gives the default for a missing isolate", () => {
    expect(getGenomeIsolateText(NO_NAMES, "Unspecified")).toBe("Unspecified");
  });
});

describe("buildAssemblyDetails", () => {
  test("shows the assembly name and collection location", () => {
    const { keyValuePairs } = buildAssemblyDetails(
      withNames({
        assemblyName: "ASM1484367v1",
        collectionLocation: "China:NaBang",
      })
    );
    expect(keyValuePairs.get("Assembly name")).toBe("ASM1484367v1");
    expect(keyValuePairs.get("Collection location")).toBe("China:NaBang");
  });

  test("leaves out the rows an assembly lacks", () => {
    const { keyValuePairs } = buildAssemblyDetails(NO_NAMES);
    expect([...keyValuePairs.keys()]).toEqual(["Accession"]);
  });
});

describe("buildGenomeSpecies", () => {
  test("gives a labelled chip for the assembly name", () => {
    expect(
      buildGenomeSpecies(genomeWithNames({ assemblyName: "PvT01" })).tags
    ).toEqual([{ label: "assembly", tooltip: "PvT01", value: "PvT01" }]);
  });
});
