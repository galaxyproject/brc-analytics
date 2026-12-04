import { type BRCDataCatalogGenome } from "@brc/apis/assembly";
import {
  augmentAssemblyDetail,
  groupNames,
} from "@brc/services/staticGeneration/assembly/utils";

// The site config pulls in ESM Jest won't load; the augmenter only needs the
// assemblies' entity config and the seeded entities.
jest.mock("../../sites/brc-analytics/config/config", () => ({
  config: (): unknown => ({ entities: [{ route: "assemblies" }] }),
}));
const mockGetEntities = jest.fn();
jest.mock("@repo/shared/services/staticGeneration/entities/utils", () => ({
  getEntities: (...args: unknown[]): unknown => mockGetEntities(...args),
}));
jest.mock(
  "../../sites/brc-analytics/services/staticGeneration/organism/pangenomes",
  () => ({
    loadPangenomes: (): Promise<unknown> => Promise.resolve(new Map()),
  })
);

const assembly = (
  accession: string,
  speciesTaxonomyId: string,
  strainName: string | null
): {
  accession: string;
  speciesTaxonomyId: string;
  strainName: string | null;
} => ({
  accession,
  speciesTaxonomyId,
  strainName,
});

describe("groupNames", () => {
  it("names each species' assemblies, preferring the pangenome's names", () => {
    const names = groupNames(
      [
        assembly("GCF_000002415.2", "5855", "Salvador I"),
        assembly("GCA_914969965.1", "5855", "PvW1"),
        assembly("GCA_900093555.2", "5855", null),
        assembly("GCF_009858895.2", "2697049", null),
        assembly("GCF_000002765.6", "5833", "3D7"),
      ],
      new Map([
        [
          "5855",
          {
            members: [
              { accession: "GCA_900093555.2", name: "PvP01" },
              { accession: "GCA_914969965.1", name: "PvW1 (pangenome)" },
              // Not in the catalog, but still comparable.
              { accession: "GCA_900093535.1", name: "PvC01" },
            ],
          },
        ],
      ])
    );
    expect(names.get("5855")).toEqual({
      "GCA_900093535.1": "PvC01",
      "GCA_900093555.2": "PvP01",
      "GCA_914969965.1": "PvW1 (pangenome)",
      "GCF_000002415.2": "Salvador I",
    });
    expect(names.get("5833")).toEqual({ "GCF_000002765.6": "3D7" });
    // A species whose assemblies have no names isn't listed.
    expect(names.has("2697049")).toBe(false);
  });
});

describe("augmentAssemblyDetail", () => {
  it("adds the names of the assembly's species' assemblies", async () => {
    mockGetEntities.mockResolvedValue({
      hits: [
        assembly("GCF_000002415.2", "5855", "Salvador I"),
        assembly("GCF_000002765.6", "5833", "3D7"),
      ],
    });
    const record = assembly(
      "GCA_900093555.2",
      "5855",
      null
    ) as BRCDataCatalogGenome;
    expect(await augmentAssemblyDetail(record)).toEqual({
      ...record,
      assemblyNames: { "GCF_000002415.2": "Salvador I" },
    });
    // Built once per build worker.
    await augmentAssemblyDetail(record);
    expect(mockGetEntities).toHaveBeenCalledTimes(1);
  });
});

describe("augmentAssemblyDetail's names cache", () => {
  it("doesn't keep a failed read", async () => {
    // A fresh module, so the cache the test above filled is empty.
    jest.resetModules();
    const { augmentAssemblyDetail: augment } =
      await import("@brc/services/staticGeneration/assembly/utils");
    mockGetEntities.mockReset();
    mockGetEntities
      .mockRejectedValueOnce(new Error("catalog unavailable"))
      .mockResolvedValueOnce({
        hits: [assembly("GCF_000002415.2", "5855", "Salvador I")],
      });
    const record = assembly(
      "GCA_900093555.2",
      "5855",
      null
    ) as BRCDataCatalogGenome;
    await expect(augment(record)).rejects.toThrow("catalog unavailable");
    expect((await augment(record)).assemblyNames).toEqual({
      "GCF_000002415.2": "Salvador I",
    });
    expect(mockGetEntities).toHaveBeenCalledTimes(2);
  });
});
