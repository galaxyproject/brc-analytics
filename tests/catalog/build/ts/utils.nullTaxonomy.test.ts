import type { BRCDataCatalogGenome } from "@brc/apis/assembly";

// The build's utils import next-mdx-remote and yaml, ESM-only packages Jest
// can't parse. Nothing here serializes MDX or reads YAML.
jest.mock("next-mdx-remote/serialize", () => ({ serialize: jest.fn() }));
jest.mock("yaml", () => ({}));

import { buildOrganisms } from "../../../../catalog/build/ts/build-organisms";
import {
  getSpeciesStrainName,
  parseCollectionLocation,
  parseInformativeAssemblyName,
  parseIsolateName,
  parseRequiredString,
} from "../../../../catalog/build/ts/utils";

/**
 * A genome of species 5855 with the given strain.
 * @param accession - Accession.
 * @param taxonomicLevelStrain - Strain, or null.
 * @param isolateName - Isolate name, or null.
 * @param taxonomicLevelSerotype - Serotype, or null.
 * @returns genome.
 */
function genome(
  accession: string,
  taxonomicLevelStrain: string | null,
  isolateName: string | null = null,
  taxonomicLevelSerotype: string | null = null
): BRCDataCatalogGenome {
  return {
    accession,
    isolateName,
    ncbiTaxonomyId: "5855",
    otherNames: [],
    otherTaxa: null,
    speciesTaxonomyId: "5855",
    taxonomicLevelIsolate: null,
    taxonomicLevelSerotype,
    taxonomicLevelStrain,
  } as unknown as BRCDataCatalogGenome;
}

describe("getSpeciesStrainName", () => {
  test("gives null when there is no strain", () => {
    expect(getSpeciesStrainName("Plasmodium vivax", "", "")).toBeNull();
  });

  test("names the strain with its species", () => {
    expect(getSpeciesStrainName("Plasmodium vivax", "", "Sal-1")).toBe(
      "Plasmodium vivax strain Sal-1"
    );
  });
});

describe("parseRequiredString", () => {
  test("throws on an empty value", () => {
    expect(() => parseRequiredString("", "taxonomicLevelSpecies")).toThrow(
      "Empty taxonomicLevelSpecies"
    );
  });
});

describe("buildOrganisms", () => {
  test("collects strains, serotypes and isolate names, leaving out missing ones", () => {
    const [organism] = buildOrganisms([
      genome("GCA_1", null),
      genome("GCA_2", "Plasmodium vivax strain Sal-1", "NB45", "Serotype A"),
    ]);
    expect(organism.taxonomicLevelStrain).toEqual([
      "Plasmodium vivax strain Sal-1",
    ]);
    expect(organism.taxonomicLevelIsolate).toEqual(["NB45"]);
    expect(organism.taxonomicLevelSerotype).toEqual(["Serotype A"]);
  });
});

describe("parseInformativeAssemblyName", () => {
  const OTHER_NAMES = ["Plasmodium vivax", "Sal-1", null, "NB45"];

  test.each([
    ["NCBI's placeholder", "ASM1484367v1"],
    ["NCBI's viral placeholder", "ViralProj253339"],
    ["NCBI's segmented viral placeholder", "ViralMultiSegProj12345"],
    ["NCBI's viral placeholder with a version", "ViralProj14675.1"],
    ["an accession without its version", "GCA_900093545"],
    ["an accession with its version", "GCF_000006355.2"],
    ["a version alone", "version 1"],
    ["a version alone with no space", "version1"],
    ["a short version", "v1"],
    ["a short version with a point", "v2.0"],
    ["an upper-case short version", "V1.0"],
    ["a short version with a minor number", "v1.1"],
    ["a version spelled ver", "ver 2"],
    ["a short version with an underscore", "v_1"],
    ["a version with a hyphen", "version-1"],
    ["a BioProject accession", "PRJEB22701"],
    ["the species name", "plasmodium vivax"],
    ["the strain", "SAL-1"],
    ["the isolate", "nb45"],
    ["nothing", ""],
  ])("gives null for %s", (_, value) => {
    expect(parseInformativeAssemblyName(value, OTHER_NAMES)).toBeNull();
  });

  test("keeps a name the lab gave", () => {
    expect(parseInformativeAssemblyName("PvT01", OTHER_NAMES)).toBe("PvT01");
  });

  test.each([
    "Sal-1 v2",
    "PvT01 v1.1",
    "v1 assembly of strain X",
    "PRJEB22701 assembly",
  ])("keeps %j, a name with a version or a BioProject in it", (value) => {
    expect(parseInformativeAssemblyName(value, OTHER_NAMES)).toBe(value);
  });
});

describe("parseIsolateName", () => {
  test("gives NCBI's isolate name", () => {
    expect(parseIsolateName("NB45", "", null)).toBe("NB45");
  });

  test("leaves out NCBI's isolate name when it repeats the strain", () => {
    expect(parseIsolateName("race1", "", "RACE1")).toBeNull();
  });

  test("falls back to the taxonomy's isolate", () => {
    expect(parseIsolateName("", "Trichomonas vaginalis G3", null)).toBe(
      "Trichomonas vaginalis G3"
    );
    expect(parseIsolateName("RACE1", "Taxon isolate", "RACE1")).toBe(
      "Taxon isolate"
    );
  });

  test("keeps an isolate name that differs from the strain", () => {
    expect(parseIsolateName("NB45", "", "Sal-1")).toBe("NB45");
  });
});

describe("parseCollectionLocation", () => {
  test.each([
    "missing",
    "Not Applicable",
    "not collected",
    "not determined",
    "not provided",
    "restricted access",
    "missing: lab stock",
    "nd",
    "",
  ])("gives null for %j", (value) => {
    expect(parseCollectionLocation(value)).toBeNull();
  });

  test("keeps a place as written", () => {
    expect(parseCollectionLocation("China:NaBang")).toBe("China:NaBang");
  });
});
