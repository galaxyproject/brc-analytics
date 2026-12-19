import { createBrcTheme } from "@brc/theme/theme";
import { type Props as JBrowseViewProps } from "@brc/views/EntityView/assembly/components/GenomeBrowser/components/JBrowseView/types";
import { GenomeBrowser } from "@brc/views/EntityView/assembly/components/GenomeBrowser/genomeBrowser";
import { ThemeProvider } from "@mui/material";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import {
  type DefaultOptions,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { type JSX } from "react";

const mockGet = jest.fn();
jest.mock("ky", () => ({
  __esModule: true,
  default: {
    // Delegate at call time: create() runs while this module is still
    // initialising, so naming the jest.fn() directly would hit the TDZ.
    create: (): unknown => ({
      get: (...args: unknown[]): unknown => mockGet(...args),
    }),
  },
}));

const mockUseFeatureFlag = jest.fn();
jest.mock(
  "@databiosphere/findable-ui/lib/hooks/useFeatureFlag/useFeatureFlag",
  () => ({ useFeatureFlag: (): boolean => mockUseFeatureFlag() })
);

const mockViewerConfigs: JBrowseViewProps["config"][] = [];

// JBrowse ships as ESM, which Jest won't load; the section's own logic is
// what's under test, so the lazily loaded viewer is a stub.
jest.mock("next/dynamic", () => ({
  __esModule: true,
  default: (): ((props: JBrowseViewProps) => JSX.Element) =>
    function StubViewer({ config }: JBrowseViewProps): JSX.Element {
      mockViewerConfigs.push(config);
      return <div data-testid="jbrowse" />;
    },
}));

const ACCESSION = "GCF_009858895.2";
const BUNDLE_ID = "read-coverage-v1-GCF_009858895.2-7de8c9abc64d-b70aae62";
const STABLE = `/api/v1/assets/files/bundles/${BUNDLE_ID}`;

/**
 * A published file.
 * @param role - Its role.
 * @param filename - Its filename.
 * @param datatype - Its Galaxy datatype.
 * @returns The file.
 */
function file(
  role: string,
  filename: string,
  datatype: string
): AssemblyAssetsResponse["producers"][0]["bundles"][0]["files"][0] {
  return {
    datatype,
    filename,
    index: null,
    role,
    size: 1,
    stable_url: `${STABLE}/${filename}`,
    url: `http://localhost:8080/api/datasets/${role}/display`,
  };
}

const PUBLISHED: AssemblyAssetsResponse = {
  accession: ACCESSION,
  assembly_names: {},
  producers: [
    {
      assembly: ACCESSION,
      bundles: [
        {
          bundle_id: BUNDLE_ID,
          files: [
            file("coverage", "coverage.bw", "bigwig"),
            file("mapping-stats", "mapping-stats.tsv", "tabular"),
          ],
          producer: { id: "read-coverage", version: 1 },
          published_at: "2026-11-24T23:41:10Z",
          ro_crate: file("ro-crate", "ro-crate.zip", "zip"),
          subject: { assembly: ACCESSION },
        },
      ],
      compared_to: null,
      latest: BUNDLE_ID,
      producer: "read-coverage",
      side: "assembly",
    },
  ],
};

const ALIGNMENT_ID =
  "genome-alignment-v1-GCF_009858895.2-0578f6243fdf-138c028a";

// Only a comparison with another assembly, as on PvP01's page.
const COMPARISON_ONLY: AssemblyAssetsResponse = {
  accession: ACCESSION,
  assembly_names: {},
  producers: [
    {
      assembly: ACCESSION,
      bundles: [
        {
          bundle_id: ALIGNMENT_ID,
          files: [file("alignment", "alignment.paf", "paf")],
          producer: { id: "genome-alignment", version: 1 },
          published_at: "2026-11-25T01:26:19Z",
          ro_crate: file("ro-crate", "ro-crate.zip", "zip"),
          subject: { assembly: ACCESSION, compared_to: "GCF_000864765.1" },
        },
      ],
      compared_to: "GCF_000864765.1",
      latest: ALIGNMENT_ID,
      producer: "genome-alignment",
      side: "assembly",
    },
  ],
};

const GENARK_TRACK_DB = `
track ncbiGene
bigDataUrl bbi/${ACCESSION}_ASM985889v3.ncbiGene.bb

track gc5Base
bigDataUrl bbi/${ACCESSION}_ASM985889v3.gc5Base.bw
`;

// A hub with tracks, none of them curated: GenArk loads fine but adds nothing,
// so tests about published assets aren't shaped by GenArk.
const NO_CURATED_TRACK_DB = `
track cytoBandIdeo
shortLabel Chromosome Band (Ideogram)
`;

const GENARK_FAILED = "UCSC GenArk tracks couldn't be loaded.";

const originalFetch = global.fetch;
const mockFetch = jest.fn();

/**
 * Render the section under the site theme, with a query client that
 * doesn't retry unless told to.
 * @param accession - Assembly accession to render.
 * @param queries - Query defaults overriding the no-retry default.
 * @returns The render result and query client.
 */
function renderSection(
  accession: string = ACCESSION,
  queries: DefaultOptions["queries"] = { retry: false }
): {
  container: HTMLElement;
  queryClient: QueryClient;
  rerender: (nextAccession: string) => void;
} {
  const queryClient = new QueryClient({ defaultOptions: { queries } });
  const wrap = (acc: string): JSX.Element => (
    <ThemeProvider theme={createBrcTheme()}>
      <QueryClientProvider client={queryClient}>
        <GenomeBrowser accession={acc} />
      </QueryClientProvider>
    </ThemeProvider>
  );
  const result = render(wrap(accession));
  return {
    container: result.container,
    queryClient,
    rerender: (nextAccession: string): void => {
      result.rerender(wrap(nextAccession));
    },
  };
}

/**
 * A ky response stub.
 * @param body - What the request resolves to, or an Error it rejects with.
 * @returns An object shaped like ky's response promise.
 */
function respond(body: unknown): { json: () => Promise<unknown> } {
  return {
    json: () =>
      body instanceof Error ? Promise.reject(body) : Promise.resolve(body),
  };
}

/**
 * Stub UCSC trackDb.txt fetch responses.
 * @param text - trackDb.txt body.
 */
function mockGenArkResponse(text: string): void {
  mockFetch.mockResolvedValue({
    ok: true,
    status: 200,
    text: () => Promise.resolve(text),
  });
}

beforeEach(() => {
  mockGet.mockReset();
  mockFetch.mockReset();
  mockViewerConfigs.length = 0;
  mockUseFeatureFlag.mockReturnValue(true);
  mockGenArkResponse(NO_CURATED_TRACK_DB);
  global.fetch = mockFetch as unknown as typeof fetch;
});

afterAll(() => {
  global.fetch = originalFetch;
});

describe("GenomeBrowser", () => {
  it("shows the viewer and downloads for a published assembly", async () => {
    mockGet.mockReturnValue(respond(PUBLISHED));
    renderSection();
    expect(await screen.findByText("Genome browser")).toBeTruthy();
    expect(screen.getByTestId("jbrowse")).toBeTruthy();
    expect(
      screen.getByRole("link", { name: "mapping-stats.tsv" })
    ).toHaveProperty("href", `http://localhost${STABLE}/mapping-stats.tsv`);
    expect(screen.getByRole("link", { name: "ro-crate.zip" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "coverage.bw" })).toBeNull();
    expect(mockGet).toHaveBeenCalledWith(
      `assets/assemblies/${ACCESSION}`,
      expect.anything()
    );
  });

  it("shows the downloads without a viewer when no file can be a track", async () => {
    const [producer] = PUBLISHED.producers;
    const [bundle] = producer.bundles;
    mockGet.mockReturnValue(
      respond({
        ...PUBLISHED,
        producers: [
          {
            ...producer,
            bundles: [
              {
                ...bundle,
                files: [file("mapping-stats", "mapping-stats.tsv", "tabular")],
              },
            ],
          },
        ],
      })
    );
    renderSection();
    expect(
      await screen.findByRole("link", { name: "mapping-stats.tsv" })
    ).toBeTruthy();
    expect(screen.getByText("Genome browser")).toBeTruthy();
    expect(screen.queryByTestId("jbrowse")).toBeNull();
  });

  it("renders nothing, and asks for nothing, with the flag off", () => {
    mockUseFeatureFlag.mockReturnValue(false);
    const { container } = renderSection();
    expect(container.innerHTML).toBe("");
    expect(mockGet).not.toHaveBeenCalled();
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("renders a collapsed prompt for GenArk-only assemblies and opens JBrowse on click", async () => {
    mockGet.mockReturnValue(respond({ accession: ACCESSION, producers: [] }));
    mockGenArkResponse(GENARK_TRACK_DB);
    const { rerender } = renderSection();

    expect(
      await screen.findByText(
        "2 UCSC GenArk tracks available (NCBI GenBank genes shown by default)."
      )
    ).toBeTruthy();
    expect(screen.queryByTestId("jbrowse")).toBeNull();

    fireEvent.click(
      screen.getByRole("button", { name: "Open genome browser" })
    );
    expect(await screen.findByTestId("jbrowse")).toBeTruthy();
    expect(mockViewerConfigs.at(-1)?.tracks.map((t) => t.trackId)).toEqual([
      `genark-${ACCESSION}-ncbiGene`,
      `genark-${ACCESSION}-gc5Base`,
    ]);
    expect(mockViewerConfigs.at(-1)?.defaultTrackIds).toEqual([
      `genark-${ACCESSION}-ncbiGene`,
    ]);

    // Switching to another assembly resets the collapsed state.
    rerender("GCF_000002765.6");
    expect(
      await screen.findByRole("button", { name: "Open genome browser" })
    ).toBeTruthy();
    expect(screen.queryByTestId("jbrowse")).toBeNull();
  });

  it("merges GenArk tracks with published asset tracks and opens automatically", async () => {
    mockGet.mockReturnValue(respond(PUBLISHED));
    mockGenArkResponse(GENARK_TRACK_DB);
    renderSection();

    expect(await screen.findByTestId("jbrowse")).toBeTruthy();
    expect(mockViewerConfigs.at(-1)?.tracks.map((t) => t.trackId)).toEqual([
      `${BUNDLE_ID}-coverage`,
      `genark-${ACCESSION}-ncbiGene`,
      `genark-${ACCESSION}-gc5Base`,
    ]);
    expect(mockViewerConfigs.at(-1)?.defaultTrackIds).toEqual([
      `${BUNDLE_ID}-coverage`,
      `genark-${ACCESSION}-ncbiGene`,
    ]);
  });

  it("does not flash the collapsed prompt or remount when GenArk settles before published assets", async () => {
    let resolveAssets!: (value: AssemblyAssetsResponse) => void;
    const pendingAssets = new Promise<AssemblyAssetsResponse>((resolve) => {
      resolveAssets = resolve;
    });
    mockGet.mockReturnValue({ json: () => pendingAssets });
    mockGenArkResponse(GENARK_TRACK_DB);

    const { container, queryClient } = renderSection();
    await waitFor(() =>
      expect(
        queryClient.getQueryState(["genark-tracks", ACCESSION])?.status
      ).toBe("success")
    );
    // GenArk is ready, but assets are still in flight: no prompt flash, no premature viewer.
    expect(
      screen.queryByRole("button", { name: "Open genome browser" })
    ).toBeNull();
    expect(screen.queryByTestId("jbrowse")).toBeNull();
    expect(container.innerHTML).toBe("");

    resolveAssets(PUBLISHED);
    expect(await screen.findByTestId("jbrowse")).toBeTruthy();
    expect(mockViewerConfigs.length).toBeGreaterThan(0);
    for (const cfg of mockViewerConfigs) {
      expect(cfg.tracks.map((t) => t.trackId)).toEqual([
        `${BUNDLE_ID}-coverage`,
        `genark-${ACCESSION}-ncbiGene`,
        `genark-${ACCESSION}-gc5Base`,
      ]);
      expect(cfg.defaultTrackIds).toEqual([
        `${BUNDLE_ID}-coverage`,
        `genark-${ACCESSION}-ncbiGene`,
      ]);
    }
  });

  it("does not mount the viewer until trackDb.txt settles when published assets settle first", async () => {
    let resolveTrackDb!: (response: unknown) => void;
    mockFetch.mockReturnValue(
      new Promise((resolve) => {
        resolveTrackDb = resolve;
      })
    );
    mockGet.mockReturnValue(respond(PUBLISHED));

    const { queryClient } = renderSection();
    // Downloads don't depend on GenArk, so they show while trackDb.txt is
    // still in flight; the viewer must not mount with asset tracks alone.
    expect(
      await screen.findByRole("link", { name: "mapping-stats.tsv" })
    ).toBeTruthy();
    expect(
      queryClient.getQueryState(["assembly-assets", ACCESSION])?.status
    ).toBe("success");
    expect(
      queryClient.getQueryState(["genark-tracks", ACCESSION])?.status
    ).toBe("pending");
    expect(screen.queryByTestId("jbrowse")).toBeNull();
    expect(mockViewerConfigs).toHaveLength(0);

    resolveTrackDb({
      ok: true,
      status: 200,
      text: () => Promise.resolve(GENARK_TRACK_DB),
    });
    expect(await screen.findByTestId("jbrowse")).toBeTruthy();
    expect(mockViewerConfigs.length).toBeGreaterThan(0);
    for (const cfg of mockViewerConfigs) {
      expect(cfg.tracks.map((t) => t.trackId)).toEqual([
        `${BUNDLE_ID}-coverage`,
        `genark-${ACCESSION}-ncbiGene`,
        `genark-${ACCESSION}-gc5Base`,
      ]);
    }
  });

  it("does not hold the GenArk prompt behind the asset API's retry backoff", async () => {
    mockGet.mockReturnValue(respond(new TypeError("Failed to fetch")));
    mockGenArkResponse(GENARK_TRACK_DB);

    const { queryClient } = renderSection(ACCESSION, {
      retry: 1,
      retryDelay: 60_000,
    });
    try {
      expect(
        await screen.findByRole("button", { name: "Open genome browser" })
      ).toBeTruthy();
      // The asset query is still waiting out its retry delay.
      const assetsState = queryClient.getQueryState([
        "assembly-assets",
        ACCESSION,
      ]);
      expect(assetsState?.status).toBe("pending");
      expect(assetsState?.fetchFailureCount).toBe(1);
    } finally {
      await queryClient.cancelQueries();
      queryClient.clear();
    }
  });

  it("summarises a single default GenArk track", async () => {
    mockGet.mockReturnValue(respond({ accession: ACCESSION, producers: [] }));
    mockGenArkResponse(`
track ncbiGene
bigDataUrl bbi/${ACCESSION}_ASM985889v3.ncbiGene.bb
`);
    renderSection();
    expect(
      await screen.findByText(
        "1 UCSC GenArk track available (NCBI GenBank genes shown by default)."
      )
    ).toBeTruthy();
  });

  it("summarises GenArk tracks without a default gene track", async () => {
    mockGet.mockReturnValue(respond({ accession: ACCESSION, producers: [] }));
    mockGenArkResponse(`
track gc5Base
bigDataUrl bbi/${ACCESSION}_ASM985889v3.gc5Base.bw

track simpleRepeat
bigDataUrl bbi/${ACCESSION}_ASM985889v3.simpleRepeat.bb
`);
    renderSection();
    expect(
      await screen.findByText("2 UCSC GenArk tracks available.")
    ).toBeTruthy();
    fireEvent.click(
      screen.getByRole("button", { name: "Open genome browser" })
    );
    expect(await screen.findByTestId("jbrowse")).toBeTruthy();
    expect(mockViewerConfigs.at(-1)?.defaultTrackIds).toEqual([]);
  });

  it("falls back to published asset tracks when UCSC GenArk is unreachable", async () => {
    mockGet.mockReturnValue(respond(PUBLISHED));
    mockFetch.mockResolvedValue({
      ok: false,
      status: 503,
      text: () => Promise.resolve("Unavailable"),
    });
    const consoleWarn = jest
      .spyOn(console, "warn")
      .mockImplementation(() => undefined);
    try {
      renderSection();
      expect(await screen.findByTestId("jbrowse")).toBeTruthy();
      expect(mockViewerConfigs.at(-1)?.tracks.map((t) => t.trackId)).toEqual([
        `${BUNDLE_ID}-coverage`,
      ]);
      expect(mockViewerConfigs.at(-1)?.defaultTrackIds).toEqual([
        `${BUNDLE_ID}-coverage`,
      ]);
      expect(screen.getByText(GENARK_FAILED)).toBeTruthy();
      expect(consoleWarn).toHaveBeenCalledWith(
        `Couldn't load UCSC GenArk tracks for ${ACCESSION}`,
        expect.any(Error)
      );
    } finally {
      consoleWarn.mockRestore();
    }
  });

  it("says GenArk tracks couldn't be loaded when UCSC fails and nothing is published", async () => {
    mockGet.mockReturnValue(respond({ accession: ACCESSION, producers: [] }));
    mockFetch.mockResolvedValue({
      ok: false,
      status: 503,
      text: () => Promise.resolve("Unavailable"),
    });
    const consoleWarn = jest
      .spyOn(console, "warn")
      .mockImplementation(() => undefined);
    try {
      renderSection();
      expect(await screen.findByText(GENARK_FAILED)).toBeTruthy();
      expect(screen.getByText("Genome browser")).toBeTruthy();
      expect(screen.queryByTestId("jbrowse")).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Open genome browser" })
      ).toBeNull();
    } finally {
      consoleWarn.mockRestore();
    }
  });

  it("treats a trackDb.txt with no tracks as a GenArk failure", async () => {
    mockGet.mockReturnValue(respond({ accession: ACCESSION, producers: [] }));
    mockGenArkResponse("");
    const consoleWarn = jest
      .spyOn(console, "warn")
      .mockImplementation(() => undefined);
    try {
      renderSection();
      expect(await screen.findByText(GENARK_FAILED)).toBeTruthy();
    } finally {
      consoleWarn.mockRestore();
    }
  });

  it("does not show the GenArk failure before published assets settle", async () => {
    mockGet.mockReturnValue({ json: () => new Promise(() => undefined) });
    mockFetch.mockResolvedValue({
      ok: false,
      status: 503,
      text: () => Promise.resolve("Unavailable"),
    });
    const consoleWarn = jest
      .spyOn(console, "warn")
      .mockImplementation(() => undefined);
    try {
      const { container, queryClient } = renderSection();
      await waitFor(() =>
        expect(
          queryClient.getQueryState(["genark-tracks", ACCESSION])?.status
        ).toBe("error")
      );
      expect(container.innerHTML).toBe("");
    } finally {
      consoleWarn.mockRestore();
    }
  });

  it("renders nothing when nothing is published", async () => {
    mockGet.mockReturnValue(respond({ accession: ACCESSION, producers: [] }));
    const { container, queryClient } = renderSection();
    await waitFor(() => {
      expect(
        queryClient.getQueryState(["assembly-assets", ACCESSION])?.status
      ).toBe("success");
      expect(
        queryClient.getQueryState(["genark-tracks", ACCESSION])?.status
      ).toBe("success");
    });
    expect(container.innerHTML).toBe("");
  });

  it("renders nothing for an assembly with only comparisons", async () => {
    mockGet.mockReturnValue(respond(COMPARISON_ONLY));
    const { container, queryClient } = renderSection();
    await waitFor(() => {
      expect(
        queryClient.getQueryState(["assembly-assets", ACCESSION])?.status
      ).toBe("success");
      expect(
        queryClient.getQueryState(["genark-tracks", ACCESSION])?.status
      ).toBe("success");
    });
    expect(container.innerHTML).toBe("");
  });

  it("renders nothing, and logs, when the API can't be reached", async () => {
    const error = new TypeError("Failed to fetch");
    mockGet.mockReturnValue(respond(error));
    const consoleWarn = jest
      .spyOn(console, "warn")
      .mockImplementation(() => undefined);
    try {
      const { container, queryClient } = renderSection();
      await waitFor(() => {
        expect(consoleWarn).toHaveBeenCalledWith(
          `Couldn't load published assets for ${ACCESSION}`,
          error
        );
        expect(
          queryClient.getQueryState(["genark-tracks", ACCESSION])?.status
        ).toBe("success");
      });
      expect(container.innerHTML).toBe("");
    } finally {
      consoleWarn.mockRestore();
    }
  });
});
