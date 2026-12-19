import {
  buildGenArkTracks,
  fetchGenArkTracks,
  parseTrackDb,
  TRACK_DB_TIMEOUT_MS,
} from "@brc/views/EntityView/assembly/components/GenomeBrowser/genarkTracks";

const REFSEQ_ACCESSION = "GCF_014117465.1";
const REFSEQ_HUB =
  "https://hgdownload.soe.ucsc.edu/hubs/GCF/014/117/465/GCF_014117465.1";

const REFSEQ_TRACK_DB = `
# Assembly hub tracks
track assembly
shortLabel Assembly
bigDataUrl bbi/GCF_014117465.1_ASM1411746v1.assembly.bb

track gc5Base
shortLabel GC Percent
type bigWig 0 100
bigDataUrl bbi/GCF_014117465.1_ASM1411746v1.gc5Base.bw

track repeatMasker
shortLabel RepeatMasker
type bigRmsk 9 +
bigDataUrl bbi/GCF_014117465.1_ASM1411746v1.rmsk.bb

track simpleRepeat
shortLabel Simple Repeats
type bigBed 4 +
bigDataUrl bbi/GCF_014117465.1_ASM1411746v1.simpleRepeat.bb

track refSeqComposite
compositeTrack on
shortLabel NCBI RefSeq

        track ncbiRefSeq
        parent refSeqComposite on
        shortLabel RefSeq All
        type bigGenePred
        bigDataUrl bbi/GCF_014117465.1_ASM1411746v1.ncbiRefSeq.bb

        track ncbiRefSeqPsl
        parent refSeqComposite off
        type bigPsl
        bigDataUrl bbi/GCF_014117465.1_ASM1411746v1.bigPsl.bb

track allGaps
shortLabel All Gaps
type bigBed 3
bigDataUrl bbi/GCF_014117465.1_ASM1411746v1.allGaps.bb

track augustus
shortLabel Augustus
type bigGenePred
bigDataUrl bbi/GCF_014117465.1_ASM1411746v1.augustus.bb

track xenoRefGene
shortLabel Xeno RefGene
type bigGenePred
bigDataUrl bbi/GCF_014117465.1_ASM1411746v1.xenoRefGene.bb
`;

describe("parseTrackDb", () => {
  it("parses top-level and indented subtrack stanzas and ignores comments", () => {
    const stanzas = parseTrackDb(REFSEQ_TRACK_DB);
    expect(stanzas.map((s) => s.track)).toEqual([
      "assembly",
      "gc5Base",
      "repeatMasker",
      "simpleRepeat",
      "refSeqComposite",
      "ncbiRefSeq",
      "ncbiRefSeqPsl",
      "allGaps",
      "augustus",
      "xenoRefGene",
    ]);
    const refSeq = stanzas.find((s) => s.track === "ncbiRefSeq");
    expect(refSeq?.fields.bigDataUrl).toBe(
      "bbi/GCF_014117465.1_ASM1411746v1.ncbiRefSeq.bb"
    );
  });

  it("handles CRLF line endings and backslash line continuations", () => {
    const text =
      "track gc5Base\r\n" +
      "longLabel GC Percent \\\r\n" +
      "in 5-Base Windows\r\n" +
      "bigDataUrl bbi/test.gc5Base.bw\r\n";
    const [stanza] = parseTrackDb(text);
    expect(stanza.track).toBe("gc5Base");
    expect(stanza.fields.longLabel).toBe("GC Percent in 5-Base Windows");
    expect(stanza.fields.bigDataUrl).toBe("bbi/test.gc5Base.bw");
  });

  it("flushes back-to-back stanzas without a blank-line separator", () => {
    const text =
      "track ncbiRefSeq\nbigDataUrl bbi/a.bb\ntrack gc5Base\nbigDataUrl bbi/b.bw\n";
    const stanzas = parseTrackDb(text);
    expect(stanzas.map((s) => [s.track, s.fields.bigDataUrl])).toEqual([
      ["ncbiRefSeq", "bbi/a.bb"],
      ["gc5Base", "bbi/b.bw"],
    ]);
  });
});

describe("buildGenArkTracks", () => {
  it("selects curated tracks and opens only ncbiRefSeq by default when RefSeq is present", () => {
    const result = buildGenArkTracks(REFSEQ_ACCESSION, REFSEQ_TRACK_DB);
    expect(result.tracks.map((t) => t.trackId)).toEqual([
      `genark-${REFSEQ_ACCESSION}-ncbiRefSeq`,
      `genark-${REFSEQ_ACCESSION}-augustus`,
      `genark-${REFSEQ_ACCESSION}-xenoRefGene`,
      `genark-${REFSEQ_ACCESSION}-gc5Base`,
      `genark-${REFSEQ_ACCESSION}-repeatMasker`,
      `genark-${REFSEQ_ACCESSION}-simpleRepeat`,
      `genark-${REFSEQ_ACCESSION}-allGaps`,
    ]);
    expect(result.defaultTrack?.trackId).toBe(
      `genark-${REFSEQ_ACCESSION}-ncbiRefSeq`
    );

    const refSeq = result.tracks[0];
    expect(refSeq).toEqual({
      adapter: {
        bigBedLocation: {
          locationType: "UriLocation",
          uri: `${REFSEQ_HUB}/bbi/GCF_014117465.1_ASM1411746v1.ncbiRefSeq.bb`,
        },
        type: "BigBedAdapter",
      },
      assemblyNames: [REFSEQ_ACCESSION],
      category: ["Genes"],
      name: "NCBI RefSeq genes",
      trackId: `genark-${REFSEQ_ACCESSION}-ncbiRefSeq`,
      type: "FeatureTrack",
    });

    const gc = result.tracks.find((t) => t.trackId.endsWith("-gc5Base"));
    expect(gc).toEqual({
      adapter: {
        bigWigLocation: {
          locationType: "UriLocation",
          uri: `${REFSEQ_HUB}/bbi/GCF_014117465.1_ASM1411746v1.gc5Base.bw`,
        },
        type: "BigWigAdapter",
      },
      assemblyNames: [REFSEQ_ACCESSION],
      category: ["Sequence"],
      name: "GC percent (5 bp)",
      trackId: `genark-${REFSEQ_ACCESSION}-gc5Base`,
      type: "QuantitativeTrack",
    });

    const xeno = result.tracks.find((t) => t.trackId.endsWith("-xenoRefGene"));
    expect(xeno?.name).toBe("RefSeq mRNAs (other species)");

    const rmsk = result.tracks.find((t) => t.trackId.endsWith("-repeatMasker"));
    expect(rmsk?.adapter).toEqual({
      bigBedLocation: {
        locationType: "UriLocation",
        uri: `${REFSEQ_HUB}/bbi/GCF_014117465.1_ASM1411746v1.rmsk.bb`,
      },
      disableGeneHeuristic: true,
      type: "BigBedAdapter",
    });
  });

  it("prefers veupathGenes over ncbiRefSeq, ncbiGene, and augustus as default", () => {
    const text = `
track augustus
bigDataUrl bbi/test.augustus.bb

track ncbiGene
bigDataUrl bbi/test.ncbiGene.bb

track ncbiRefSeq
bigDataUrl bbi/test.ncbiRefSeq.bb

track veupathGenes
bigDataUrl bbi/test.veupathGenes.bb
`;
    const result = buildGenArkTracks("GCA_900093555.2", text);
    expect(result.defaultTrack?.trackId).toBe(
      "genark-GCA_900093555.2-veupathGenes"
    );
  });

  it("falls back to ncbiGene and then augustus when higher-priority genes are absent", () => {
    const withNcbiGene = buildGenArkTracks(
      "GCA_900093555.2",
      "track augustus\nbigDataUrl bbi/a.augustus.bb\n\ntrack ncbiGene\nbigDataUrl bbi/a.ncbiGene.bb\n"
    );
    expect(withNcbiGene.defaultTrack?.trackId).toBe(
      "genark-GCA_900093555.2-ncbiGene"
    );

    const augustusOnly = buildGenArkTracks(
      "GCA_002864195.1",
      "track augustus\nbigDataUrl bbi/a.augustus.bb\n\ntrack xenoRefGene\nbigDataUrl bbi/a.xenoRefGene.bb\n"
    );
    expect(augustusOnly.defaultTrack?.trackId).toBe(
      "genark-GCA_002864195.1-augustus"
    );
  });

  it("leaves defaultTrack undefined when only non-gene tracks exist", () => {
    const result = buildGenArkTracks(
      "GCF_009858895.2",
      "track gc5Base\nbigDataUrl bbi/a.gc5Base.bw\n"
    );
    expect(result.tracks).toHaveLength(1);
    expect(result.defaultTrack).toBeUndefined();
  });

  it("keeps the first stanza when a track name appears twice", () => {
    const text =
      "track ncbiRefSeq\nbigDataUrl bbi/first.bb\n\ntrack ncbiRefSeq\nbigDataUrl bbi/second.bb\n";
    const result = buildGenArkTracks(REFSEQ_ACCESSION, text);
    expect(result.tracks).toHaveLength(1);
    expect(result.tracks[0].adapter).toEqual({
      bigBedLocation: {
        locationType: "UriLocation",
        uri: `${REFSEQ_HUB}/bbi/first.bb`,
      },
      type: "BigBedAdapter",
    });
  });

  it("rejects off-origin, protocol-relative, http-downgrade, and mismatched-extension URLs", () => {
    const text = `
track ncbiRefSeq
bigDataUrl https://evil.example/a.ncbiRefSeq.bb

track ncbiGene
bigDataUrl //evil.example/a.ncbiGene.bb

track veupathGenes
bigDataUrl http://hgdownload.soe.ucsc.edu/hubs/GCF/014/117/465/GCF_014117465.1/bbi/a.bb

track augustus
bigDataUrl bbi/a.augustus.gtf.gz

track gc5Base
bigDataUrl bbi/a.gc5Base.bb
`;
    const result = buildGenArkTracks(REFSEQ_ACCESSION, text);
    expect(result.tracks).toEqual([]);
    expect(result.defaultTrack).toBeUndefined();
  });
});

describe("fetchGenArkTracks", () => {
  const originalFetch = global.fetch;

  afterEach(() => {
    jest.useRealTimers();
    global.fetch = originalFetch;
  });

  it("fetches trackDb.txt from the assembly's UCSC hub and builds tracks", async () => {
    const mockFetch = jest.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: () => Promise.resolve(REFSEQ_TRACK_DB),
    });
    global.fetch = mockFetch as unknown as typeof fetch;

    const result = await fetchGenArkTracks(REFSEQ_ACCESSION);
    expect(mockFetch).toHaveBeenCalledWith(
      `${REFSEQ_HUB}/trackDb.txt`,
      expect.objectContaining({ signal: expect.any(AbortSignal) })
    );
    expect(result.defaultTrack?.trackId).toBe(
      `genark-${REFSEQ_ACCESSION}-ncbiRefSeq`
    );
  });

  it("throws when UCSC returns a non-OK status", async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: false,
      status: 404,
      text: () => Promise.resolve("Not Found"),
    }) as unknown as typeof fetch;

    await expect(fetchGenArkTracks(REFSEQ_ACCESSION)).rejects.toThrow(
      `UCSC GenArk trackDb.txt returned 404 for ${REFSEQ_ACCESSION}`
    );
  });

  it.each([
    ["is empty", ""],
    ["has only comments", "# nothing here\n\n"],
  ])("throws when trackDb.txt %s", async (_label, text) => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: () => Promise.resolve(text),
    }) as unknown as typeof fetch;

    await expect(fetchGenArkTracks(REFSEQ_ACCESSION)).rejects.toThrow(
      `UCSC GenArk trackDb.txt for ${REFSEQ_ACCESSION} has no tracks`
    );
  });

  it("does not throw when trackDb.txt has tracks but none are curated", async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: () => Promise.resolve("track cytoBandIdeo\nshortLabel Bands\n"),
    }) as unknown as typeof fetch;

    await expect(fetchGenArkTracks(REFSEQ_ACCESSION)).resolves.toEqual({
      defaultTrack: undefined,
      tracks: [],
    });
  });

  it("aborts a hung trackDb.txt request after TRACK_DB_TIMEOUT_MS", async () => {
    jest.useFakeTimers();
    global.fetch = jest.fn((_url: string, init?: RequestInit) => {
      return new Promise((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(new DOMException("Aborted", "AbortError"));
        });
      });
    }) as unknown as typeof fetch;

    const promise = fetchGenArkTracks(REFSEQ_ACCESSION);
    jest.advanceTimersByTime(TRACK_DB_TIMEOUT_MS);
    await expect(promise).rejects.toThrow("Aborted");
  });

  it("propagates both an in-flight external abort and an already-aborted signal", async () => {
    let seenSignal: AbortSignal | undefined;
    global.fetch = jest.fn((_url: string, init?: RequestInit) => {
      seenSignal = init?.signal ?? undefined;
      return new Promise((_resolve, reject) => {
        if (init?.signal?.aborted) {
          reject(new DOMException("Already aborted", "AbortError"));
          return;
        }
        init?.signal?.addEventListener("abort", () => {
          reject(new DOMException("External abort", "AbortError"));
        });
      });
    }) as unknown as typeof fetch;

    const inFlight = new AbortController();
    const first = fetchGenArkTracks(REFSEQ_ACCESSION, inFlight.signal);
    inFlight.abort();
    await expect(first).rejects.toThrow("External abort");

    const preAborted = new AbortController();
    preAborted.abort();
    await expect(
      fetchGenArkTracks(REFSEQ_ACCESSION, preAborted.signal)
    ).rejects.toThrow("Already aborted");
    expect(seenSignal?.aborted).toBe(true);
  });
});
