import { LoganSearchView } from "@brc/views/LoganSearchView/loganSearchView";
import { ThemeProvider as EmotionThemeProvider } from "@emotion/react";
import { createTheme, ThemeProvider } from "@mui/material";
import { LOGAN_EXAMPLES } from "@repo/shared/components/LoganSearch/LoganSearchForm/examples";
import { type GeneCodingDnaState } from "@repo/shared/hooks/useGeneCodingDna";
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
const mockUseGeneCodingDna = jest.fn();
jest.mock("@repo/shared/hooks/useGeneCodingDna", () => ({
  useGeneCodingDna: (uid: string): unknown => mockUseGeneCodingDna(uid),
}));

jest.mock("@repo/shared/components/layout/SectionHero/sectionHero", () => ({
  SectionHero: (): JSX.Element => <h1>Logan Search</h1>,
}));

const theme = createTheme();

const mockKy = ky as unknown as { get: jest.Mock; post: jest.Mock };

const UID = "aa81e668-721e-5480-89ab-ee319c445b75";
// As long as Pvs230's coding DNA.
const DNA = "ACGTTGCA".repeat(1023).slice(0, 8178);
const FOUND: GeneCodingDnaState = {
  codingDna: { dna: DNA, geneUid: UID },
  gene: {
    geneUid: UID,
    locusTag: "PVP01_0415800",
    name: "PVP01_0415800",
    organism: { name: "Plasmodium vivax" },
    symbol: null,
  } as Gene,
  status: "found",
};
const SEQUENCE = `>PVP01_0415800 coding DNA, bases 1-5000 of 8178\n${DNA.slice(0, 5000)}`;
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
 * The search form's text box.
 * @returns The box.
 */
function getQueryBox(): HTMLTextAreaElement {
  const box = screen
    .getAllByRole<HTMLTextAreaElement>("textbox")
    .find(({ value }) => value.startsWith(">"));
  if (!box) throw new Error("No query box");
  return box;
}

beforeEach(() => {
  window.localStorage.clear();
  mockUseGeneCodingDna.mockReset().mockReturnValue(FOUND);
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
    expect(getQueryBox().value).toBe(SAMPLE);
    expect(mockUseGeneCodingDna).not.toHaveBeenCalled();
    expect(screen.queryByText(/Filled in with/)).not.toBeInTheDocument();
  });

  it("fills in the gene's DNA and names the gene", async () => {
    await renderPage({ gene: UID });
    expect(mockUseGeneCodingDna).toHaveBeenCalledWith(UID);
    expect(getQueryBox().value).toBe(SEQUENCE);
    const link = screen.getByRole("link", { name: "PVP01_0415800" });
    expect(link).toHaveAttribute("href", `/data/genes/detail?uid=${UID}`);
    expect(link.parentElement).toHaveTextContent(
      /^Filled in with the coding DNA of PVP01_0415800, Plasmodium vivax\.$/
    );
  });

  it.each([
    [1869, "bases 1-1869 of 1869"],
    [5000, "bases 1-5000 of 5000"],
    [5001, "bases 1-5000 of 5001"],
  ])("fills in up to 5,000 of %i bases", async (bases, range) => {
    const dna = DNA.slice(0, bases);
    mockUseGeneCodingDna.mockReturnValue({
      ...FOUND,
      codingDna: { dna, geneUid: UID },
    });
    await renderPage({ gene: UID });
    expect(getQueryBox().value).toBe(
      `>PVP01_0415800 coding DNA, ${range}\n${dna.slice(0, 5000)}`
    );
  });

  it("fills it in when the router's query comes after the first render", async () => {
    const navigate = await renderPage({});
    expect(getQueryBox().value).toBe(SAMPLE);
    await navigate({ gene: UID });
    expect(getQueryBox().value).toBe(SEQUENCE);
  });

  it("sends nothing until asked, then the DNA and the two indexes", async () => {
    await renderPage({ gene: UID });
    expect(mockKy.post).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Search Logan" }));
    });
    expect(mockKy.post).toHaveBeenCalledTimes(1);
    expect(mockKy.post.mock.calls[0][1].json).toEqual({
      indexes: ["GENOMIC_INV", "TRANSCRIPTOMIC_INV"],
      sequence: SEQUENCE,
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

  it("says the gene's DNA is loading, with no form to fill in yet", async () => {
    mockUseGeneCodingDna.mockReturnValue({ status: "loading" });
    await renderPage({ gene: UID });
    expect(screen.getByText("Loading the gene's DNA…")).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("says so above the usual form when the DNA can't be loaded", async () => {
    mockUseGeneCodingDna.mockReturnValue({ status: "unavailable" });
    await renderPage({ gene: UID });
    expect(screen.getByText(/DNA couldn't be loaded/)).toBeInTheDocument();
    expect(getQueryBox().value).toBe(SAMPLE);
  });

  it.each(["job", "request", "hold"])(
    "ignores the gene on a link that has ?%s= too",
    async (param) => {
      await renderPage({ gene: UID, [param]: "1" });
      expect(mockUseGeneCodingDna).not.toHaveBeenCalled();
      expect(getQueryBox().value).toBe(SAMPLE);
    }
  );
});
