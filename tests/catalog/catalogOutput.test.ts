import type { BRCDataCatalogGenome } from "@brc/apis/assembly";
import { readFileSync } from "fs";
import path from "path";

const ROOT = path.resolve(__dirname, "../..");

// The catalog files are 10-14 MB, so they are read with fs rather than imported
// through Jest's transform.

/**
 * Reads a built catalog file.
 * @param file - Path from the repo root.
 * @returns The file's records.
 */
function readCatalog<T>(file: string): T[] {
  return JSON.parse(readFileSync(path.join(ROOT, file), "utf8"));
}

const BRC_ASSEMBLIES = readCatalog<BRCDataCatalogGenome>(
  "catalog/output/assemblies.json"
);

/**
 * The BRC assembly with the given accession.
 * @param accession - Accession.
 * @returns assembly.
 */
function assembly(accession: string): BRCDataCatalogGenome {
  const found = BRC_ASSEMBLIES.find((a) => a.accession === accession);
  if (!found) throw new Error(`${accession} is not in the catalog`);
  return found;
}

describe("built catalog", () => {
  test.each([
    "catalog/output/assemblies.json",
    "catalog/output/organisms.json",
    "catalog/ga2/output/assemblies.json",
    "catalog/ga2/output/organisms.json",
  ])("%s has no taxonomic level written as the text None", (file) => {
    const withNone = readCatalog<Record<string, unknown>>(file).flatMap(
      (record) =>
        Object.entries(record)
          .filter(
            ([key, value]) =>
              key.startsWith("taxonomicLevel") &&
              (value === "None" ||
                (Array.isArray(value) && value.includes("None")))
          )
          .map(([key]) => key)
    );
    expect(withNone).toEqual([]);
  });

  test.each([
    ["GCA_014843675.1", "NB45"],
    ["GCA_014843685.1", "LZCH1476"],
    ["GCA_014843935.1", "LZCH1886"],
    ["GCA_014843945.1", "LZCH1720"],
    ["GCA_040114635.1", "MHC087"],
    ["GCA_949152365.1", "Pv01-19"],
  ])("%s has NCBI's isolate name %s", (accession, isolate) => {
    expect(assembly(accession).isolateName).toBe(isolate);
  });

  test("an assembly NCBI names by isolate has its collection location", () => {
    expect(assembly("GCA_014843675.1").collectionLocation).toBe("China:NaBang");
  });

  test("no assembly name is a placeholder, an accession, a version or a BioProject accession", () => {
    // A copy of `PLACEHOLDER_ASSEMBLY_NAMES`, so this test checks the data
    // independently of the rule; add any new pattern here too.
    const patterns = [
      /^(ASM\d+v\d+|Viral(MultiSeg)?Proj\d+|GC[AF]_\d+)(\.\d+)?$/,
      /^v(er(sion)?)?[ ._-]?\d+([._]\d+)*$/i,
      /^PRJ[A-Z]{2}\d+$/,
    ];
    const placeholders = BRC_ASSEMBLIES.filter(({ assemblyName }) =>
      patterns.some((pattern) => pattern.test(assemblyName ?? ""))
    );
    expect(placeholders).toEqual([]);
    // NCBI names these assemblies "ViralProj14675.1", "version 1" and
    // "PRJEB22701".
    expect(assembly("GCF_000847565.3").assemblyName).toBeNull();
    expect(assembly("GCA_900096505.1").assemblyName).toBeNull();
    expect(assembly("GCA_900231805.1").assemblyName).toBeNull();
  });

  test("no collection location is a missing-value term", () => {
    const missing = BRC_ASSEMBLIES.filter(({ collectionLocation }) =>
      /^(missing|nd|not applicable|not collected|not determined|not provided|restricted access)\b/i.test(
        collectionLocation ?? ""
      )
    );
    expect(missing).toEqual([]);
  });

  test("no isolate name repeats the strain name", () => {
    const repeats = BRC_ASSEMBLIES.filter(
      ({ isolateName, strainName }) =>
        isolateName !== null &&
        isolateName.toLowerCase() === strainName?.toLowerCase()
    );
    expect(repeats).toEqual([]);
    // NCBI gives this assembly the strain and the isolate "RACE1".
    expect(assembly("GCA_900237765.1").isolateName).toBeNull();
  });

  test("an assembly with no isolate at NCBI has its assembly name", () => {
    const pvt01 = assembly("GCA_900093545.1");
    expect(pvt01.isolateName).toBeNull();
    expect(pvt01.assemblyName).toBe("PvT01");
  });
});
