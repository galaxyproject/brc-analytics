import {
  type LinearSyntenyInit,
  type SyntenyRow,
  type SyntenySession,
} from "@brc/views/EntityView/assembly/components/Synteny/components/SyntenyView/types";
import {
  buildLinearSyntenyInit,
  buildSyntenyConfig,
  loadLinearSyntenyView,
  showPair,
} from "@brc/views/EntityView/assembly/components/Synteny/components/SyntenyView/utils";
import {
  assemblyShortName,
  buildComparisonDownloads,
  comparisonLabel,
  defaultPair,
  formatLength,
  listComparisons,
  PafError,
  rankPartners,
  readPaf,
  summarizePaf,
} from "@brc/views/EntityView/assembly/components/Synteny/utils";
import {
  type AssemblyAssetsResponse,
  type AssetBundle,
  type AssetFile,
  type ProducerBundles,
} from "@repo/shared/services/assets/types";
import { TextDecoder, TextEncoder } from "util";

// jsdom has neither; the browser and Node both do.
Object.assign(globalThis, { TextDecoder, TextEncoder });

const PVP01 = "GCA_900093555.2";
const SALI = "GCF_000002415.2";
const PVW1 = "GCA_914969965.1";
const GALAXY = "http://localhost:8080/api/datasets";
const NAMES = { [PVP01]: "PvP01", [SALI]: "Salvador I" };

/**
 * A published file.
 * @param role - Its role.
 * @param filename - Its filename.
 * @param datatype - Its Galaxy datatype.
 * @param bundleId - The bundle publishing it.
 * @returns The file.
 */
function file(
  role: string,
  filename: string,
  datatype: string,
  bundleId: string
): AssetFile {
  return {
    datatype,
    filename,
    index: null,
    role,
    size: 1,
    stable_url: `/api/v1/assets/files/bundles/${bundleId}/${filename}`,
    url: `${GALAXY}/${bundleId}-${role}/display?to_ext=${datatype}`,
  };
}

/**
 * A genome-alignment bundle comparing one assembly with another.
 * @param bundleId - Its id.
 * @param assembly - The bundle's assembly, the PAF's target.
 * @param comparedTo - The compared assembly, the PAF's query.
 * @returns The bundle.
 */
function alignment(
  bundleId: string,
  assembly: string,
  comparedTo: string
): AssetBundle {
  return {
    bundle_id: bundleId,
    files: [file("alignment", "alignment.paf", "paf", bundleId)],
    producer: { id: "genome-alignment", version: 1 },
    published_at: "2026-11-25T01:26:19Z",
    ro_crate: file("ro-crate", "ro-crate.zip", "zip", bundleId),
    subject: { assembly, compared_to: comparedTo },
  };
}

/**
 * One comparison's entry in the asset API's listing.
 * @param bundles - Its bundles, latest first.
 * @param side - Which side the requested accession is.
 * @returns The entry.
 */
function entry(
  bundles: AssetBundle[],
  side: ProducerBundles["side"]
): ProducerBundles {
  const { assembly, compared_to } = bundles[0].subject;
  return {
    assembly,
    bundles,
    compared_to: compared_to ?? null,
    latest: bundles[0].bundle_id,
    producer: "genome-alignment",
    side,
  };
}

const VS_SALI = alignment("ga-pvp01-sali", PVP01, SALI);
const VS_SALI_OLD = alignment("ga-pvp01-sali-old", PVP01, SALI);
const VS_PVW1 = alignment("ga-pvp01-pvw1", PVP01, PVW1);

// PvP01's page: two comparisons and a producer that compares nothing.
const PVP01_ASSETS: AssemblyAssetsResponse = {
  accession: PVP01,
  assembly_names: NAMES,
  producers: [
    {
      assembly: PVP01,
      bundles: [
        {
          ...VS_SALI,
          bundle_id: "rc",
          files: [file("coverage", "coverage.bw", "bigwig", "rc")],
          producer: { id: "read-coverage", version: 1 },
          subject: { assembly: PVP01 },
        },
      ],
      compared_to: null,
      latest: "rc",
      producer: "read-coverage",
      side: "assembly",
    },
    entry([VS_SALI, VS_SALI_OLD], "assembly"),
    entry([VS_PVW1], "assembly"),
  ],
};

// Sal-I's page: the same PvP01 comparison, from the compared side.
const SALI_ASSETS: AssemblyAssetsResponse = {
  accession: SALI,
  assembly_names: NAMES,
  producers: [entry([VS_SALI], "compared_to")],
};

// minimap2 PAF, Sal-I (query) aligned to PvP01 (target): chr14 matches
// chr14 best, with a smaller hit on chr13, and chr13 matches chr13.
const PAF = [
  "NC_009919.1\t3120417\t0\t3000000\t+\tLT635625.2\t3153402\t0\t3000000\t2900000\t3000000\t60",
  "NC_009919.1\t3120417\t0\t50000\t+\tLT635625.2\t3153402\t50000\t100000\t40000\t50000\t60",
  "NC_009918.1\t2066432\t0\t1000000\t-\tLT635625.2\t3153402\t100000\t1100000\t300000\t1000000\t0",
  "NC_009918.1\t2066432\t0\t2000000\t+\tLT635624.2\t2083024\t0\t2000000\t1900000\t2000000\t60",
  "",
].join("\n");

/**
 * A PAF line, as minimap2 writes one, aligning 20 kb of a 30 kb query q1
 * (5,000 to 25,000) to a 110 kb target t1.
 * @param targetStart - Where on t1 the alignment starts.
 * @param matching - The matching bases (column 10).
 * @param type - The alignment type: P for primary, S for secondary.
 * @returns The line.
 */
function repeatLine(
  targetStart: number,
  matching: string | number,
  type: string
): string {
  return [
    ...["q1", 30000, 5000, 25000, "+"],
    ...["t1", 110000, targetStart, targetStart + 20000, matching, 20000, 60],
    `tp:A:${type}`,
  ].join("\t");
}

describe("comparisonLabel", () => {
  it("names the other assembly", () => {
    const comparisons = listComparisons(PVP01_ASSETS);
    expect(comparisons.map((c) => comparisonLabel(c, comparisons))).toEqual([
      `Salvador I (${SALI})`,
      PVW1,
    ]);
  });

  it("tells the two directions of one pair apart", () => {
    // Sal-I aligned to PvP01, and PvP01 aligned to Sal-I.
    const comparisons = listComparisons({
      accession: PVP01,
      assembly_names: NAMES,
      producers: [
        entry([VS_SALI], "assembly"),
        entry([alignment("ga-sali-pvp01", SALI, PVP01)], "compared_to"),
      ],
    });
    expect(comparisons.map((c) => comparisonLabel(c, comparisons))).toEqual([
      `Salvador I (${SALI}), aligned to this assembly`,
      `Salvador I (${SALI}), with this assembly aligned to it`,
    ]);
  });
});

describe("listComparisons", () => {
  it("lists each comparison's latest bundle from the page's side, with names", () => {
    const comparisons = listComparisons(PVP01_ASSETS);
    expect(comparisons).toEqual([
      {
        bundle: VS_SALI,
        other: { accession: SALI, name: "Salvador I" },
        paf: VS_SALI.files[0],
        self: { accession: PVP01, name: "PvP01" },
        side: "assembly",
      },
      {
        bundle: VS_PVW1,
        other: { accession: PVW1 },
        paf: VS_PVW1.files[0],
        self: { accession: PVP01, name: "PvP01" },
        side: "assembly",
      },
    ]);
  });

  it("puts the compared side's own assembly first", () => {
    const [comparison] = listComparisons(SALI_ASSETS);
    expect(comparison.self).toEqual({ accession: SALI, name: "Salvador I" });
    expect(comparison.other).toEqual({ accession: PVP01, name: "PvP01" });
    expect(comparison.side).toBe("compared_to");
  });

  it("skips a comparison with no PAF, and assemblies with none", () => {
    const noPaf = { ...VS_SALI, files: [] };
    expect(
      listComparisons({
        accession: PVP01,
        assembly_names: NAMES,
        producers: [entry([noPaf], "assembly")],
      })
    ).toEqual([]);
    expect(
      listComparisons({
        accession: PVP01,
        assembly_names: NAMES,
        producers: [],
      })
    ).toEqual([]);
  });

  it("skips a comparison whose latest bundle isn't listed", () => {
    const gone = { ...entry([VS_SALI], "assembly"), latest: "ga-gone" };
    expect(
      listComparisons({
        accession: PVP01,
        assembly_names: NAMES,
        producers: [gone],
      })
    ).toEqual([]);
  });
});

describe("summarizePaf", () => {
  it("takes the target as this assembly on the bundle's assembly's page", () => {
    const summary = summarizePaf(PAF, "assembly");
    expect(summary.self).toEqual([
      { length: 3153402, name: "LT635625.2" },
      { length: 2083024, name: "LT635624.2" },
    ]);
    expect(summary.other).toEqual([
      { length: 3120417, name: "NC_009919.1" },
      { length: 2066432, name: "NC_009918.1" },
    ]);
    expect(summary.matches.get("LT635625.2")).toEqual(
      new Map([
        ["NC_009919.1", 2940000],
        ["NC_009918.1", 300000],
      ])
    );
  });

  it("takes the query as this assembly on the compared assembly's page", () => {
    const summary = summarizePaf(PAF, "compared_to");
    expect(summary.self.map(({ name }) => name)).toEqual([
      "NC_009919.1",
      "NC_009918.1",
    ]);
    expect(summary.matches.get("NC_009918.1")).toEqual(
      new Map([
        ["LT635625.2", 300000],
        ["LT635624.2", 1900000],
      ])
    );
  });

  it("doesn't count a secondary alignment's bases again", () => {
    // A 20 kb repeat in the query that fits the target twice, as minimap2
    // writes it: the better fit primary, the other secondary.
    const text = [
      repeatLine(30000, 20000, "P"),
      repeatLine(80000, 19960, "S"),
    ].join("\n");
    const summary = summarizePaf(text, "assembly");
    expect(summary.matches.get("t1")).toEqual(new Map([["q1", 20000]]));
    expect(summary.other).toEqual([{ length: 30000, name: "q1" }]);
  });
});

describe("summarizePaf's checks", () => {
  const LINES = PAF.split("\n").filter(Boolean);

  it("takes blank lines and a trailing newline in its stride", () => {
    const spaced = ["", LINES[0], "", ...LINES.slice(1), "", ""].join("\n");
    expect(summarizePaf(spaced, "assembly")).toEqual(
      summarizePaf(PAF, "assembly")
    );
  });

  it("refuses a line with fewer than 12 columns, naming it", () => {
    const short = LINES[1].split("\t").slice(0, 11).join("\t");
    const text = [LINES[0], "", short, LINES[2]].join("\n");
    expect(() => summarizePaf(text, "assembly")).toThrow(
      new PafError(3, "has 11 columns, not the 12 a PAF line has")
    );
  });

  it.each([
    [1, "query length"],
    [6, "target length"],
    [9, "matching bases"],
  ])("refuses a column %i (%s) that isn't a whole number", (column, label) => {
    for (const bad of ["", "12x", "-5", "1.5", "NaN"]) {
      const columns = LINES[2].split("\t");
      columns[column] = bad;
      const text = [LINES[0], LINES[1], columns.join("\t")].join("\n");
      expect(() => summarizePaf(text, "assembly")).toThrow(
        new PafError(3, `has a ${label} that isn't a whole number`)
      );
    }
  });

  it("checks a secondary alignment's matching bases too", () => {
    const text = repeatLine(80000, "12x", "S");
    expect(() => summarizePaf(text, "assembly")).toThrow(
      new PafError(1, "has a matching bases that isn't a whole number")
    );
  });
});

describe("readPaf", () => {
  /**
   * A response body giving bytes in the pieces it was cut into.
   * @param bytes - The bytes.
   * @param cuts - Where to cut them.
   * @returns The body.
   */
  function body(bytes: Uint8Array, cuts: number[]): ReadableStream<Uint8Array> {
    const ends = [...cuts, bytes.length];
    const pieces = ends.map((end, i) => bytes.slice(i ? ends[i - 1] : 0, end));
    return {
      getReader: () => ({
        read: async (): Promise<ReadableStreamReadResult<Uint8Array>> => {
          const value = pieces.shift();
          return value
            ? { done: false, value }
            : { done: true, value: undefined };
        },
      }),
    } as unknown as ReadableStream<Uint8Array>;
  }

  it("summarizes a PAF read in pieces cut mid-line as it would the whole", async () => {
    const bytes = new TextEncoder().encode(PAF);
    const cuts = [1, 40, Math.floor(bytes.length / 2), bytes.length - 2];
    for (const side of ["assembly", "compared_to"] as const) {
      const { summary } = await readPaf(body(bytes, cuts), side);
      expect(summary).toEqual(summarizePaf(PAF, side));
    }
  });

  it("names a bad line by its place in the whole file, not in its piece", async () => {
    const lines = PAF.split("\n").filter(Boolean);
    const text = [lines[0], "", lines[1], "bad\tline", lines[2], ""].join("\n");
    const bytes = new TextEncoder().encode(text);
    const cuts = [
      1,
      lines[0].length + 1,
      lines[0].length + 5,
      bytes.length - 20,
    ];
    await expect(readPaf(body(bytes, cuts), "assembly")).rejects.toThrow(
      new PafError(4, "has 2 columns, not the 12 a PAF line has")
    );
  });

  it("keeps the bytes it read, for JBrowse to read the same copy", async () => {
    const bytes = new TextEncoder().encode(PAF);
    const { blob } = await readPaf(body(bytes, [7, 300]), "assembly");
    // jsdom's Blob has no arrayBuffer(); its FileReader reads one.
    const read = await new Promise<ArrayBuffer>((resolve) => {
      const reader = new FileReader();
      reader.onload = (): void => resolve(reader.result as ArrayBuffer);
      reader.readAsArrayBuffer(blob);
    });
    expect([...new Uint8Array(read)]).toEqual([...bytes]);
  });
});

describe("defaultPair and rankPartners", () => {
  it("opens on this assembly's longest sequence and its best match", () => {
    expect(defaultPair(summarizePaf(PAF, "assembly"))).toEqual({
      other: "NC_009919.1",
      self: "LT635625.2",
    });
    expect(defaultPair(summarizePaf(PAF, "compared_to"))).toEqual({
      other: "LT635625.2",
      self: "NC_009919.1",
    });
  });

  it("ranks the other's sequences by matching bases, then length", () => {
    const summary = summarizePaf(PAF, "compared_to");
    expect(rankPartners(summary, "NC_009918.1").map((s) => s.name)).toEqual([
      "LT635624.2",
      "LT635625.2",
    ]);
    // Nothing matches an unaligned name, so it's longest first.
    expect(rankPartners(summary, "elsewhere").map((s) => s.name)).toEqual([
      "LT635625.2",
      "LT635624.2",
    ]);
  });

  it("puts a sequence aligned only by secondary alignments before unaligned ones", () => {
    // t-long's one hit is a secondary of q-short's; q-long, longer, aligns
    // only to t-short. t-long should still open on q-short.
    const line = (
      query: [string, number],
      target: [string, number],
      type: string
    ): string =>
      [
        ...[query[0], query[1], 0, 1000, "+"],
        ...[target[0], target[1], 0, 1000, 900, 1000, 60],
        `tp:A:${type}`,
      ].join("\t");
    const text = [
      line(["q-short", 5000], ["t-long", 100000], "S"),
      line(["q-long", 90000], ["t-short", 50000], "P"),
    ].join("\n");
    const summary = summarizePaf(text, "assembly");
    expect(defaultPair(summary)).toEqual({ other: "q-short", self: "t-long" });
    expect(rankPartners(summary, "t-long").map((s) => s.name)).toEqual([
      "q-short",
      "q-long",
    ]);
  });

  it("has no pair for a PAF that aligns nothing", () => {
    expect(defaultPair(summarizePaf("", "assembly"))).toBeUndefined();
  });
});

describe("buildSyntenyConfig", () => {
  const [fromPvp01] = listComparisons(PVP01_ASSETS);
  const [fromSali] = listComparisons(SALI_ASSETS);
  const track = {
    adapter: {
      pafLocation: {
        locationType: "UriLocation",
        uri: `${GALAXY}/ga-pvp01-sali-alignment/display?to_ext=paf`,
      },
      queryAssembly: SALI,
      targetAssembly: PVP01,
      type: "PAFAdapter",
    },
    assemblyNames: [SALI, PVP01],
    name: "alignment (genome-alignment)",
    trackId: "ga-pvp01-sali",
    type: "SyntenyTrack",
  };

  it("is the whole config for one comparison", () => {
    /**
     * An assembly as JBrowse reads it from its UCSC GenArk hub.
     * @param accession - The assembly's accession.
     * @param hub - Its hub directory.
     * @param displayName - Its short name.
     * @returns The assembly config.
     */
    const assembly = (
      accession: string,
      hub: string,
      displayName: string
    ): unknown => ({
      displayName,
      name: accession,
      refNameAliases: {
        adapter: {
          location: {
            locationType: "UriLocation",
            uri: `https://hgdownload.soe.ucsc.edu/hubs/${hub}/${accession}/${accession}.chromAlias.txt`,
          },
          type: "RefNameAliasAdapter",
        },
      },
      sequence: {
        adapter: {
          twoBitLocation: {
            locationType: "UriLocation",
            uri: `https://hgdownload.soe.ucsc.edu/hubs/${hub}/${accession}/${accession}.2bit`,
          },
          type: "TwoBitAdapter",
        },
        trackId: `${accession}-reference`,
        type: "ReferenceSequenceTrack",
      },
    });
    expect(buildSyntenyConfig(fromPvp01)).toEqual({
      assemblies: [
        assembly(PVP01, "GCA/900/093/555", "PvP01"),
        assembly(SALI, "GCF/000/002/415", "Salvador I"),
      ],
      defaultSession: {
        name: "PvP01 vs Salvador I",
        useWorkspaces: false,
        views: [
          {
            init: {
              tracks: ["ga-pvp01-sali"],
              views: [{ assembly: PVP01 }, { assembly: SALI }],
            },
            type: "DotplotView",
          },
        ],
      },
      tracks: [track],
    });
  });

  it("reads both assemblies from UCSC and the PAF from Galaxy", () => {
    const config = buildSyntenyConfig(fromPvp01);
    expect(
      config.assemblies.map(({ displayName, name }) => [name, displayName])
    ).toEqual([
      [PVP01, "PvP01"],
      [SALI, "Salvador I"],
    ]);
    expect(config.assemblies[1].sequence.adapter.twoBitLocation.uri).toBe(
      `https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/415/${SALI}/${SALI}.2bit`
    );
    expect(config.tracks).toEqual([track]);
  });

  it("reads the PAF from the copy the section already fetched", () => {
    // Otherwise JBrowse fetches the whole PAF from Galaxy a second time.
    const copy = "blob:http://localhost/the-paf";
    expect(buildSyntenyConfig(fromPvp01, copy).tracks).toEqual([
      {
        ...track,
        adapter: {
          ...track.adapter,
          pafLocation: { locationType: "UriLocation", uri: copy },
        },
      },
    ]);
  });

  it("keeps the PAF's query and target on the compared side's page", () => {
    expect(buildSyntenyConfig(fromSali).tracks).toEqual([track]);
  });

  it("opens on a dotplot with this assembly on its x axis", () => {
    expect(buildSyntenyConfig(fromSali).defaultSession).toEqual({
      name: "Salvador I vs PvP01",
      useWorkspaces: false,
      views: [
        {
          init: {
            tracks: ["ga-pvp01-sali"],
            views: [{ assembly: SALI }, { assembly: PVP01 }],
          },
          type: "DotplotView",
        },
      ],
    });
  });

  it("puts this assembly on top of a linear synteny view of the pair", () => {
    const pair = { other: "LT635625.2", self: "NC_009919.1" };
    expect(buildLinearSyntenyInit(fromSali, pair)).toEqual({
      tracks: [["ga-pvp01-sali"]],
      views: [
        {
          assembly: SALI,
          loc: "NC_009919.1",
          tracks: [`${SALI}-reference`],
        },
        {
          assembly: PVP01,
          loc: "LT635625.2",
          tracks: [`${PVP01}-reference`],
        },
      ],
    });
  });

  it("gives each row its assembly's reference sequence as a track", () => {
    const config = buildSyntenyConfig(fromPvp01);
    const init = buildLinearSyntenyInit(fromPvp01, {
      other: "NC_009919.1",
      self: "LT635625.2",
    });
    expect(init.views.map(({ tracks }) => tracks)).toEqual(
      config.assemblies.map(({ sequence }) => [sequence.trackId])
    );
  });
});

describe("loadLinearSyntenyView", () => {
  it("loads the linear synteny view's type before handing the app back", async () => {
    let finishLoading = (): void => undefined;
    const preloadSessionTypes = jest.fn(
      () =>
        new Promise<void>((resolve) => {
          finishLoading = resolve;
        })
    );
    const app = { pluginManager: { preloadSessionTypes } };
    let handedBack = false;
    const result = loadLinearSyntenyView(app).then((loadedApp) => {
      handedBack = true;
      return loadedApp;
    });
    // Let any pending callbacks run: the app must not come back while its
    // view type is still loading.
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(handedBack).toBe(false);
    finishLoading();
    await expect(result).resolves.toBe(app);
    expect(preloadSessionTypes).toHaveBeenCalledWith({
      views: [{ type: "LinearSyntenyView" }],
    });
  });
});

describe("showPair", () => {
  const init: LinearSyntenyInit = {
    tracks: [["ga-pvp01-sali"]],
    views: [
      { assembly: PVP01, loc: "LT635617.2", tracks: [] },
      { assembly: SALI, loc: "NC_009911.1", tracks: [] },
    ],
  };

  /**
   * A row of a linear synteny view that records where it's sent.
   * @returns The row.
   */
  function row(): SyntenyRow & { navToLocString: jest.Mock } {
    return { navToLocString: jest.fn().mockResolvedValue(undefined) };
  }

  /**
   * A session holding the given views, which records views it's asked to add.
   * @param views - The session's views.
   * @returns The session.
   */
  function session(
    views: SyntenySession["views"]
  ): SyntenySession & { addView: jest.Mock } {
    return { addView: jest.fn(), views };
  }

  it("adds a linear synteny view under the dotplot when there's none", () => {
    const fake = session([{ type: "DotplotView" }]);
    showPair(fake, init);
    expect(fake.addView).toHaveBeenCalledWith("LinearSyntenyView", { init });
  });

  it("moves an open view's rows to the pair, leaving the dotplot", () => {
    const rows = [row(), row()];
    const setInit = jest.fn();
    const fake = session([
      { type: "DotplotView" },
      { setInit, type: "LinearSyntenyView", views: rows },
    ]);
    showPair(fake, init);
    expect(rows[0].navToLocString).toHaveBeenCalledWith("LT635617.2", PVP01);
    expect(rows[1].navToLocString).toHaveBeenCalledWith("NC_009911.1", SALI);
    expect(setInit).not.toHaveBeenCalled();
    expect(fake.addView).not.toHaveBeenCalled();
  });

  it("warns, rather than throwing, when a row can't be moved", async () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    try {
      const rows = [row(), row()];
      const error = new Error("no such sequence");
      rows[0].navToLocString.mockRejectedValue(error);
      const fake = session([{ type: "LinearSyntenyView", views: rows }]);
      showPair(fake, init);
      // The other row still moves.
      expect(rows[1].navToLocString).toHaveBeenCalledWith("NC_009911.1", SALI);
      await Promise.resolve();
      expect(warn).toHaveBeenCalledTimes(1);
      expect(warn).toHaveBeenCalledWith(
        "Couldn't show LT635617.2 in the synteny view",
        error
      );
    } finally {
      warn.mockRestore();
    }
  });

  it("gives a view that's still opening the new pair to open instead", () => {
    const setInit = jest.fn();
    const opening = { ...init, views: [...init.views].reverse() };
    const fake = session([
      { init: opening, setInit, type: "LinearSyntenyView", views: [] },
    ]);
    showPair(fake, init);
    expect(setInit).toHaveBeenCalledWith(init);
    expect(fake.addView).not.toHaveBeenCalled();
  });
});

describe("short names", () => {
  it("label JBrowse's assemblies by name, or by accession without one", () => {
    const [, withUnnamed] = listComparisons(PVP01_ASSETS);
    const config = buildSyntenyConfig(withUnnamed);
    expect(config.assemblies.map(({ displayName }) => displayName)).toEqual([
      "PvP01",
      undefined,
    ]);
    expect(config.defaultSession.name).toBe(`PvP01 vs ${PVW1}`);
    expect(assemblyShortName(withUnnamed.other)).toBe(PVW1);
  });
});

describe("buildComparisonDownloads", () => {
  it("offers the PAF and RO-Crate at their stable URLs", () => {
    const [comparison] = listComparisons(SALI_ASSETS);
    expect(buildComparisonDownloads(comparison)).toEqual([
      {
        filename: "alignment.paf",
        producer: "genome-alignment",
        publishedAt: "2026-11-25T01:26:19Z",
        url: "/api/v1/assets/files/bundles/ga-pvp01-sali/alignment.paf",
      },
      {
        filename: "ro-crate.zip",
        producer: "genome-alignment",
        publishedAt: "2026-11-25T01:26:19Z",
        url: "/api/v1/assets/files/bundles/ga-pvp01-sali/ro-crate.zip",
      },
    ]);
  });

  it("prefixes stable URLs with the backend's origin when it has its own", async () => {
    const original = process.env.NEXT_PUBLIC_BACKEND_URL;
    process.env.NEXT_PUBLIC_BACKEND_URL = "https://api.example.org";
    try {
      await jest.isolateModulesAsync(async () => {
        const { buildComparisonDownloads: build } =
          await import("@brc/views/EntityView/assembly/components/Synteny/utils");
        const [comparison] = listComparisons(SALI_ASSETS);
        expect(build(comparison).map((d) => d.url)).toEqual([
          "https://api.example.org/api/v1/assets/files/bundles/ga-pvp01-sali/alignment.paf",
          "https://api.example.org/api/v1/assets/files/bundles/ga-pvp01-sali/ro-crate.zip",
        ]);
      });
    } finally {
      if (original === undefined) delete process.env.NEXT_PUBLIC_BACKEND_URL;
      else process.env.NEXT_PUBLIC_BACKEND_URL = original;
    }
  });
});

describe("formatLength", () => {
  it("picks Mb, kb or bp", () => {
    expect(formatLength(3153402)).toBe("3.15 Mb");
    expect(formatLength(43672)).toBe("43.7 kb");
    expect(formatLength(512)).toBe("512 bp");
  });
});
