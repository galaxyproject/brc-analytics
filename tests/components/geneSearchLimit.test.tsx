import { LABEL } from "@brc/views/GenesView/components/GeneSearchLimit/constants";
import { GeneSearchLimit } from "@brc/views/GenesView/components/GeneSearchLimit/geneSearchLimit";
import { LIMIT_RANK_LABEL } from "@brc/views/GenesView/constants";
import { GENE_SEARCH_LIMIT_RANK } from "@repo/shared/services/genes/constants";
import { type GeneCoverage } from "@repo/shared/services/genes/types";
import "@testing-library/jest-dom";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

const COVERAGE: GeneCoverage = {
  assemblyCount: 4,
  geneCount: 16364,
  genera: [
    {
      assemblyCount: 1,
      geneCount: 11,
      name: "Betacoronavirus",
      speciesCount: 1,
    },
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
    {
      assemblyCount: 1,
      geneCount: 6838,
      genus: "Plasmodium",
      name: "Plasmodium vivax",
    },
  ],
  speciesCount: 3,
};

/**
 * Render the limit box over COVERAGE, and type into it.
 * @param text - What to type.
 * @returns The onLimit mock.
 */
function renderAndType(text: string): jest.Mock {
  const onLimit = jest.fn();
  render(<GeneSearchLimit coverage={COVERAGE} onLimit={onLimit} />);
  const box = screen.getByRole("combobox", { name: LABEL });
  act(() => box.focus());
  fireEvent.change(box, { target: { value: text } });
  return onLimit;
}

/**
 * Each listed option's text.
 * @returns The options' text, in order.
 */
function optionTexts(): (string | null)[] {
  return screen.getAllByRole("option").map((option) => option.textContent);
}

describe("GeneSearchLimit", () => {
  it("lists the genera, then the species, with what each covers", () => {
    renderAndType("p");
    const listbox = screen.getByRole("listbox");
    expect(
      within(listbox)
        .getAllByRole("listitem")
        .map((group) => group.firstChild?.textContent)
    ).toEqual([
      LIMIT_RANK_LABEL[GENE_SEARCH_LIMIT_RANK.GENUS],
      LIMIT_RANK_LABEL[GENE_SEARCH_LIMIT_RANK.SPECIES],
    ]);
    expect(optionTexts()).toEqual([
      "Plasmodium2 species · 2 assemblies · 12,449 genes",
      "Plasmodium falciparum1 assembly · 5,611 genes",
      "Plasmodium vivax1 assembly · 6,838 genes",
    ]);
  });

  it("narrows the options to those with the typed text, highlighted", () => {
    renderAndType("VIVAX");
    expect(optionTexts()).toEqual(["Plasmodium vivax1 assembly · 6,838 genes"]);
    const [option] = screen.getAllByRole("option");
    expect(option.querySelector("mark")).toHaveTextContent(/^vivax$/);
  });

  it("calls back with the chosen genus or species", () => {
    const onLimit = renderAndType("plas");
    fireEvent.click(
      screen.getByRole("option", { name: /1 assembly · 6,838 genes/ })
    );
    expect(onLimit).toHaveBeenCalledWith({
      name: "Plasmodium vivax",
      rank: GENE_SEARCH_LIMIT_RANK.SPECIES,
    });
  });

  it("is disabled until the coverage loads", () => {
    render(<GeneSearchLimit coverage={null} onLimit={jest.fn()} />);
    expect(screen.getByRole("combobox", { name: LABEL })).toBeDisabled();
  });
});
