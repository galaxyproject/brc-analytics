import { partitionLatest } from "@brc/views/EntityView/assembly/components/GenomeBrowser/utils";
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
 * @param metadataFile - Galaxy metadata_file query param for the index.
 * @returns The file.
 */
function file(
  role: string,
  filename: string,
  datatype: string,
  bundleId: string,
  index?: string,
  metadataFile = "bam_index"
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
          url: `${GALAXY}/${role}/metadata_file?metadata_file=${metadataFile}`,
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
    {
      assembly: ACCESSION,
      bundles: [LATEST, OLDER],
      compared_to: null,
      latest: "rc-new",
      producer: "read-coverage",
      side: "assembly",
    },
  ],
};

const OTHER = "GCF_000864765.1";
const ALIGNMENT: AssetBundle = {
  bundle_id: "ga-vs-other",
  files: [file("alignment", "alignment.paf", "paf", "ga-vs-other")],
  producer: { id: "genome-alignment", version: 1 },
  published_at: "2026-11-25T01:26:19Z",
  ro_crate: file("ro-crate", "ro-crate.zip", "zip", "ga-vs-other"),
  subject: { assembly: ACCESSION, compared_to: OTHER },
};

// The assembly's coverage plus a comparison with another assembly.
const WITH_COMPARISON: AssemblyAssetsResponse = {
  ...ASSETS,
  producers: [
    ...ASSETS.producers,
    {
      assembly: ACCESSION,
      bundles: [ALIGNMENT],
      compared_to: OTHER,
      latest: ALIGNMENT.bundle_id,
      producer: "genome-alignment",
      side: "assembly",
    },
  ],
};

describe("partitionLatest's config", () => {
  it("reads the reference from the assembly's UCSC hub", () => {
    expect(partitionLatest(ASSETS).config?.assembly).toEqual({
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
    expect(partitionLatest(ASSETS).config?.tracks).toEqual([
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
    const trackIds = partitionLatest(assets).config?.tracks.map(
      (t) => t.trackId
    );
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
    const trackIds = partitionLatest(assets).config?.tracks.map(
      (t) => t.trackId
    );
    expect(trackIds).toEqual(["rc-new-coverage"]);
  });

  it("leaves out comparisons with other assemblies", () => {
    expect(partitionLatest(WITH_COMPARISON).config).toEqual(
      partitionLatest(ASSETS).config
    );
    expect(
      partitionLatest({
        ...WITH_COMPARISON,
        producers: [WITH_COMPARISON.producers[1]],
      }).config
    ).toBeUndefined();
  });

  it("is undefined when nothing published can be shown", () => {
    const bundle = { ...LATEST, files: [LATEST.files[2]] };
    const assets = {
      ...ASSETS,
      producers: [{ ...ASSETS.producers[0], bundles: [bundle] }],
    };
    expect(partitionLatest(assets).config).toBeUndefined();
    expect(
      partitionLatest({ accession: ACCESSION, producers: [] }).config
    ).toBeUndefined();
  });

  const liftoverBundle: AssetBundle = {
    bundle_id: "al-v1",
    files: [
      file(
        "projected-annotations",
        "projected-annotations.gff3.gz",
        "gff_tabix.gz",
        "al-v1",
        "projected-annotations.gff3.gz.tbi",
        "tabix_index"
      ),
      file("unmapped", "unmapped-genes.txt", "txt", "al-v1"),
    ],
    producer: { id: "annotation-liftover", version: 1 },
    published_at: "2026-12-05T12:00:00Z",
    ro_crate: file("ro-crate", "ro-crate.zip", "zip", "al-v1"),
    subject: { assembly: ACCESSION, compared_to: OTHER },
  };

  it("shows a tabix-indexed GFF3 liftover bundle on the target side with donor provenance", () => {
    const onTarget: AssemblyAssetsResponse = {
      accession: ACCESSION,
      producers: [
        {
          assembly: ACCESSION,
          bundles: [liftoverBundle],
          compared_to: OTHER,
          latest: "al-v1",
          producer: "annotation-liftover",
          side: "assembly",
        },
      ],
    };
    const targetPartition = partitionLatest(onTarget);
    expect(targetPartition.config?.tracks).toEqual([
      {
        adapter: {
          gffGzLocation: {
            locationType: "UriLocation",
            uri: `${GALAXY}/projected-annotations/display?to_ext=gff_tabix.gz`,
          },
          index: {
            indexType: "TBI",
            location: {
              locationType: "UriLocation",
              uri: `${GALAXY}/projected-annotations/metadata_file?metadata_file=tabix_index`,
            },
          },
          type: "Gff3TabixAdapter",
        },
        assemblyNames: [ACCESSION],
        name: `projected-annotations from ${OTHER} (annotation-liftover)`,
        trackId: "al-v1-projected-annotations",
        type: "FeatureTrack",
      },
    ]);
    expect(targetPartition.downloads.map((d) => d.filename)).toEqual([
      "unmapped-genes.txt",
      "ro-crate.zip",
    ]);
  });

  it("skips a tabix-indexed GFF3 liftover bundle on the donor side", () => {
    const onDonor: AssemblyAssetsResponse = {
      accession: OTHER,
      producers: [
        {
          assembly: ACCESSION,
          bundles: [liftoverBundle],
          compared_to: OTHER,
          latest: "al-v1",
          producer: "annotation-liftover",
          side: "compared_to",
        },
      ],
    };
    expect(partitionLatest(onDonor)).toEqual({
      config: undefined,
      downloads: [],
    });
  });
});

describe("partitionLatest's downloads", () => {
  it("lists the latest bundle's other files and RO-Crate at their stable URLs", () => {
    expect(partitionLatest(ASSETS).downloads).toEqual([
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
    expect(partitionLatest(assets).downloads.map((d) => d.filename)).toEqual([
      "alignments.bam",
      "ro-crate.zip",
    ]);
  });

  it("leaves out comparisons, which the synteny section offers", () => {
    expect(partitionLatest(WITH_COMPARISON).downloads).toEqual(
      partitionLatest(ASSETS).downloads
    );
  });

  it("is empty when nothing is published", () => {
    expect(
      partitionLatest({ accession: ACCESSION, producers: [] }).downloads
    ).toEqual([]);
  });

  it("offers nothing from a producer whose latest bundle isn't listed", () => {
    const assets = {
      ...ASSETS,
      producers: [{ ...ASSETS.producers[0], latest: "rc-gone" }],
    };
    expect(partitionLatest(assets)).toEqual({
      config: undefined,
      downloads: [],
    });
  });

  it("prefixes stable URLs with the backend's origin when it has its own", async () => {
    const original = process.env.NEXT_PUBLIC_BACKEND_URL;
    process.env.NEXT_PUBLIC_BACKEND_URL = "https://api.example.org";
    try {
      await jest.isolateModulesAsync(async () => {
        const { partitionLatest: build } =
          await import("@brc/views/EntityView/assembly/components/GenomeBrowser/utils");
        expect(build(ASSETS).downloads.map((d) => d.url)).toEqual([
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
