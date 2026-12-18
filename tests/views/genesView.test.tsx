import {
  BETA_NOTICE,
  REQUEST_LABEL,
} from "@brc/views/GenesView/components/GeneDataSummary/constants";
import {
  BIONYM_INTRO,
  BIONYM_LABEL,
} from "@brc/views/GenesView/components/StarterGenes/constants";
import { STARTER_GENES } from "@brc/views/GenesView/constants";
import { GenesView } from "@brc/views/GenesView/genesView";
import { describeMatch } from "@brc/views/GenesView/utils";
import { setConfig } from "@databiosphere/findable-ui/lib/config/config";
import { ThemeProvider as EmotionThemeProvider } from "@emotion/react";
import { createTheme, ThemeProvider } from "@mui/material";
import { type GeneSearchState } from "@repo/shared/hooks/useGeneSearch";
import { GENE_SEARCH_LIMIT_RANK } from "@repo/shared/services/genes/constants";
import {
  type BionymClaims,
  type GeneCoverage,
  type GeneSearchLimit,
  type GeneSearchResult,
} from "@repo/shared/services/genes/types";
import { fireEvent, render, screen, within } from "@testing-library/react";
// jest-dom matchers aren't registered globally in this repo's jest config.
import "@testing-library/jest-dom";
import { type JSX } from "react";

// BioNym's summaries of the starter genes with a graph: the statements are
// numbered so a test can tell which one is shown.
const mockUseGeneBionym = jest.fn();
jest.mock("@repo/shared/hooks/useGeneBionym", () => ({
  useGeneBionym: (geneUid: string | undefined): unknown =>
    mockUseGeneBionym(geneUid),
}));

/**
 * BioNym's claims for a gene, with a two-statement summary.
 * @param geneUid - The gene's UID.
 * @returns The claims.
 */
function bionymOf(geneUid: string): BionymClaims {
  return {
    geneUid,
    input: "",
    runDate: "2026-11-02",
    sources: [],
    summary: [
      { confidence: 0.86, text: `First statement of ${geneUid}.` },
      { confidence: 0.871, text: `Second statement of ${geneUid}.` },
    ],
  };
}

const SUPPORT_URL = "https://forms.example/request";

const theme = createTheme();

const COVERAGE: GeneCoverage = {
  assemblyCount: 4,
  geneCount: 16364,
  genera: [],
  genusCount: 2,
  snapshot: { buildId: "test", update: null },
  species: [],
  speciesCount: 3,
};

const PLASMODIUM: GeneSearchLimit = {
  name: "Plasmodium",
  rank: GENE_SEARCH_LIMIT_RANK.GENUS,
};

const ORGANISM = {
  name: "Plasmodium falciparum 3D7",
  speciesTaxonomyId: "5833",
  taxonomyId: "36329",
};

// Two results as the gene API returns them for "XP_001348015" and a word of
// a product.
const AMA1: GeneSearchResult = {
  assemblyAccession: "GCF_000002765.6",
  geneUid: "d9049485-ed74-5455-98c2-5dc13eef544a",
  locusTag: "PF3D7_1133400",
  matchedOn: { type: "protein_accession", value: "XP_001348015.1" },
  name: "AMA1",
  organism: ORGANISM,
  pageUrl: "",
  symbol: "AMA1",
};

const TRAMP: GeneSearchResult = {
  ...AMA1,
  geneUid: "b26f0626-b67d-5782-98be-68fc176971da",
  locusTag: "PF3D7_1218000",
  matchedOn: {
    type: "protein_product",
    value: "thrombospondin-related apical membrane protein",
  },
  name: "TRAMP",
  symbol: null,
};

/**
 * Render the genes page's view.
 * @param search - The search's state.
 * @param query - The search shown.
 * @param limit - The genus or species the search is limited to.
 * @returns The onSearch and onLimit mocks.
 */
function renderView(
  search: GeneSearchState,
  query = "",
  limit: GeneSearchLimit | null = null
): {
  onLimit: jest.Mock;
  onSearch: jest.Mock;
  rerender: (query: string) => void;
} {
  const onLimit = jest.fn();
  const onSearch = jest.fn();
  const view = (shown: string): JSX.Element => (
    <ThemeProvider theme={theme}>
      <EmotionThemeProvider theme={theme}>
        <GenesView
          coverage={COVERAGE}
          limit={limit}
          onLimit={onLimit}
          onSearch={onSearch}
          query={shown}
          search={search}
        />
      </EmotionThemeProvider>
    </ThemeProvider>
  );
  const { rerender } = render(view(query));
  return { onLimit, onSearch, rerender: (shown) => rerender(view(shown)) };
}

/**
 * A found search's state.
 * @param results - The genes found.
 * @param truncated - Whether more genes matched.
 * @param total - Every gene matched.
 * @param assemblyCount - The assemblies they are in.
 * @returns The state.
 */
function found(
  results: GeneSearchResult[],
  truncated = false,
  total = results.length,
  assemblyCount = 1
): GeneSearchState {
  return { assemblyCount, results, status: "found", total, truncated };
}

// jsdom has no ResizeObserver; the limit's filter tag observes its label's
// width with one, to show a tooltip when it is cut off.
beforeAll(() => {
  global.ResizeObserver ??= class {
    disconnect(): void {}
    observe(): void {}
    unobserve(): void {}
  };
});

beforeEach(() => {
  setConfig({ supportUrl: SUPPORT_URL } as never);
  mockUseGeneBionym.mockReset();
  mockUseGeneBionym.mockImplementation((geneUid?: string) =>
    geneUid ? bionymOf(geneUid) : null
  );
});

describe("GenesView", () => {
  it("is labelled a beta, and says what the gene data covers", () => {
    renderView({ status: "idle" });
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      "Genes"
    );
    expect(screen.getByText("Beta")).toBeVisible();
    expect(
      screen.getByText(
        "Gene pages for 4 assemblies of 3 species in 2 genera, 16,364 genes in all, read from NCBI's annotations and checked against NCBI's own GTF files."
      )
    ).toBeVisible();
    expect(screen.getByText(BETA_NOTICE, { exact: false })).toBeVisible();
    expect(screen.getByRole("link", { name: REQUEST_LABEL })).toHaveAttribute(
      "href",
      SUPPORT_URL
    );
  });

  it("lists the starter genes until a search is made", () => {
    renderView({ status: "idle" });
    expect(screen.getByText(BIONYM_INTRO)).toBeVisible();
    const rows = screen.getAllByRole("row").slice(1);
    expect(
      rows.map((row) => within(row).getAllByRole("link")[0].textContent)
    ).toEqual(STARTER_GENES.map(({ locusTag }) => locusTag));
    expect(
      within(rows[0]).getByRole("link", { name: "PF3D7_1133400" })
    ).toHaveAttribute(
      "href",
      "/data/genes/detail?uid=d9049485-ed74-5455-98c2-5dc13eef544a"
    );
    // None of the old examples of how NCBI writes genes, such as a tRNA.
    expect(
      screen.queryByRole("link", { name: "PF3D7_0203500" })
    ).not.toBeInTheDocument();
  });

  it("shows the chosen BioNym statement and its confidence", () => {
    renderView({ status: "idle" });
    const [ama1, kelch13, , hrp2] = screen.getAllByRole("row").slice(1);
    expect(ama1).toHaveTextContent(
      `${BIONYM_LABEL} First statement of ${STARTER_GENES[0].geneUid}. (confidence 0.86)`
    );
    expect(kelch13).toHaveTextContent(
      `${BIONYM_LABEL} Second statement of ${STARTER_GENES[1].geneUid}. (confidence 0.87)`
    );
    expect(hrp2).not.toHaveTextContent(BIONYM_LABEL);
    // A gene with no graph doesn't ask for one.
    expect(mockUseGeneBionym).not.toHaveBeenCalledWith(
      STARTER_GENES[3].geneUid
    );
  });

  it("shows the search's limit as a tag that removes it", () => {
    const { onLimit } = renderView(found([AMA1]), "ama", PLASMODIUM);
    fireEvent.click(
      screen.getByRole("button", { name: "Remove filter: Genus: Plasmodium" })
    );
    expect(onLimit).toHaveBeenCalledWith(null);
  });

  it("says how many genes matched, in how many assemblies of the limit", () => {
    renderView(found([AMA1], false, 264, 2), "ama", PLASMODIUM);
    expect(screen.getByRole("status")).toHaveTextContent(
      "264 genes in 2 assemblies of Plasmodium."
    );
  });

  it("searches for the box's text, trimmed, when submitted", () => {
    const { onSearch } = renderView({ status: "idle" });
    const box = screen.getByRole("searchbox", { name: "Search genes" });
    fireEvent.change(box, { target: { value: "  apical memb " } });
    fireEvent.submit(screen.getByRole("search"));
    expect(onSearch).toHaveBeenCalledWith("apical memb");
  });

  it("doesn't search again for the search already shown", () => {
    const { onSearch } = renderView(found([AMA1]), "ama");
    fireEvent.submit(screen.getByRole("search"));
    expect(onSearch).not.toHaveBeenCalled();
  });

  it("retries the search already shown if it failed", () => {
    const retry = jest.fn();
    const { onSearch } = renderView({ retry, status: "unavailable" }, "ama");
    fireEvent.submit(screen.getByRole("search"));
    expect(retry).toHaveBeenCalledTimes(1);
    expect(onSearch).not.toHaveBeenCalled();
  });

  it("searches when the box's text differs from the search shown", () => {
    const { onSearch } = renderView(found([AMA1]), "ama");
    fireEvent.change(screen.getByRole("searchbox"), {
      target: { value: "ama1" },
    });
    fireEvent.submit(screen.getByRole("search"));
    expect(onSearch).toHaveBeenCalledWith("ama1");
  });

  it("shows a new search in the box, as on going Back", () => {
    const { rerender } = renderView(found([AMA1]), "ama1");
    fireEvent.change(screen.getByRole("searchbox"), {
      target: { value: "typed but not searched" },
    });
    rerender("ama");
    expect(screen.getByRole("searchbox")).toHaveValue("ama");
  });

  it("keeps the box focused when a search is made", () => {
    const { rerender } = renderView(found([AMA1]), "ama");
    const box = screen.getByRole("searchbox");
    box.focus();
    rerender("ama1");
    expect(screen.getByRole("searchbox")).toBe(box);
    expect(box).toHaveFocus();
  });

  it("shows the search in the box", () => {
    renderView(found([AMA1]), "ama");
    expect(screen.getByRole("searchbox")).toHaveValue("ama");
  });

  it("lists each result with what it matched on", () => {
    renderView(found([AMA1, TRAMP]));
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows.map((row) => row.textContent)).toEqual([
      "PF3D7_1133400AMA1Plasmodium falciparum 3D7Matched protein accession XP_001348015.1",
      'PF3D7_1218000—Plasmodium falciparum 3D7Matched protein product "thrombospondin-related apical membrane protein"',
    ]);
    expect(
      within(rows[1]).getByRole("link", { name: "PF3D7_1218000" })
    ).toHaveAttribute("href", `/data/genes/detail?uid=${TRAMP.geneUid}`);
    expect(screen.queryByText(/refine your search/)).not.toBeInTheDocument();
    expect(screen.queryByText(BIONYM_INTRO)).not.toBeInTheDocument();
  });

  it("doesn't suggest a limit when the search already has one", () => {
    renderView(found([AMA1], true, 272, 2), "kinase", PLASMODIUM);
    expect(screen.getByRole("status")).toHaveTextContent(
      "272 genes in 2 assemblies of Plasmodium. Showing the first 50; refine your search."
    );
  });

  it("says when the results are only the first 50", () => {
    renderView(found([AMA1], true, 361, 3));
    expect(screen.getByRole("status")).toHaveTextContent(
      "361 genes in 3 assemblies. Showing the first 50; refine your search, or limit it to a genus or species."
    );
  });

  it.each<[GeneSearchState, string]>([
    [found([]), "No genes match “ama”."],
    [{ status: "loading" }, "Searching…"],
    [
      { retry: jest.fn(), status: "unavailable" },
      "Gene search is unavailable right now. Please try again later.",
    ],
    [{ status: "invalid" }, "Search for at most 10 words and 200 characters."],
  ])("says why there are no results (%p)", (search, message) => {
    renderView(search, "ama");
    expect(screen.getByRole("status")).toHaveTextContent(message);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});

describe("describeMatch", () => {
  it.each([
    ["locus_tag", "PF3D7_1133400", "Matched locus tag PF3D7_1133400"],
    ["ncbi_gene_id", "810891", "Matched NCBI Gene ID 810891"],
    [
      "old_locus_tag",
      "PF3D7_0105400.1",
      "Matched old locus tag PF3D7_0105400.1",
    ],
    ["transcript_id", "XM_001347979.2", "Matched transcript ID XM_001347979.2"],
    [
      "transcript_product",
      "apical membrane antigen 1",
      'Matched transcript product "apical membrane antigen 1"',
    ],
    ["symbol", "AMA1", "Matched symbol AMA1"],
    [
      "protein_product",
      "apical membrane antigen 1",
      'Matched protein product "apical membrane antigen 1"',
    ],
  ])("describes a %s match", (type, value, text) => {
    expect(describeMatch({ type, value })).toBe(text);
  });
});
