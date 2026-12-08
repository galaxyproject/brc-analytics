import { createBrcTheme } from "@brc/theme/theme";
import { GenomeBrowser } from "@brc/views/EntityView/assembly/components/GenomeBrowser/genomeBrowser";
import { ThemeProvider } from "@mui/material";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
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

// JBrowse ships as ESM, which Jest won't load; the section's own logic is
// what's under test, so the lazily loaded viewer is a stub.
jest.mock("next/dynamic", () => ({
  __esModule: true,
  default: (): (() => JSX.Element) =>
    function StubViewer(): JSX.Element {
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

/**
 * Render the section under the site theme, with a query client that
 * doesn't retry.
 * @returns The render result's container and the query client.
 */
function renderSection(): { container: HTMLElement; queryClient: QueryClient } {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const { container } = render(
    <ThemeProvider theme={createBrcTheme()}>
      <QueryClientProvider client={queryClient}>
        <GenomeBrowser accession={ACCESSION} />
      </QueryClientProvider>
    </ThemeProvider>
  );
  return { container, queryClient };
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

beforeEach(() => {
  mockGet.mockReset();
  mockUseFeatureFlag.mockReturnValue(true);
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
  });

  it("renders nothing when nothing is published", async () => {
    mockGet.mockReturnValue(respond({ accession: ACCESSION, producers: [] }));
    const { container, queryClient } = renderSection();
    await waitFor(() =>
      expect(
        queryClient.getQueryState(["assembly-assets", ACCESSION])?.status
      ).toBe("success")
    );
    expect(container.innerHTML).toBe("");
  });

  it("renders nothing for an assembly with only comparisons", async () => {
    mockGet.mockReturnValue(respond(COMPARISON_ONLY));
    const { container, queryClient } = renderSection();
    await waitFor(() =>
      expect(
        queryClient.getQueryState(["assembly-assets", ACCESSION])?.status
      ).toBe("success")
    );
    expect(container.innerHTML).toBe("");
  });

  it("renders nothing, and logs, when the API can't be reached", async () => {
    const error = new TypeError("Failed to fetch");
    mockGet.mockReturnValue(respond(error));
    const consoleWarn = jest
      .spyOn(console, "warn")
      .mockImplementation(() => undefined);
    try {
      const { container } = renderSection();
      await waitFor(() =>
        expect(consoleWarn).toHaveBeenCalledWith(
          `Couldn't load published assets for ${ACCESSION}`,
          error
        )
      );
      expect(container.innerHTML).toBe("");
    } finally {
      consoleWarn.mockRestore();
    }
  });
});
