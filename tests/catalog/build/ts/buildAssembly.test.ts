import { ORGANISM_PLOIDY } from "@repo/shared/apis/schema-types";

// The build's utils import next-mdx-remote and yaml, ESM-only packages Jest
// can't parse. Nothing here serializes MDX or reads YAML.
jest.mock("next-mdx-remote/serialize", () => ({ serialize: jest.fn() }));
jest.mock("yaml", () => ({}));

import { buildAssembly } from "../../../../catalog/build/ts/build-assemblies";
import { SOURCE_GENOME_KEYS } from "../../../../catalog/build/ts/constants";
import { type SourceGenome } from "../../../../catalog/build/ts/entities";
import { buildAssembly as buildGa2Assembly } from "../../../../catalog/ga2/build/ts/build-assemblies";
import { SOURCE_GENOME_KEYS as GA2_SOURCE_GENOME_KEYS } from "../../../../catalog/ga2/build/ts/constants";
import { type SourceGenome as Ga2SourceGenome } from "../../../../catalog/ga2/build/ts/entities";

const PLOIDY = [ORGANISM_PLOIDY.HAPLOID];

/**
 * A source row of empty values, except those every row needs, and the overrides.
 * @param keys - The row's columns.
 * @param overrides - Values to set.
 * @returns source row.
 */
function sourceRow<K extends string>(
  keys: readonly K[],
  overrides: Partial<Record<K, string>>
): Record<K, string> {
  const row = Object.fromEntries(keys.map((key) => [key, ""])) as Record<
    K,
    string
  >;
  return {
    ...row,
    accession: "GCA_014843675.1",
    isRef: "False",
    length: "29000000",
    otherNames: "[]",
    taxonomicLevelSpecies: "Plasmodium vivax",
    ...overrides,
  };
}

/**
 * A BRC source row.
 * @param overrides - Values to set.
 * @returns source row.
 */
function brcRow(overrides: Partial<SourceGenome>): SourceGenome {
  return sourceRow(SOURCE_GENOME_KEYS, overrides);
}

/**
 * A GA2 source row.
 * @param overrides - Values to set.
 * @returns source row.
 */
function ga2Row(overrides: Partial<Ga2SourceGenome>): Ga2SourceGenome {
  return sourceRow(GA2_SOURCE_GENOME_KEYS, overrides);
}

describe("buildAssembly", () => {
  test("gives an isolate-only row its isolate name and nulls for what NCBI leaves out", () => {
    const assembly = buildAssembly(
      brcRow({
        assemblyName: "ASM1484367v1",
        collectionLocation: "missing",
        isolate: "NB45",
      }),
      PLOIDY,
      new Map()
    );
    expect(assembly).toMatchObject({
      assemblyName: null,
      collectionLocation: null,
      isolateName: "NB45",
      strainName: null,
      taxonomicLevelSerotype: null,
      taxonomicLevelSpecies: "Plasmodium vivax",
      taxonomicLevelStrain: null,
    });
  });

  test("keeps a lab's assembly name, the place and the strain", () => {
    const assembly = buildAssembly(
      brcRow({
        assemblyName: "PvT01",
        collectionLocation: "China:NaBang",
        strain: "Sal-1",
      }),
      PLOIDY,
      new Map()
    );
    expect(assembly).toMatchObject({
      assemblyName: "PvT01",
      collectionLocation: "China:NaBang",
      isolateName: null,
      strainName: "Sal-1",
      taxonomicLevelStrain: "Plasmodium vivax strain Sal-1",
    });
  });

  test("leaves out an isolate name that repeats the strain, and an assembly name that repeats the isolate", () => {
    expect(
      buildAssembly(
        brcRow({ isolate: "sal-1", strain: "Sal-1" }),
        PLOIDY,
        new Map()
      ).isolateName
    ).toBeNull();
    expect(
      buildAssembly(
        brcRow({ assemblyName: "nb45", isolate: "NB45" }),
        PLOIDY,
        new Map()
      ).assemblyName
    ).toBeNull();
  });

  test("throws on a row with no species", () => {
    expect(() =>
      buildAssembly(brcRow({ taxonomicLevelSpecies: "" }), PLOIDY, new Map())
    ).toThrow("Empty taxonomicLevelSpecies");
  });
});

describe("GA2 buildAssembly", () => {
  test("gives nulls for an empty strain and taxonomy level", () => {
    expect(
      buildGa2Assembly(ga2Row({ taxonomicLevelKingdom: "" }), PLOIDY)
    ).toMatchObject({
      strainName: null,
      taxonomicLevelKingdom: null,
      taxonomicLevelSpecies: "Plasmodium vivax",
      taxonomicLevelStrain: null,
    });
  });

  test("keeps the strain", () => {
    expect(buildGa2Assembly(ga2Row({ strain: "Sal-1" }), PLOIDY)).toMatchObject(
      {
        strainName: "Sal-1",
        taxonomicLevelStrain: "Plasmodium vivax strain Sal-1",
      }
    );
  });

  test("throws on a row with no species", () => {
    expect(() =>
      buildGa2Assembly(ga2Row({ taxonomicLevelSpecies: "" }), PLOIDY)
    ).toThrow("Empty taxonomicLevelSpecies");
  });
});
