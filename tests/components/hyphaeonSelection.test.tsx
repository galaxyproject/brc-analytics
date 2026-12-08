import { HyphaeonSelectionReportView } from "@brc/components/HyphaeonSelection/hyphaeonSelectionReport";
import {
  defaultSelectedSite,
  formatOutcomeLabel,
  formatPValue,
  negLog10P,
  resolveDownloadUrl,
  siteTier,
  topCandidateSites,
} from "@brc/components/HyphaeonSelection/utils";
import { ThemeProvider as EmotionThemeProvider } from "@emotion/react";
import { createTheme, ThemeProvider } from "@mui/material";
import { type HyphaeonSelectionReport } from "@repo/shared/services/genes/selectionTypes";
import "@testing-library/jest-dom";
import { fireEvent, render, screen, within } from "@testing-library/react";

const theme = createTheme();

const REPORT: HyphaeonSelectionReport = {
  artifactsMasked: [],
  assembly: "GCA_900093555.2",
  attributionEnabled: true,
  attributions: {
    "951": {
      consensusAa: "D",
      consensusCodon: "GAC",
      drivingSpecies: [
        {
          consensusAa: "D",
          consensusCodon: "GAC",
          deltaLrt: 2.4391,
          meanPatristicDepth: 0.0299,
          observedAa: "C",
          observedCodon: "TGC",
          pctSignalExplained: 73.49,
          taxon: "PvSY56",
          taxonIndex: 3,
        },
      ],
      numMutatedTaxa: 1,
      predictedLrt: 3.3191,
      site0Indexed: 950,
      site1Indexed: 951,
      whenSelectionOccurred: {
        evolutionaryEpoch: "Recent Terminal / Tip Sweep",
        modeOfAdaptation: "Single-Lineage Clade Sweep",
        treeDepthRatio: 0.8473,
        weightedPatristicDepth: 0.0299,
      },
    },
  },
  bundleId: "hyphaeon-selection-v1-GCA_900093555.2-abcdef123456-12345678",
  codonCount: 1251,
  downloads: {
    reportCsv:
      "/api/v1/assets/files/bundles/hyphaeon-selection-v1-GCA_900093555.2-abcdef123456-12345678/hyphaeon-meme.csv",
    reportJson:
      "/api/v1/assets/files/bundles/hyphaeon-selection-v1-GCA_900093555.2-abcdef123456-12345678/hyphaeon-meme.json",
    roCrate:
      "/api/v1/assets/files/bundles/hyphaeon-selection-v1-GCA_900093555.2-abcdef123456-12345678/ro-crate.zip",
  },
  filterEnabled: true,
  geneUid: "11111111-2222-5333-8444-555555555555",
  locusTag: "PVP01_0104700",
  producerVersion: 1,
  properties: {
    artifacts_masked_count: 0,
    attributed_sites: 1,
    codon_count: 1251,
    flags: [],
    max_lrt: 3.3191,
    min_p_value: 0.09029,
    min_q_value: 0.6667,
    outcome: "suggestive",
    sites_p_lt_005: 0,
    sites_p_lt_010: 1,
    sites_q_lt_010: 0,
    taxa_count: 7,
    variable_sites: 67,
  },
  publishedAt: "2026-12-07T21:00:00Z",
  runtimeSec: 0.42,
  sites: [
    {
      hyphaeonLrt: 0.0,
      isInvariable: true,
      pValue: 0.6667,
      qValue: 0.6667,
      site: 1,
    },
    {
      hyphaeonLrt: 1.45,
      isInvariable: false,
      pValue: 0.24,
      qValue: 0.6667,
      site: 412,
    },
    {
      hyphaeonLrt: 3.3191,
      isInvariable: false,
      pValue: 0.09029,
      qValue: 0.6667,
      site: 951,
    },
  ],
  taxaCount: 7,
};

function renderReport(report: HyphaeonSelectionReport = REPORT): void {
  render(
    <ThemeProvider theme={theme}>
      <EmotionThemeProvider theme={theme}>
        <HyphaeonSelectionReportView report={report} />
      </EmotionThemeProvider>
    </ThemeProvider>
  );
}

describe("HyphAeon selection utils", () => {
  it("classifies site significance tiers cleanly", () => {
    expect(
      siteTier({
        hyphaeonLrt: 0,
        isInvariable: true,
        pValue: 0.67,
        qValue: 0.67,
        site: 1,
      })
    ).toBe("invariable");
    expect(
      siteTier({
        hyphaeonLrt: 9.5,
        isInvariable: false,
        pValue: 0.002,
        qValue: 0.04,
        site: 2,
      })
    ).toBe("fdr");
    expect(
      siteTier({
        hyphaeonLrt: 4.2,
        isInvariable: false,
        pValue: 0.04,
        qValue: 0.3,
        site: 3,
      })
    ).toBe("nominal");
    expect(
      siteTier({
        hyphaeonLrt: 3.32,
        isInvariable: false,
        pValue: 0.09,
        qValue: 0.67,
        site: 4,
      })
    ).toBe("suggestive");
    expect(
      siteTier({
        hyphaeonLrt: 1.1,
        isInvariable: false,
        pValue: 0.29,
        qValue: 0.67,
        site: 5,
      })
    ).toBe("variable");
  });

  it("handles zero p-values and formats p-values cleanly", () => {
    expect(negLog10P(0)).toBeCloseTo(12, 4);
    expect(formatPValue(0)).toBe("< 1e-12");
    expect(formatPValue(0.00012)).toBe("1.20e-4");
    expect(formatPValue(0.09029)).toBe("0.0903");
    expect(formatOutcomeLabel("selected")).toBe("Positive selection detected");
  });

  it("defaults selection to the top attributed site and sorts candidates by LRT", () => {
    expect(defaultSelectedSite(REPORT)).toBe(951);
    expect(topCandidateSites(REPORT).map((s) => s.site)).toStrictEqual([
      951, 412,
    ]);
  });

  it("rejects non-http and protocol-relative download URLs", () => {
    expect(resolveDownloadUrl("javascript:alert(1)")).toBe("#");
    expect(resolveDownloadUrl("//evil.example/file.json")).toBe("#");
    expect(resolveDownloadUrl("https://usegalaxy.org/a")).toBe(
      "https://usegalaxy.org/a"
    );
    expect(resolveDownloadUrl("/api/v1/assets/files/b1/a.json")).toContain(
      "/api/v1/assets/files/b1/a.json"
    );
  });
});

describe("HyphaeonSelectionReportView", () => {
  it("renders summary metrics, default attribution card, and download links", () => {
    renderReport();
    expect(screen.getByText("Suggestive site signal")).toBeInTheDocument();
    expect(screen.getByText("1,251")).toBeInTheDocument();
    expect(screen.getAllByText("3.32").length).toBeGreaterThanOrEqual(2);

    const detail = screen.getByLabelText("Selected codon site details");
    expect(detail).toHaveTextContent("Codon 951");
    expect(detail).toHaveTextContent("PvSY56");
    expect(detail).toHaveTextContent("D951C");
    expect(detail).toHaveTextContent("73.5%");
    expect(detail).toHaveTextContent("Recent Terminal / Tip Sweep");

    expect(screen.getByRole("link", { name: "HyphAeon JSON" })).toHaveAttribute(
      "href",
      expect.stringContaining("/hyphaeon-meme.json")
    );
    expect(
      screen.getByRole("link", { name: "Site table (CSV)" })
    ).toHaveAttribute("href", expect.stringContaining("/hyphaeon-meme.csv"));
    expect(
      screen.getByRole("link", { name: "RO-Crate provenance" })
    ).toHaveAttribute("href", expect.stringContaining("/ro-crate.zip"));
    expect(
      screen.getByRole("link", { name: "About HyphAeon & PrimAeon" })
    ).toHaveAttribute("href", "/learn/primaeon");
    expect(screen.getByRole("note")).toHaveTextContent(
      /Tree-free HyphAeon MEME v0/
    );
    expect(
      screen.queryByLabelText("Orthogroup member genes")
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "Codon MSA (FASTA)" })
    ).not.toBeInTheDocument();
  });

  it("renders optional panel/orthogroup context, member links, and MSA download", () => {
    renderReport({
      ...REPORT,
      downloads: {
        ...REPORT.downloads,
        msaFasta:
          "/api/v1/assets/files/bundles/hyphaeon-selection-v1-GCA_900093555.2-abcdef123456-12345678/OG0001234.codon.fa",
      },
      memberGenes: [
        {
          assembly: "GCA_900093555.2",
          geneUid: "11111111-2222-5333-8444-555555555555",
          inGeneCatalog: true,
          locusTag: "PVP01_0104700",
          taxon: "PvP01",
        },
        {
          assembly: "GCA_029691175.1",
          geneUid: null,
          inGeneCatalog: false,
          locusTag: "PVSY56_0104700",
          taxon: "PvSY56",
        },
      ],
      orthogroupClass: "CORE-1:1",
      orthogroupId: "OG0001234",
      panelId: "p-vivax-8strain",
      panelTitle: "P. vivax 8-strain panel",
    });

    expect(screen.getByText("P. vivax 8-strain panel")).toBeInTheDocument();
    expect(screen.getByText("OG0001234")).toBeInTheDocument();
    expect(screen.getByText("CORE-1:1")).toBeInTheDocument();

    const members = screen.getByLabelText("Orthogroup member genes");
    expect(
      within(members).getByRole("link", { name: "PvP01 (PVP01_0104700)" })
    ).toHaveAttribute(
      "href",
      "/data/genes/detail?uid=11111111-2222-5333-8444-555555555555"
    );
    expect(
      within(members).getByRole("link", { name: "PvSY56 (PVSY56_0104700)" })
    ).toHaveAttribute("href", "/data/assemblies/GCA_029691175_1");

    expect(
      screen.getByRole("link", { name: "Codon MSA (FASTA)" })
    ).toHaveAttribute("href", expect.stringContaining("/OG0001234.codon.fa"));
  });

  it("switches plot y-axis between LRT and -log10(p) and updates selected site on click", () => {
    renderReport();
    const plot = screen.getByRole("group", {
      name: /HyphAeon MEME site selection plot for PVP01_0104700/,
    });
    expect(plot).toHaveTextContent("HyphAeon LRT");

    fireEvent.click(screen.getByRole("button", { name: "-log10(p)" }));
    expect(plot).toHaveTextContent("-log10(p)");

    // Select codon 412 via keyboard activation on the Top variable codons table.
    const row412 = screen.getByText("412").closest("tr");
    expect(row412).not.toBeNull();
    fireEvent.keyDown(row412 as HTMLElement, { key: "Enter" });
    const detail = screen.getByLabelText("Selected codon site details");
    expect(within(detail).getByText("Codon 412")).toBeInTheDocument();
    expect(detail).toHaveTextContent(/Click any ringed marker/);
  });
});
