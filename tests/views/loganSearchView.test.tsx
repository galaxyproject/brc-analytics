import { LoganSearchView } from "@brc/views/LoganSearchView/loganSearchView";
import { ThemeProvider as EmotionThemeProvider } from "@emotion/react";
import { createTheme, ThemeProvider } from "@mui/material";
import { LOGAN_EXAMPLES } from "@repo/shared/components/LoganSearch/LoganSearchForm/examples";
import { readRecentSearches } from "@repo/shared/components/LoganSearch/LoganSearchHistory/recentSearches";
import { type GeneState } from "@repo/shared/hooks/useGene";
import { type Gene } from "@repo/shared/services/genes/types";
import { act, fireEvent, render, screen } from "@testing-library/react";
import ky from "ky";
import { type ParsedUrlQuery } from "querystring";
import { type JSX } from "react";
// jest-dom matchers aren't registered globally in this repo's jest config.
import "@testing-library/jest-dom";

jest.mock("ky", () => {
  class StubHTTPError extends Error {}
  class StubTimeoutError extends Error {}
  return {
    HTTPError: StubHTTPError,
    TimeoutError: StubTimeoutError,
    __esModule: true,
    default: {
      create: (): unknown => ({}),
      get: jest.fn(),
      post: jest.fn(),
    },
  };
});

jest.mock("vega-embed", () => ({ __esModule: true, default: jest.fn() }));

// The page's URL parameters, as Next's router has them.
let mockQuery: ParsedUrlQuery = {};
jest.mock("next/router", () => ({
  useRouter: (): unknown => ({ query: mockQuery }),
}));

// The gene the page asks for, and the answer.
const mockUseGene = jest.fn();
jest.mock("@repo/shared/hooks/useGene", () => ({
  useGene: (uid: string): unknown => mockUseGene(uid),
}));

jest.mock("@repo/shared/components/layout/SectionHero/sectionHero", () => ({
  SectionHero: (): JSX.Element => <h1>Logan Search</h1>,
}));

const theme = createTheme();

const mockKy = ky as unknown as { get: jest.Mock; post: jest.Mock };

const UID = "aa81e668-721e-5480-89ab-ee319c445b75";
const GENE = {
  codingDnaBases: 8178,
  geneUid: UID,
  locusTag: "PVP01_0415800",
  name: "PVP01_0415800",
  organism: { name: "Plasmodium vivax" },
  symbol: null,
} as Gene;
const FOUND: GeneState = { gene: GENE, status: "found" };
const SAMPLE = LOGAN_EXAMPLES[0].sequence;

/**
 * The page, in the site's theme providers.
 * @returns The page.
 */
const Page = (): JSX.Element => (
  <ThemeProvider theme={theme}>
    <EmotionThemeProvider theme={theme}>
      <LoganSearchView />
    </EmotionThemeProvider>
  </ThemeProvider>
);

/**
 * Render the page at the given URL parameters, and let the index list land.
 * @param query - The URL parameters.
 * @returns Renders it again at other parameters.
 */
async function renderPage(
  query: ParsedUrlQuery
): Promise<(query: ParsedUrlQuery) => Promise<void>> {
  mockQuery = query;
  const { rerender } = render(<Page />);
  await act(async () => undefined);
  return async (next) => {
    mockQuery = next;
    rerender(<Page />);
    await act(async () => undefined);
  };
}

/**
 * What is in the search form's box for a sequence.
 * @returns The sequence, or undefined when there is no box.
 */
function getPastedSequence(): string | undefined {
  return screen
    .queryAllByRole<HTMLTextAreaElement>("textbox")
    .find(({ value }) => value.startsWith(">"))?.value;
}

/**
 * Send the search.
 */
async function clickSearch(): Promise<void> {
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Search Logan" }));
  });
}

beforeEach(() => {
  window.localStorage.clear();
  // A search that was sent leaves its job in the address.
  window.history.replaceState(null, "", "/logan-search");
  mockUseGene.mockReset().mockReturnValue(FOUND);
  mockKy.post.mockReset().mockReturnValue({
    json: () => Promise.resolve({ job_id: "1", status: "submitted" }),
  });
  mockKy.get.mockReset().mockReturnValue({
    json: () =>
      Promise.resolve({
        count: 4,
        indexes: [
          "GENOMIC_BCT",
          "GENOMIC_INV",
          "GENOMIC_PLN",
          "TRANSCRIPTOMIC_INV",
        ],
      }),
  });
});

describe("LoganSearchView", () => {
  it("starts with the sample query, and asks for no gene, without ?gene=", async () => {
    await renderPage({});
    expect(getPastedSequence()).toBe(SAMPLE);
    expect(mockUseGene).not.toHaveBeenCalled();
  });

  it("names the gene and the length of its sequence, with no box to paste in", async () => {
    await renderPage({ gene: UID });
    expect(mockUseGene).toHaveBeenCalledWith(UID);
    const link = screen.getByRole("link", { name: "PVP01_0415800" });
    expect(link).toHaveAttribute("href", `/data/genes/detail?uid=${UID}`);
    expect(link.parentElement).toHaveTextContent(
      /^PVP01_0415800, Plasmodium vivax$/
    );
    expect(
      screen.getByText(/longest coding sequence, 8,178 bases\./)
    ).toBeInTheDocument();
    expect(getPastedSequence()).toBeUndefined();
    expect(screen.queryByText("Examples")).not.toBeInTheDocument();
    expect(screen.queryByText(/Load FASTA/)).not.toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Paste your own sequence instead" })
    ).toHaveAttribute("href", "/logan-search");
  });

  it("shows the gene when the router's query comes after the first render", async () => {
    const navigate = await renderPage({});
    expect(getPastedSequence()).toBe(SAMPLE);
    await navigate({ gene: UID });
    expect(getPastedSequence()).toBeUndefined();
    await navigate({});
    expect(getPastedSequence()).toBe(SAMPLE);
  });

  it("sends nothing until asked, then the gene's ID and the two indexes", async () => {
    await renderPage({ gene: UID });
    expect(mockKy.post).not.toHaveBeenCalled();
    await clickSearch();
    expect(mockKy.post).toHaveBeenCalledTimes(1);
    const [url, { json }] = mockKy.post.mock.calls[0];
    expect(url).toMatch(/\/galaxy\/kmindex\/submit-gene$/);
    expect(json).toEqual({
      gene_uid: UID,
      indexes: ["GENOMIC_INV", "TRANSCRIPTOMIC_INV"],
      threshold: 0.5,
      zvalue: 6,
    });
  });

  it("lists a gene's search by the gene's name", async () => {
    await renderPage({ gene: UID });
    await clickSearch();
    expect(readRecentSearches()).toEqual({
      searches: [
        {
          indexes: ["GENOMIC_INV", "TRANSCRIPTOMIC_INV"],
          jobId: "1",
          queryName: "PVP01_0415800",
          submittedAt: expect.any(String),
          threshold: 0.5,
        },
      ],
      status: "ok",
    });
  });

  it("starts again for another gene", async () => {
    const other = "03d42699-47fc-5cfb-b7ac-985e170b5e9e";
    const navigate = await renderPage({ gene: UID });
    await clickSearch();
    expect(
      screen.queryByRole("button", { name: "Search Logan" })
    ).not.toBeInTheDocument();
    window.history.replaceState(null, "", `/logan-search?gene=${other}`);
    await navigate({ gene: other });
    await clickSearch();
    expect(mockKy.post.mock.calls.map(([, { json }]) => json.gene_uid)).toEqual(
      [UID, other]
    );
  });

  it("sends a pasted sequence as it is, without a gene", async () => {
    await renderPage({});
    await clickSearch();
    const [url, { json }] = mockKy.post.mock.calls[0];
    expect(url).toMatch(/\/galaxy\/kmindex\/submit$/);
    expect(json).toEqual({
      indexes: ["GENOMIC_INV"],
      sequence: SAMPLE,
      threshold: 0.5,
      zvalue: 6,
    });
  });

  it.each([
    [
      "the gene's two indexes",
      { gene: UID },
      /: GENOMIC_INV, TRANSCRIPTOMIC_INV\./,
    ],
    ["the usual index without a gene", {}, /invertebrate genomic/],
  ])("goes back to %s on Reset", async (_, query, indexes) => {
    await renderPage(query);
    expect(screen.getByText(/^Searching \d/)).toHaveTextContent(indexes);
    fireEvent.click(screen.getByRole("button", { name: /^Bacteria/ }));
    expect(screen.getByText(/^Searching \d/)).not.toHaveTextContent(indexes);
    fireEvent.click(screen.getByRole("button", { name: "Reset" }));
    expect(screen.getByText(/^Searching \d/)).toHaveTextContent(indexes);
  });

  it.each<[string, GeneState, string]>([
    ["is loading", { status: "loading" }, "Loading the gene…"],
    [
      "can't be loaded",
      { status: "unavailable" },
      "The gene couldn't be loaded. Paste your own sequence instead.",
    ],
    [
      "doesn't exist",
      { status: "not_found" },
      "The gene couldn't be loaded. Paste your own sequence instead.",
    ],
    [
      "has no coding sequence",
      { gene: { ...GENE, codingDnaBases: null }, status: "found" },
      "PVP01_0415800 has no coding sequence to search for. Paste your own sequence instead.",
    ],
  ])("says so, with no form, when the gene %s", async (_, state, text) => {
    mockUseGene.mockReturnValue(state);
    await renderPage({ gene: UID });
    expect(document.body).toHaveTextContent(text);
    expect(
      screen.queryByRole("button", { name: "Search Logan" })
    ).not.toBeInTheDocument();
  });

  it.each(["job", "request", "hold"])(
    "ignores the gene on a link that has ?%s= too",
    async (param) => {
      await renderPage({ gene: UID, [param]: "1" });
      expect(mockUseGene).not.toHaveBeenCalled();
      expect(getPastedSequence()).toBe(SAMPLE);
    }
  );
});
