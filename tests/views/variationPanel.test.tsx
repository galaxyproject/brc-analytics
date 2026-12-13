import { VariationPanel } from "@brc/views/GeneDetailView/components/VariationPanel/variationPanel";
import { ThemeProvider as EmotionThemeProvider } from "@emotion/react";
import { createTheme, ThemeProvider } from "@mui/material";
import { type GeneVariation } from "@repo/shared/services/genes/types";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
// jest-dom matchers aren't registered globally in this repo's jest config.
import "@testing-library/jest-dom";
import PVS230_JSON from "./data/pvs230-variation.json";

// Pvs230's differences, as the gene API returns them for the test alignments.
const PVS230 = PVS230_JSON as GeneVariation;
const UID = "aa81e668-721e-5480-89ab-ee319c445b75";
const theme = createTheme();

/**
 * Render the panel.
 * @param variation - The gene's variation.
 */
function renderPanel(variation: GeneVariation): void {
  render(
    <ThemeProvider theme={theme}>
      <EmotionThemeProvider theme={theme}>
        <VariationPanel geneUid={UID} variation={variation} />
      </EmotionThemeProvider>
    </ThemeProvider>
  );
}

/**
 * A table, found by its caption.
 * @param caption - The caption, or a pattern it matches.
 * @returns The table.
 */
function getTable(caption: string | RegExp): HTMLElement {
  return screen.getByRole("table", { name: caption });
}

/**
 * A table's rows below its header, each as its cells' text.
 * @param table - The table.
 * @returns The rows.
 */
function bodyRows(table: HTMLElement): string[][] {
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) =>
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent ?? "")
    );
}

/**
 * The positions marked on a strain's strip.
 * @param strain - The strain.
 * @returns The positions, in order.
 */
function marks(strain: string): number[] {
  const strip = screen.getByRole("img", {
    name: new RegExp(`^${strain} differs from P01`),
  });
  return Array.from(strip.querySelectorAll("[data-position]")).map((mark) =>
    Number(mark.getAttribute("data-position"))
  );
}

describe("VariationPanel", () => {
  it("lists Pvs230's 18 positions, and PvSY56's 64 apart", () => {
    renderPanel(PVS230);
    const between = getTable(
      "18 positions where the strains differ, apart from PvSY56"
    );
    expect(bodyRows(between)).toHaveLength(18);
    const separate = screen.getByRole("table", {
      hidden: true,
      name: "64 more positions where only PvSY56 differs",
    });
    expect(bodyRows(separate)).toHaveLength(64);
  });

  it("keeps PvSY56's positions closed until the reader opens them", () => {
    renderPanel(PVS230);
    const summary = screen.getByText(
      "PvSY56 differs at 64 more positions, where the other strains match P01"
    );
    const details = summary.closest("details") as HTMLDetailsElement;
    const table = screen.getByRole("table", {
      hidden: true,
      name: "64 more positions where only PvSY56 differs",
    });
    expect(details.open).toBe(false);
    expect(table).not.toBeVisible();
    act(() => {
      fireEvent.click(summary);
    });
    expect(details.open).toBe(true);
    expect(table).toBeVisible();
  });

  it("shows each strain's amino acid at a position, marking those that differ from P01", () => {
    renderPanel(PVS230);
    const table = getTable(/positions where the strains differ/);
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((cell) => cell.textContent);
    expect(headers).toStrictEqual(["Position", ...PVS230.strains]);
    const row = within(table).getByRole("row", { name: /^264 / });
    const cells = within(row).getAllByRole("cell");
    expect(cells.map((cell) => cell.textContent)).toStrictEqual([
      "264",
      "D",
      "A",
      "A",
      "A",
      "A",
      "D",
      "A",
      "A",
    ]);
    // P01 and PvT01 aren't marked; the strains with A are.
    expect(cells[1].querySelector("span")).toBeNull();
    expect(cells[2].querySelector("span")).toHaveTextContent("A");
    expect(cells[6].querySelector("span")).toBeNull();
  });

  it("marks each strain's strip where its amino acid differs from P01's, PvSY56's last", () => {
    renderPanel(PVS230);
    const strips = screen
      .getAllByRole("img")
      .map((strip) => strip.getAttribute("aria-label"));
    expect(strips.map((label) => label?.split(" ")[0])).toStrictEqual([
      "Sal-I",
      "PvW1",
      "PAM",
      "PvT01",
      "PvC01",
      "MHC087",
      "PvSY56",
    ]);
    // Position 264: every strain but PvT01 has A where P01 has D.
    expect(marks("Sal-I")).toContain(264);
    expect(marks("PvT01")).not.toContain(264);
    // Position 2407: every strain has K where P01 has N.
    for (const strain of PVS230.strains.slice(1))
      expect(marks(strain)).toContain(2407);
    // PvSY56's strip has its own 64 positions too.
    const separate = PVS230.separateOnly.map((p) => p.position);
    expect(marks("PvSY56")).toEqual(expect.arrayContaining(separate));
    // No strain other than PvSY56 is marked at a position only it differs at.
    expect(marks("Sal-I").filter((p) => separate.includes(p))).toStrictEqual(
      []
    );
  });

  it("says so when the strains don't differ, with no chart or table", () => {
    renderPanel({ ...PVS230, between: [], separateOnly: [] });
    expect(screen.getByText("The 8 strains don't differ.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });

  it("counts one position in the singular, and two strains set apart in the plural", () => {
    const [first] = PVS230.between;
    renderPanel({
      ...PVS230,
      between: [first],
      separateOnly: [PVS230.separateOnly[0]],
      separateStrains: ["PvSY56", "MHC087"],
    });
    expect(
      getTable(
        "1 position where the strains differ, apart from PvSY56 and MHC087"
      )
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "PvSY56 and MHC087 differ at 1 more position, where the other strains match P01"
      )
    ).toBeInTheDocument();
  });

  it("names no strains set apart when there are none", () => {
    renderPanel({ ...PVS230, separateOnly: [], separateStrains: [] });
    expect(
      getTable("18 positions where the strains differ")
    ).toBeInTheDocument();
  });

  it("says so when only PvSY56 differs", () => {
    renderPanel({ ...PVS230, between: [] });
    expect(
      screen.getByText("Apart from PvSY56, the strains don't differ.")
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "PvSY56 differs at 64 more positions, where the other strains match P01"
      )
    ).toBeInTheDocument();
  });

  it("says what the letters are, and that the strains aren't field samples", () => {
    renderPanel(PVS230);
    const panel = screen.getByRole("region", { name: "Where strains differ" });
    expect(panel).toHaveTextContent(
      "Each letter is an amino acid; bold ones differ from P01's."
    );
    expect(panel).toHaveTextContent(
      "not field samples, so this shows where they differ, not how common each difference is"
    );
  });

  it("links to both alignments' downloads and to their source", () => {
    renderPanel(PVS230);
    expect(
      screen.getByRole("link", {
        name: "Download the protein alignment (FASTA)",
      })
    ).toHaveAttribute(
      "href",
      `/api/v1/genes/${UID}/variation/alignment?sequence=protein`
    );
    expect(
      screen.getByRole("link", {
        name: "Download the DNA alignment, by codon (FASTA)",
      })
    ).toHaveAttribute(
      "href",
      `/api/v1/genes/${UID}/variation/alignment?sequence=codon`
    );
    expect(
      screen.getByRole("link", {
        name: "P. vivax pangenome project's alignments",
      })
    ).toHaveAttribute("href", PVS230.sourceUrl);
  });
});
