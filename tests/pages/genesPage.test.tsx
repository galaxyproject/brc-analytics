import Page from "@brc/pages/data/genes/index";
import { LABEL } from "@brc/views/GenesView/components/GeneSearchLimit/constants";
import { setConfig } from "@databiosphere/findable-ui/lib/config/config";
import { ThemeProvider as EmotionThemeProvider } from "@emotion/react";
import { createTheme, ThemeProvider } from "@mui/material";
import { FEATURE_FLAGS } from "@repo/shared/config/featureFlags";
import { GENE_SEARCH_LIMIT_RANK } from "@repo/shared/services/genes/constants";
import {
  type GeneCoverage,
  type GeneSearchLimit,
} from "@repo/shared/services/genes/types";
import { fireEvent, render, screen } from "@testing-library/react";
// jest-dom matchers aren't registered globally in this repo's jest config.
import "@testing-library/jest-dom";

// The router the page reads ?q= from and pushes searches to.
const mockPush = jest.fn();
let mockQuery: Record<string, string> = {};
jest.mock("next/router", () => ({
  useRouter: (): unknown => ({
    basePath: "",
    isReady: true,
    pathname: "/data/genes",
    push: mockPush,
    query: mockQuery,
  }),
}));

// The search the page asks for; it is never answered, so the page shows its
// starter genes.
const mockUseGeneSearch = jest.fn();
jest.mock("@repo/shared/hooks/useGeneSearch", () => ({
  useGeneSearch: (q: string, limit: GeneSearchLimit | null): unknown => {
    mockUseGeneSearch(q, limit);
    return { status: "idle" };
  },
}));

// The gene data's coverage, which the limit box offers.
const COVERAGE: GeneCoverage = {
  assemblyCount: 3,
  geneCount: 16353,
  genera: [
    { assemblyCount: 2, geneCount: 12449, name: "Plasmodium", speciesCount: 2 },
  ],
  genusCount: 2,
  snapshot: { buildId: "test", update: null },
  species: [
    {
      assemblyCount: 1,
      geneCount: 6838,
      genus: "Plasmodium",
      name: "Plasmodium vivax",
    },
  ],
  speciesCount: 3,
};
jest.mock("@repo/shared/hooks/useGeneCoverage", () => ({
  useGeneCoverage: (): unknown => COVERAGE,
}));

// The starter genes' BioNym summaries aren't asked for here.
jest.mock("@repo/shared/hooks/useGeneBionym", () => ({
  useGeneBionym: (): unknown => null,
}));

// jsdom has no ResizeObserver; the limit's filter tag observes its label's
// width with one.
beforeAll(() => {
  global.ResizeObserver ??= class {
    disconnect(): void {}
    observe(): void {}
    unobserve(): void {}
  };
});

const theme = createTheme();

/**
 * Render the genes page at a URL with the given query.
 * @param query - The URL's query parameters.
 */
function renderPage(query: Record<string, string> = {}): void {
  mockQuery = query;
  render(
    <ThemeProvider theme={theme}>
      <EmotionThemeProvider theme={theme}>
        <Page />
      </EmotionThemeProvider>
    </ThemeProvider>
  );
}

/**
 * Type into the search box and submit it.
 * @param text - What to type.
 */
function submit(text: string): void {
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: text } });
  fireEvent.submit(screen.getByRole("search"));
}

/**
 * The URL the page last pushed.
 * @returns Its query.
 */
function pushedQuery(): unknown {
  return mockPush.mock.lastCall?.[0].query;
}

beforeEach(() => {
  setConfig({ supportUrl: "https://forms.example/request" } as never);
  window.localStorage.clear();
  window.localStorage.setItem(FEATURE_FLAGS.DEMO, "true");
  mockPush.mockReset();
  mockUseGeneSearch.mockReset();
});

describe("Genes page", () => {
  it("searches for ?q=, trimmed", () => {
    renderPage({ q: " ama " });
    expect(mockUseGeneSearch).toHaveBeenLastCalledWith("ama", null);
    expect(screen.getByRole("searchbox")).toHaveValue("ama");
  });

  it("makes no search without ?q=", () => {
    renderPage();
    expect(mockUseGeneSearch).toHaveBeenLastCalledWith("", null);
  });

  it("pushes a new search as ?q=, so it is a history entry", () => {
    renderPage({ q: "ama" });
    submit("apical memb");
    expect(mockPush).toHaveBeenCalledWith(
      { pathname: "/data/genes", query: { q: "apical memb" } },
      undefined,
      { shallow: true }
    );
  });

  it("pushes an emptied search without ?q=", () => {
    renderPage({ q: "ama" });
    submit("   ");
    expect(mockPush).toHaveBeenCalledWith(
      { pathname: "/data/genes", query: {} },
      undefined,
      { shallow: true }
    );
  });

  it.each<[Record<string, string>, GeneSearchLimit]>([
    [
      { genus: "Plasmodium", q: "ama" },
      { name: "Plasmodium", rank: GENE_SEARCH_LIMIT_RANK.GENUS },
    ],
    [
      { q: "ama", species: "Plasmodium vivax" },
      { name: "Plasmodium vivax", rank: GENE_SEARCH_LIMIT_RANK.SPECIES },
    ],
  ])("limits the search to the URL's genus or species (%p)", (query, limit) => {
    renderPage(query);
    expect(mockUseGeneSearch).toHaveBeenLastCalledWith("ama", limit);
  });

  it("pushes a chosen genus beside the search", () => {
    renderPage({ q: "ama" });
    const box = screen.getByRole("combobox", { name: LABEL });
    box.focus();
    fireEvent.change(box, { target: { value: "plas" } });
    fireEvent.click(
      screen.getByRole("option", {
        name: /2 species · 2 assemblies · 12,449 genes/,
      })
    );
    expect(pushedQuery()).toEqual({ genus: "Plasmodium", q: "ama" });
  });

  it("keeps the limit when a new search is pushed", () => {
    renderPage({ genus: "Plasmodium", q: "ama" });
    submit("kinase");
    expect(pushedQuery()).toEqual({ genus: "Plasmodium", q: "kinase" });
  });

  it("pushes the search without its limit when the tag is removed", () => {
    renderPage({ genus: "Plasmodium", q: "ama" });
    fireEvent.click(
      screen.getByRole("button", { name: "Remove filter: Genus: Plasmodium" })
    );
    expect(pushedQuery()).toEqual({ q: "ama" });
  });

  it("is a 404 when the demo flag is unset", () => {
    window.localStorage.clear();
    renderPage();
    expect(screen.getByText("404")).toBeInTheDocument();
  });
});
