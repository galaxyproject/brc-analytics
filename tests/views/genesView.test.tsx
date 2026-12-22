import {
  BETA_NOTICE,
  REQUEST_LABEL,
} from "@brc/views/GenesView/components/GeneBetaNotice/constants";
import { getOtherMatch } from "@brc/views/GenesView/components/GeneSearchResults/utils";
import {
  BIONYM_INTRO,
  BIONYM_TAG,
} from "@brc/views/GenesView/components/StarterGenes/constants";
import { STARTER_GENES } from "@brc/views/GenesView/constants";
import { GenesView } from "@brc/views/GenesView/genesView";
import { LOADING_CLASS_NAME } from "@databiosphere/findable-ui/lib/components/Loading/constants";
import { setConfig } from "@databiosphere/findable-ui/lib/config/config";
import { ThemeProvider as EmotionThemeProvider } from "@emotion/react";
import { createTheme, ThemeProvider } from "@mui/material";
import { type GeneSearchState } from "@repo/shared/hooks/useGeneSearch";
import {
  EMPTY_VALUE,
  GENE_SEARCH_LIMIT_RANK,
} from "@repo/shared/services/genes/constants";
import {
  type GeneCoverage,
  type GeneSearchLimit,
  type GeneSearchResult,
} from "@repo/shared/services/genes/types";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
// jest-dom matchers aren't registered globally in this repo's jest config.
import "@testing-library/jest-dom";
import { type JSX } from "react";

const SUPPORT_URL = "https://forms.example/request";

const theme = createTheme();

const COVERAGE: GeneCoverage = {
  assemblyCount: 4,
  geneCount: 16364,
  genera: [
    { assemblyCount: 2, geneCount: 12449, name: "Plasmodium", speciesCount: 2 },
  ],
  genusCount: 2,
  snapshot: { buildId: "test", update: null },
  species: [
    {
      assemblyCount: 1,
      geneCount: 5611,
      genus: "Plasmodium",
      name: "Plasmodium falciparum",
    },
  ],
  speciesCount: 3,
};

const PLASMODIUM: GeneSearchLimit = {
  name: "Plasmodium",
  rank: GENE_SEARCH_LIMIT_RANK.GENUS,
};

const FALCIPARUM: GeneSearchLimit = {
  name: "Plasmodium falciparum",
  rank: GENE_SEARCH_LIMIT_RANK.SPECIES,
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
  proteinNames: ["apical membrane antigen 1"],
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
  proteinNames: ["thrombospondin-related apical membrane protein"],
  symbol: null,
};

/**
 * The findable-ui spinner shown over the search card, if any.
 * @returns The spinner's overlay, or null.
 */
function spinner(): Element | null {
  return document.querySelector(`.${LOADING_CLASS_NAME}`);
}

/**
 * Render the genes page's view.
 * @param search - The search's state.
 * @param query - The search shown.
 * @param limit - The genus or species the search is limited to.
 * @param coverage - The gene data's coverage; null while it loads.
 * @returns The onSearch and onLimit mocks.
 */
function renderView(
  search: GeneSearchState,
  query = "",
  limit: GeneSearchLimit | null = null,
  coverage: GeneCoverage | null = COVERAGE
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
          coverage={coverage}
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
 * @returns The state, for "ama".
 */
function found(
  results: GeneSearchResult[],
  truncated = false,
  total = results.length,
  assemblyCount = 1
): Extract<GeneSearchState, { status: "found" }> {
  return {
    assemblyCount,
    results,
    searched: "ama",
    status: "found",
    total,
    truncated,
  };
}

/**
 * The text each cell of a results row marks.
 * @param row - The row.
 * @returns Each cell's marked text, in column order.
 */
function marks(row: HTMLElement): string[][] {
  return within(row)
    .getAllByRole("cell")
    .map((cell) =>
      Array.from(cell.querySelectorAll("mark"), (mark) => mark.textContent)
    );
}

// jsdom has no ResizeObserver; the limit's filter tag observes its label's
// width with one, to show a tooltip when it is cut off. Nor CSS.supports, which
// findable-ui's table calls to choose how its rows scroll; and its elements
// have no size, so the table, which draws only the rows that fit, draws none.
beforeAll(() => {
  jest
    .spyOn(HTMLElement.prototype, "offsetHeight", "get")
    .mockReturnValue(1000);
  jest.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(1000);
  global.ResizeObserver ??= class {
    disconnect(): void {}
    observe(): void {}
    unobserve(): void {}
  };
  Object.assign(CSS, { supports: (): boolean => false });
});

beforeEach(() => {
  setConfig({ supportUrl: SUPPORT_URL } as never);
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

  it("tags the genes BioNym has summarized", () => {
    renderView({ status: "idle" });
    const rows = screen.getAllByRole("row").slice(1);
    expect(
      rows
        .filter((row) => within(row).queryByText(BIONYM_TAG))
        .map((row) => within(row).getAllByRole("link")[0].textContent)
    ).toEqual(["PF3D7_1133400", "PF3D7_1343700", "PF3D7_0709000"]);
  });

  it.each<[GeneSearchLimit, string]>([
    [PLASMODIUM, "2 species · 2 assemblies · 12,449 genes in Plasmodium."],
    [FALCIPARUM, "1 assembly · 5,611 genes in Plasmodium falciparum."],
    [
      { name: "Aspergillus", rank: GENE_SEARCH_LIMIT_RANK.GENUS },
      "The gene data has no genes in Aspergillus.",
    ],
    // A genus's name picked as a species matches nothing.
    [
      { name: "Plasmodium", rank: GENE_SEARCH_LIMIT_RANK.SPECIES },
      "The gene data has no genes in Plasmodium.",
    ],
  ])(
    "says what the gene data has in a genus or species picked with nothing typed, without the starter genes (%p)",
    (limit, line) => {
      renderView({ status: "idle" }, "", limit);
      expect(screen.getByRole("status").textContent).toBe(line);
      expect(screen.queryByText(BIONYM_INTRO)).not.toBeInTheDocument();
    }
  );

  it("shows a spinner, and no starter genes, for a pick until the coverage loads", () => {
    renderView({ status: "idle" }, "", PLASMODIUM, null);
    expect(spinner()).toBeInTheDocument();
    expect(screen.queryByText(BIONYM_INTRO)).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it.each<
    [string, GeneSearchState, GeneSearchLimit | null, GeneCoverage | null]
  >([
    ["nothing picked, coverage loading", { status: "idle" }, null, null],
    ["a pick, coverage loaded", { status: "idle" }, PLASMODIUM, COVERAGE],
    ["a search, coverage loading", { status: "loading" }, PLASMODIUM, null],
  ])("shows no spinner with %s", (_, search, limit, coverage) => {
    renderView(search, search.status === "idle" ? "" : "ama", limit, coverage);
    expect(spinner()).toBeNull();
  });

  it("shows a search's results, not the pick's counts, once searched", () => {
    renderView(found([AMA1]), "ama", PLASMODIUM);
    expect(
      screen.queryByText("2 species · 2 assemblies", { exact: false })
    ).toBeNull();
    expect(screen.getAllByRole("row")).toHaveLength(2);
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
    const box = screen.getByRole("textbox", { name: "Search genes" });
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
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "ama1" },
    });
    fireEvent.submit(screen.getByRole("search"));
    expect(onSearch).toHaveBeenCalledWith("ama1");
  });

  it("shows a new search in the box, as on going Back", () => {
    const { rerender } = renderView(found([AMA1]), "ama1");
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "typed but not searched" },
    });
    rerender("ama");
    expect(screen.getByRole("textbox")).toHaveValue("ama");
  });

  it("keeps the box focused when a search is made", () => {
    const { rerender } = renderView(found([AMA1]), "ama");
    const box = screen.getByRole("textbox");
    act(() => box.focus());
    rerender("ama1");
    expect(screen.getByRole("textbox")).toBe(box);
    expect(box).toHaveFocus();
  });

  it("shows the search in the box", () => {
    renderView(found([AMA1]), "ama");
    expect(screen.getByRole("textbox")).toHaveValue("ama");
  });

  it("lists each result's gene ID, what else it matched on, symbol, protein name and organism", () => {
    renderView(found([AMA1, TRAMP]));
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows.map((row) => row.textContent)).toEqual([
      "PF3D7_1133400Protein accession XP_001348015.1AMA1apical membrane antigen 1Plasmodium falciparum 3D7",
      "PF3D7_1218000—thrombospondin-related apical membrane proteinPlasmodium falciparum 3D7",
    ]);
    expect(
      within(rows[1]).getByRole("link", { name: "PF3D7_1218000" })
    ).toHaveAttribute("href", `/data/genes/detail?uid=${TRAMP.geneUid}`);
    expect(
      screen.queryByRole("columnheader", { name: "Match" })
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/refine your search/)).not.toBeInTheDocument();
    expect(screen.queryByText(BIONYM_INTRO)).not.toBeInTheDocument();
  });

  it("marks the searched words in the gene ID, symbol and protein name, not the organism", () => {
    renderView({ ...found([AMA1]), searched: "pf3d7 ama1 apical plasmodium" });
    expect(marks(screen.getAllByRole("row")[1])).toEqual([
      ["PF3D7"],
      ["AMA1"],
      ["apical"],
      [],
    ]);
  });

  it("marks what a gene matched on beneath its ID when no column shows it", () => {
    const byGeneId: GeneSearchResult = {
      ...AMA1,
      matchedOn: { type: "ncbi_gene_id", value: "810891" },
    };
    renderView({ ...found([byGeneId]), searched: "810891" });
    const [idCell] = within(screen.getAllByRole("row")[1]).getAllByRole("cell");
    expect(idCell).toHaveTextContent("PF3D7_1133400NCBI Gene ID 810891");
    expect(marks(screen.getAllByRole("row")[1])[0]).toEqual(["810891"]);
  });

  it("shows nothing beneath a gene ID when a column shows the match", () => {
    const bySymbol: GeneSearchResult = {
      ...AMA1,
      matchedOn: { type: "name", value: "AMA1" },
    };
    renderView(found([bySymbol]));
    const [idCell] = within(screen.getAllByRole("row")[1]).getAllByRole("cell");
    expect(idCell).toHaveTextContent(/^PF3D7_1133400$/);
  });

  it("marks a later row's symbol when the first row has none", () => {
    renderView({ ...found([TRAMP, AMA1]), searched: "ama1" });
    expect(marks(screen.getAllByRole("row")[2])[1]).toEqual(["AMA1"]);
  });

  it("marks a later row's other match when the first row has none", () => {
    const byGeneId: GeneSearchResult = {
      ...AMA1,
      matchedOn: { type: "ncbi_gene_id", value: "810891" },
    };
    renderView({ ...found([TRAMP, byGeneId]), searched: "810891" });
    expect(marks(screen.getAllByRole("row")[2])[0]).toEqual(["810891"]);
  });

  it.each<[string, string, string, string[], string[]]>([
    [
      "those holding a searched word first",
      "polymerase",
      "polymerase X4",
      ["polymerase X4", "polymerase X5", "isoform X1", "and 3 more"],
      ["polymerase", "polymerase"],
    ],
    [
      "the first 3 of more holding a searched word",
      "isoform",
      "isoform X1",
      ["isoform X1", "isoform X2", "isoform X3", "and 3 more"],
      ["isoform", "isoform", "isoform"],
    ],
    [
      "the one the search matched first, though others hold a searched word",
      "isoform X6",
      "isoform X6",
      ["isoform X6", "isoform X1", "isoform X2", "and 3 more"],
      ["isoform", "X6", "isoform", "isoform"],
    ],
    [
      "the one the search matched, then others holding a searched word",
      "polymerase",
      "polymerase X5",
      ["polymerase X5", "polymerase X4", "isoform X1", "and 3 more"],
      ["polymerase", "polymerase"],
    ],
  ])(
    "lists 3 protein names, one per line, %s, then how many more",
    (_, searched, matched, lines, marked) => {
      const proteinNames = [
        "isoform X1",
        "isoform X2",
        "isoform X3",
        "polymerase X4",
        "polymerase X5",
        "isoform X6",
      ];
      const matchedOn = { type: "protein_product", value: matched };
      renderView({
        ...found([{ ...AMA1, matchedOn, proteinNames }]),
        searched,
      });
      const cell = within(screen.getAllByRole("row")[1]).getAllByRole(
        "cell"
      )[2];
      const [names] = cell.children;
      expect(Array.from(names.children, (line) => line.textContent)).toEqual(
        lines
      );
      expect(
        Array.from(cell.querySelectorAll("mark"), (mark) => mark.textContent)
      ).toEqual(marked);
    }
  );

  it("shows no protein name for a gene with none", () => {
    renderView(found([{ ...TRAMP, proteinNames: [] }]));
    const cells = within(screen.getAllByRole("row")[1]).getAllByRole("cell");
    expect(cells[2]).toHaveTextContent(EMPTY_VALUE);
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

  it("names the limit when no genes match in it", () => {
    renderView(found([]), "ama", PLASMODIUM);
    expect(screen.getByRole("status")).toHaveTextContent(
      "No genes match “ama” in Plasmodium."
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

describe("getOtherMatch", () => {
  it.each<[string, GeneSearchResult["matchedOn"]]>([
    ["its gene ID", { type: "locus_tag", value: "PF3D7_1133400" }],
    ["its symbol, as a name", { type: "name", value: "AMA1" }],
    [
      "its protein name",
      { type: "protein_product", value: "apical membrane antigen 1" },
    ],
    [
      "a protein name that isn't its first",
      { type: "protein_product", value: "apical membrane antigen 1, putative" },
    ],
    [
      "a transcript name that is its protein name",
      { type: "transcript_product", value: "apical membrane antigen 1" },
    ],
  ])("is null for a match on %s", (_, matchedOn) => {
    const result: GeneSearchResult = {
      ...AMA1,
      matchedOn,
      proteinNames: [
        "apical membrane antigen 1",
        "apical membrane antigen 1, putative",
      ],
    };
    expect(getOtherMatch(result)).toBeNull();
  });

  it.each<[string, string, string]>([
    ["ncbi_gene_id", "810891", "NCBI Gene ID"],
    ["old_locus_tag", "PF3D7_0105400.1", "Previous gene ID"],
    ["protein_accession", "XP_001348015.1", "Protein accession"],
    ["protein_product", "RNA-dependent RNA polymerase", "Protein piece"],
    ["transcript_id", "XM_001347979.2", "Transcript ID"],
    [
      "transcript_product",
      "putative apical polar ring protein APR1",
      "Transcript name",
    ],
  ])("labels a %s match", (type, value, label) => {
    expect(getOtherMatch({ ...AMA1, matchedOn: { type, value } })).toEqual({
      label,
      value,
    });
  });
});
