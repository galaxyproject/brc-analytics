import {
  buildJBrowseConfig,
  hasTracks,
} from "@brc/views/EntityView/assembly/components/GenomeBrowser/components/JBrowseView/utils";
import { buildDownloads } from "@brc/views/EntityView/assembly/components/GenomeBrowser/utils";
import {
  type AssemblyAssetsResponse,
  type AssetBundle,
  type AssetFile,
} from "@repo/shared/services/assets/types";

const ACCESSION = "GCF_009858895.2";
const HUB =
  "https://hgdownload.soe.ucsc.edu/hubs/GCF/009/858/895/GCF_009858895.2/GCF_009858895.2";
const GALAXY = "http://localhost:8080/api/datasets";

/**
 * A published file, its URLs named after its dataset id and filename.
 * @param role - The file's role.
 * @param filename - The file's filename.
 * @param datatype - The file's Galaxy datatype.
 * @param bundleId - The bundle publishing it.
 * @param index - The index's filename, if it has one.
 * @returns The file.
 */
function file(
  role: string,
  filename: string,
  datatype: string,
  bundleId: string,
  index?: string
): AssetFile {
  const stable = (name: string): string =>
    `/api/v1/assets/files/bundles/${bundleId}/${name}`;
  return {
    datatype,
    filename,
    index: index
      ? {
          filename: index,
          stable_url: stable(index),
          url: `${GALAXY}/${role}/metadata_file?metadata_file=bam_index`,
        }
      : null,
    role,
    size: 1,
    stable_url: stable(filename),
    url: `${GALAXY}/${role}/display?to_ext=${datatype}`,
  };
}

/**
 * A read-coverage bundle: alignments, coverage and mapping stats.
 * @param bundleId - The bundle's id.
 * @param publishedAt - When it was published.
 * @returns The bundle.
 */
function readCoverage(bundleId: string, publishedAt: string): AssetBundle {
  return {
    bundle_id: bundleId,
    files: [
      file(
        "alignments",
        "alignments.bam",
        "bam",
        bundleId,
        "alignments.bam.bai"
      ),
      file("coverage", "coverage.bw", "bigwig", bundleId),
      file("mapping-stats", "mapping-stats.tsv", "tabular", bundleId),
    ],
    producer: { id: "read-coverage", version: 1 },
    published_at: publishedAt,
    ro_crate: file("ro-crate", "ro-crate.zip", "zip", bundleId),
    subject: { assembly: ACCESSION },
  };
}

const LATEST = readCoverage("rc-new", "2026-11-24T23:41:10Z");
const OLDER = readCoverage("rc-old", "2026-11-20T10:00:00Z");

const ASSETS: AssemblyAssetsResponse = {
  accession: ACCESSION,
  producers: [
    { bundles: [LATEST, OLDER], latest: "rc-new", producer: "read-coverage" },
  ],
};

describe("buildJBrowseConfig", () => {
  it("reads the reference from the assembly's UCSC hub", () => {
    expect(buildJBrowseConfig(ASSETS)?.assembly).toEqual({
      name: ACCESSION,
      refNameAliases: {
        adapter: {
          location: {
            locationType: "UriLocation",
            uri: `${HUB}.chromAlias.txt`,
          },
          type: "RefNameAliasAdapter",
        },
      },
      sequence: {
        adapter: {
          twoBitLocation: { locationType: "UriLocation", uri: `${HUB}.2bit` },
          type: "TwoBitAdapter",
        },
        trackId: `${ACCESSION}-reference`,
        type: "ReferenceSequenceTrack",
      },
    });
  });

  it("shows the latest bundle's BAM and BigWig at their direct Galaxy URLs", () => {
    expect(buildJBrowseConfig(ASSETS)?.tracks).toEqual([
      {
        adapter: {
          bamLocation: {
            locationType: "UriLocation",
            uri: `${GALAXY}/alignments/display?to_ext=bam`,
          },
          index: {
            indexType: "BAI",
            location: {
              locationType: "UriLocation",
              uri: `${GALAXY}/alignments/metadata_file?metadata_file=bam_index`,
            },
          },
          type: "BamAdapter",
        },
        assemblyNames: [ACCESSION],
        name: "alignments (read-coverage)",
        trackId: "rc-new-alignments",
        type: "AlignmentsTrack",
      },
      {
        adapter: {
          bigWigLocation: {
            locationType: "UriLocation",
            uri: `${GALAXY}/coverage/display?to_ext=bigwig`,
          },
          type: "BigWigAdapter",
        },
        assemblyNames: [ACCESSION],
        name: "coverage (read-coverage)",
        trackId: "rc-new-coverage",
        type: "QuantitativeTrack",
      },
    ]);
  });

  it("uses the bundle the producer names as latest, wherever it's listed", () => {
    const assets = {
      ...ASSETS,
      producers: [{ ...ASSETS.producers[0], bundles: [OLDER, LATEST] }],
    };
    const trackIds = buildJBrowseConfig(assets)?.tracks.map((t) => t.trackId);
    expect(trackIds).toEqual(["rc-new-alignments", "rc-new-coverage"]);
  });

  it("leaves out a BAM with no index", () => {
    const bundle = {
      ...LATEST,
      files: [{ ...LATEST.files[0], index: null }, LATEST.files[1]],
    };
    const assets = {
      ...ASSETS,
      producers: [{ ...ASSETS.producers[0], bundles: [bundle] }],
    };
    const trackIds = buildJBrowseConfig(assets)?.tracks.map((t) => t.trackId);
    expect(trackIds).toEqual(["rc-new-coverage"]);
  });

  it("is undefined when nothing published can be shown", () => {
    const bundle = { ...LATEST, files: [LATEST.files[2]] };
    const assets = {
      ...ASSETS,
      producers: [{ ...ASSETS.producers[0], bundles: [bundle] }],
    };
    expect(buildJBrowseConfig(assets)).toBeUndefined();
    expect(
      buildJBrowseConfig({ accession: ACCESSION, producers: [] })
    ).toBeUndefined();
  });
});

describe("hasTracks", () => {
  it("is true only when a latest bundle has a file JBrowse can show", () => {
    expect(hasTracks(ASSETS)).toBe(true);
    const bundle = { ...LATEST, files: [LATEST.files[2]] };
    const assets = {
      ...ASSETS,
      producers: [{ ...ASSETS.producers[0], bundles: [bundle] }],
    };
    expect(hasTracks(assets)).toBe(false);
  });
});

describe("buildDownloads", () => {
  it("lists the latest bundle's other files and RO-Crate at their stable URLs", () => {
    expect(buildDownloads(ASSETS)).toEqual([
      {
        filename: "mapping-stats.tsv",
        producer: "read-coverage",
        publishedAt: "2026-11-24T23:41:10Z",
        url: "/api/v1/assets/files/bundles/rc-new/mapping-stats.tsv",
      },
      {
        filename: "ro-crate.zip",
        producer: "read-coverage",
        publishedAt: "2026-11-24T23:41:10Z",
        url: "/api/v1/assets/files/bundles/rc-new/ro-crate.zip",
      },
    ]);
  });

  it("offers a BAM with no index as a download", () => {
    const bundle = {
      ...LATEST,
      files: [{ ...LATEST.files[0], index: null }],
    };
    const assets = {
      ...ASSETS,
      producers: [{ ...ASSETS.producers[0], bundles: [bundle] }],
    };
    expect(buildDownloads(assets).map((d) => d.filename)).toEqual([
      "alignments.bam",
      "ro-crate.zip",
    ]);
  });

  it("is empty when nothing is published", () => {
    expect(buildDownloads({ accession: ACCESSION, producers: [] })).toEqual([]);
  });

  it("falls back to the first bundle when the latest isn't listed", () => {
    const assets = {
      ...ASSETS,
      producers: [{ ...ASSETS.producers[0], latest: "rc-gone" }],
    };
    expect(buildDownloads(assets)).toEqual(buildDownloads(ASSETS));
  });

  it("prefixes stable URLs with the backend's origin when it has its own", async () => {
    const original = process.env.NEXT_PUBLIC_BACKEND_URL;
    process.env.NEXT_PUBLIC_BACKEND_URL = "https://api.example.org";
    try {
      await jest.isolateModulesAsync(async () => {
        const { buildDownloads: build } =
          await import("@brc/views/EntityView/assembly/components/GenomeBrowser/utils");
        expect(build(ASSETS).map((d) => d.url)).toEqual([
          "https://api.example.org/api/v1/assets/files/bundles/rc-new/mapping-stats.tsv",
          "https://api.example.org/api/v1/assets/files/bundles/rc-new/ro-crate.zip",
        ]);
      });
    } finally {
      if (original === undefined) delete process.env.NEXT_PUBLIC_BACKEND_URL;
      else process.env.NEXT_PUBLIC_BACKEND_URL = original;
    }
  });
});
