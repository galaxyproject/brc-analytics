import { GeneDetailView } from "@brc/views/GeneDetailView/geneDetailView";
import { ThemeProvider as EmotionThemeProvider } from "@emotion/react";
import { createTheme, ThemeProvider } from "@mui/material";
import {
  type BionymClaims,
  type Gene,
  type GeneCodingSequence,
  type GeneProteinPiece,
} from "@repo/shared/services/genes/types";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { type JSX } from "react";
// jest-dom matchers aren't registered globally in this repo's jest config.
import "@testing-library/jest-dom";

// The navigations the section has asked Next's router for, not yet made.
const mockNavigations: { done: () => void; url: string }[] = [];

// findable-ui's StaticImage reads the base path from the router; the BioNym
// section's tabs navigate with it. A navigation changes the hash only when a
// test makes it: Next writes the hash with no hashchange event, so the section
// sees it only when Next renders the navigation.
jest.mock("next/router", () => ({
  useRouter: (): {
    basePath: string;
    push: (url: string) => Promise<boolean>;
  } => ({
    basePath: "",
    push: (url: string): Promise<boolean> =>
      new Promise((resolve) => {
        mockNavigations.push({ done: () => resolve(true), url });
      }),
  }),
}));

/**
 * The URLs of the navigations the section has asked for, not yet made.
 * @returns The URLs.
 */
function navigationUrls(): string[] {
  return mockNavigations.map(({ url }) => url);
}

/**
 * Change the URL hash, and wait for the hashchange the section follows.
 * @param hash - The new hash.
 */
async function setHash(hash: string): Promise<void> {
  await act(
    () =>
      new Promise((resolve) => {
        window.addEventListener("hashchange", resolve, { once: true });
        window.location.hash = hash;
      })
  );
}

/**
 * Make the navigations the section has asked for, in order, as Next would.
 */
async function navigate(): Promise<void> {
  for (const { done, url } of mockNavigations.splice(0)) {
    await setHash(url);
    await act(async () => done());
  }
}

// The Graph tab loads BioNym's D3 components, which Jest can't load as ES
// modules; its own tests cover it. Here it shows the threshold it's given.
jest.mock(
  "../../sites/brc-analytics/views/GeneDetailView/components/BionymSection/components/GraphPanel/graphPanel",
  () => ({
    GraphPanel: ({
      geneUid,
      minConfidence,
    }: {
      geneUid: string;
      minConfidence: number;
    }): JSX.Element => (
      <div data-testid="graph-panel">
        Graph of {geneUid} at {minConfidence}
      </div>
    ),
  })
);

// AMA1, as the gene API returns it for the checked-in 3D7 snapshot. Typed in
// full, not cast, so the type checker sees every GeneOrganism field.
const GENE: Gene = {
  aliases: [
    {
      current: true,
      publisher: "NCBI RefSeq",
      type: "ncbi_gene_id",
      value: "810891",
      via: null,
    },
  ],
  assemblyAccession: "GCF_000002765.6",
  biotype: "protein_coding",
  codingDnaBases: 1869,
  codingSequences: [],
  frameshiftNote: null,
  geneUid: "d9049485-ed74-5455-98c2-5dc13eef544a",
  location: {
    end: 1296696,
    seqName: "NC_037282.1",
    start: 1292966,
    strand: "+",
  },
  locusTag: "PF3D7_1133400",
  name: "AMA1",
  organism: {
    name: "Plasmodium falciparum 3D7",
    speciesTaxonomyId: "5833",
    taxonomyId: "36329",
  },
  pageUrl:
    "http://localhost:3000/data/genes/detail?uid=d9049485-ed74-5455-98c2-5dc13eef544a",
  provenance: {
    annotationSetVersionId: "ncbi-refseq-GCF_000002765.6-6ebba335",
    genesAsOf: null,
    provider: "Community Annotation",
    publisher: "NCBI RefSeq",
    releaseDate: "2026-09-18",
    releaseLabel: "RS_2026_09",
    retrievedAt: "2026-11-03T01:27:26Z",
  },
  status: "current",
  symbol: "AMA1",
  transcripts: [
    {
      gff3RowId: "rna-XM_001347979.2",
      location: {
        end: 1296696,
        seqName: "NC_037282.1",
        start: 1292966,
        strand: "+",
      },
      proteinAccession: "XP_001348015.1",
      proteinPieces: [],
      proteinProduct: "apical membrane antigen 1",
      transcriptId: "XM_001347979.2",
      transcriptProduct: "apical membrane antigen 1",
    },
  ],
  ucscBrowserUrl: "https://genome.ucsc.edu/h/GCF_000002765.6",
};

// P. vivax P01's Pvs230.
const CODING_SEQUENCE: GeneCodingSequence = {
  gff3RowId: "cds-VUZ93809.1",
  proteinAccession: "VUZ93809.1",
  proteinPieces: [],
  proteinProduct: "6-cysteine protein P230, putative",
};

const LOCATION_TEXT = "NC_037282.1:1,292,966-1,296,696 (+)";

const theme = createTheme();

// A BioNym graph's claims, as the gene API returns them: sources by title, and
// each source's claims by confidence, highest first.
const BIONYM: BionymClaims = {
  geneUid: GENE.geneUid,
  input: "PF3D7_1133400",
  runDate: "2026-11-02",
  sources: [
    {
      claims: [
        { confidence: 0.85, quote: "Quote A1.", text: "Claim A1" },
        { confidence: 0.5, quote: "Quote A2.", text: "Claim A2" },
      ],
      id: "pubmed:1",
      kind: "paper",
      title: "A paper",
      url: "https://pubmed.ncbi.nlm.nih.gov/1/",
    },
    {
      claims: [
        { confidence: 0.99, quote: "Quote B1.", text: "Claim B1" },
        { confidence: 0.9, quote: "Quote B2.", text: "Claim B2" },
      ],
      id: "dataset:2",
      kind: "dataset",
      title: "B dataset",
      url: null,
    },
  ],
  summary: [
    { confidence: 0.85, text: "Statement 1" },
    { confidence: 0.79, text: "Statement 2" },
    { confidence: 0.9, text: "Statement 3" },
    { confidence: 0.56, text: "Statement 4" },
    { confidence: 0.8, text: "Statement 5" },
  ],
};

/**
 * The value of one of the gene page's fields.
 * @param label - Field label, e.g. "Location".
 * @returns The value element.
 */
function getFieldValue(label: string): HTMLElement {
  const value = screen.getByText(label).nextElementSibling;
  if (!(value instanceof HTMLElement)) throw new Error(`No ${label} value`);
  return value;
}

/**
 * Renders the gene page for the given gene.
 * @param gene - Gene.
 * @param bionym - The claims in the gene's BioNym graph, if it has one.
 */
function renderGene(gene: Gene, bionym: BionymClaims | null = null): void {
  render(
    <ThemeProvider theme={theme}>
      <EmotionThemeProvider theme={theme}>
        <GeneDetailView bionym={bionym} gene={gene} />
      </EmotionThemeProvider>
    </ThemeProvider>
  );
}

describe("GeneDetailView", () => {
  it("links the organism to its species' organism page", () => {
    renderGene(GENE);
    const link = screen.getByRole("link", {
      name: "Plasmodium falciparum 3D7",
    });
    // The species' ID (5833), not the strain's (36329), which has no page.
    expect(link).toHaveAttribute("href", "/data/organisms/5833");
    expect(link).not.toHaveAttribute("target");
  });

  it("shows a protein-coding gene's type by its display name", () => {
    renderGene(GENE);
    expect(getFieldValue("Gene type")).toHaveTextContent(/^Protein-coding$/);
  });

  it("shows a gene type that isn't protein-coding", () => {
    renderGene({ ...GENE, biotype: "tRNA" });
    expect(getFieldValue("Gene type")).toHaveTextContent(/^tRNA$/);
  });

  it("shows a gene type with no display name as written", () => {
    renderGene({ ...GENE, biotype: "new_biotype" });
    expect(getFieldValue("Gene type")).toHaveTextContent(/^new_biotype$/);
  });

  it("leaves out the gene type when the gene has none", () => {
    renderGene({ ...GENE, biotype: null });
    expect(screen.queryByText("Gene type")).not.toBeInTheDocument();
  });

  it("links the NCBI GeneID to its NCBI Gene page, in a new tab", () => {
    renderGene(GENE);
    const link = within(getFieldValue("NCBI GeneID")).getByRole("link", {
      name: /810891/,
    });
    expect(link).toHaveAttribute(
      "href",
      "https://www.ncbi.nlm.nih.gov/gene/810891"
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(link).toHaveTextContent("810891");
    expect(
      within(link).getByRole("img", { name: "opens in a new tab" })
    ).toBeInTheDocument();
  });

  it("leaves out the NCBI GeneID when the gene has none", () => {
    renderGene({ ...GENE, aliases: [] });
    expect(screen.queryByText("NCBI GeneID")).not.toBeInTheDocument();
  });

  it("lists the details without repeating the title's ID and symbol", () => {
    renderGene(GENE);
    expect(
      screen.getAllByRole("term").map((term) => term.textContent)
    ).toStrictEqual([
      "Organism",
      "Gene type",
      "Assembly",
      "NCBI GeneID",
      "Location",
      "Annotation",
    ]);
  });

  it("leaves out previous gene IDs when the gene has none", () => {
    renderGene(GENE);
    expect(screen.queryByText("Previous gene IDs")).not.toBeInTheDocument();
  });

  it("lists each previous ID with its publisher", () => {
    // TOP6A, which has a previous locus tag.
    renderGene({
      ...GENE,
      aliases: [
        ...GENE.aliases,
        {
          current: false,
          publisher: "NCBI RefSeq",
          type: "old_locus_tag",
          value: "PF3D7_1217100.2",
          via: null,
        },
        {
          current: false,
          publisher: "NCBI GenBank",
          type: "old_locus_tag",
          value: "PFL0815w",
          via: null,
        },
      ],
      locusTag: "PF3D7_1217100",
      name: "TOP6A",
      symbol: "TOP6A",
    });
    expect(
      Array.from(
        getFieldValue("Previous gene IDs").children,
        (child) => child.textContent
      )
    ).toStrictEqual([
      "PF3D7_1217100.2 (NCBI RefSeq)",
      "PFL0815w (NCBI GenBank)",
    ]);
  });

  it("names the annotation the gene was read from and when it was retrieved", () => {
    renderGene(GENE);
    expect(getFieldValue("Annotation")).toHaveTextContent(
      /^NCBI RefSeq \(Community Annotation, RS_2026_09, released 2026-09-18\), retrieved 2026-11-03$/
    );
  });

  it("adds the date the annotation's genes last changed, when known", () => {
    renderGene({
      ...GENE,
      provenance: { ...GENE.provenance, genesAsOf: "2026-10-01" },
    });
    expect(getFieldValue("Annotation")).toHaveTextContent(
      "(Community Annotation, RS_2026_09, released 2026-09-18; genes as of 2026-10-01)"
    );
  });

  it("names an annotation that has no release label by its provider and date", () => {
    // P. vivax P01's.
    renderGene({
      ...GENE,
      provenance: {
        ...GENE.provenance,
        provider: "WTSI",
        publisher: "NCBI GenBank",
        releaseDate: "2019-08-01",
        releaseLabel: null,
      },
    });
    expect(getFieldValue("Annotation")).toHaveTextContent(
      /^NCBI GenBank \(WTSI, released 2019-08-01\), retrieved 2026-11-03$/
    );
  });

  it("leaves out the annotation fields it doesn't give", () => {
    renderGene({
      ...GENE,
      provenance: {
        ...GENE.provenance,
        provider: null,
        releaseLabel: null,
      },
    });
    expect(getFieldValue("Annotation")).toHaveTextContent(
      /^NCBI RefSeq \(released 2026-09-18\), retrieved 2026-11-03$/
    );
  });

  it("leaves out the brackets when the annotation gives no details", () => {
    renderGene({
      ...GENE,
      provenance: {
        ...GENE.provenance,
        provider: null,
        releaseDate: null,
        releaseLabel: null,
      },
    });
    expect(getFieldValue("Annotation")).toHaveTextContent(
      /^NCBI RefSeq, retrieved 2026-11-03$/
    );
  });

  it("links the location to UCSC at the gene's coordinates, in a new tab", () => {
    renderGene(GENE);
    const link = screen.getByRole("link", { name: /NC_037282\.1/ });
    expect(link).toHaveAttribute(
      "href",
      "https://genome.ucsc.edu/h/GCF_000002765.6?position=NC_037282.1:1292966-1296696"
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(link).toHaveTextContent(LOCATION_TEXT);
    expect(
      within(link).getByRole("img", { name: "UCSC Genome Browser" })
    ).toBeInTheDocument();
  });

  it("shows the location as plain text when the assembly has no UCSC browser", () => {
    renderGene({ ...GENE, ucscBrowserUrl: null });
    const value = getFieldValue("Location");
    expect(value).toHaveTextContent(LOCATION_TEXT);
    expect(
      screen.queryByRole("link", { name: /NC_037282\.1/ })
    ).not.toBeInTheDocument();
    // No UCSC logo or off-site icon beside the unlinked location.
    expect(
      within(value).queryByRole("img", { name: "UCSC Genome Browser" })
    ).not.toBeInTheDocument();
    expect(
      within(value).queryByRole("img", { name: "opens in a new tab" })
    ).not.toBeInTheDocument();
  });

  it("shows the details, what to do with the gene, its proteins, then BioNym's summary and evidence", () => {
    renderGene(GENE, BIONYM);
    const section = screen.getByRole("region", { name: "Analyze this gene" });
    expect(
      screen.getByText("Annotation").compareDocumentPosition(section) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(
      screen
        .getAllByRole("heading", { level: 2 })
        .map((heading) => heading.textContent)
    ).toStrictEqual([
      "Analyze this gene",
      "Proteins and transcripts",
      "Summary by BioNym",
      "Evidence gathered by BioNym",
    ]);
  });
});

describe("GeneDetailView's protein name", () => {
  const [TRANSCRIPT] = GENE.transcripts;

  /**
   * The text under the gene page's title.
   * @param gene - The fields that differ from AMA1's.
   * @returns The text, or undefined when there is none.
   */
  function getSubTitle(gene: Partial<Gene>): string | undefined {
    renderGene({ ...GENE, ...gene });
    return (
      screen.getByRole("heading", { level: 1 }).nextElementSibling
        ?.textContent ?? undefined
    );
  }

  it.each<[string, Partial<Gene>, string | undefined]>([
    ["a transcript's protein", {}, "apical membrane antigen 1"],
    [
      "a protein with no transcript",
      { codingSequences: [CODING_SEQUENCE], transcripts: [] },
      "6-cysteine protein P230, putative",
    ],
    [
      "two proteins with one name",
      {
        transcripts: [
          TRANSCRIPT,
          { ...TRANSCRIPT, gff3RowId: "rna-2", proteinAccession: "XP_2.1" },
        ],
      },
      "apical membrane antigen 1",
    ],
    [
      "a transcript with no protein beside one that has one",
      {
        transcripts: [
          { ...TRANSCRIPT, gff3RowId: "rna-2", proteinProduct: null },
          TRANSCRIPT,
        ],
      },
      "apical membrane antigen 1",
    ],
    [
      "two proteins with different names, in code-point order",
      {
        transcripts: [
          { ...TRANSCRIPT, gff3RowId: "rna-2", proteinProduct: "other" },
          TRANSCRIPT,
        ],
      },
      "apical membrane antigen 1 · other",
    ],
    [
      "proteins with different names, the one given most often first",
      {
        codingSequences: [{ ...CODING_SEQUENCE, proteinProduct: "other" }],
        transcripts: [
          TRANSCRIPT,
          { ...TRANSCRIPT, gff3RowId: "rna-2", proteinProduct: "other" },
        ],
      },
      "other · apical membrane antigen 1",
    ],
    [
      "five proteins with different names, the first 3",
      {
        transcripts: ["p1", "p2", "p3", "p4", "p5"].map((proteinProduct) => ({
          ...TRANSCRIPT,
          gff3RowId: `rna-${proteinProduct}`,
          proteinProduct,
        })),
      },
      "p1 · p2 · p3 and 2 more",
    ],
    ["no protein", { transcripts: [] }, undefined],
  ])("is under the title, for a gene with %s", (_, gene, expected) => {
    expect(getSubTitle(gene)).toBe(expected);
  });
});

describe("GeneDetailView's Analyze this gene section", () => {
  it("links to Logan Search for the gene", () => {
    renderGene(GENE);
    const link = screen.getByRole("link", { name: "Search with Logan" });
    expect(link).toHaveAttribute("href", `/logan-search?gene=${GENE.geneUid}`);
    expect(link).not.toHaveAttribute("target");
  });

  it("says the search uses the whole of the gene's longest coding sequence", () => {
    renderGene({ ...GENE, codingDnaBases: 8178 });
    const section = screen.getByRole("region", { name: "Analyze this gene" });
    expect(section).toHaveTextContent(
      "Uses the gene's longest coding sequence, 8,178 bases."
    );
  });

  it("isn't shown for a gene with no coding DNA", () => {
    renderGene({ ...GENE, codingDnaBases: null });
    expect(screen.queryByText("Analyze this gene")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "Search with Logan" })
    ).not.toBeInTheDocument();
  });
});

describe("GeneDetailView's proteins and transcripts", () => {
  const NO_TRANSCRIPT = "NCBI's file doesn't list a transcript for this gene.";
  const NO_PROTEIN =
    "NCBI's file doesn't list a transcript or a protein for this gene.";
  const PROTEIN_COLUMNS = ["Protein", "Protein product"];
  const TRANSCRIPT_COLUMNS = ["Transcript", "Transcript product"];

  /**
   * Renders the gene page with the given transcripts and coding sequences.
   * @param gene - The fields that differ from AMA1's.
   * @returns The section.
   */
  function renderSection(gene: Partial<Gene>): HTMLElement {
    renderGene({ ...GENE, ...gene });
    return screen.getByRole("region", { name: "Proteins and transcripts" });
  }

  /**
   * The text of each cell of the section's table, by row, header first.
   * @param section - The section.
   * @returns The rows.
   */
  function getTable(section: HTMLElement): (string | null)[][] {
    return within(section)
      .getAllByRole("row")
      .map((row) => Array.from(row.children, (cell) => cell.textContent));
  }

  it("lists each transcript after its protein, with a dash for each missing value", () => {
    const section = renderSection({
      transcripts: [
        ...GENE.transcripts,
        // Made up: a transcript with no transcript ID or protein.
        {
          gff3RowId: "rna-PF3D7_1133400",
          location: GENE.location,
          proteinAccession: null,
          proteinPieces: [],
          proteinProduct: null,
          transcriptId: null,
          transcriptProduct: "a product",
        },
      ],
    });
    expect(getTable(section)).toStrictEqual([
      [...PROTEIN_COLUMNS, ...TRANSCRIPT_COLUMNS],
      [
        "XP_001348015.1",
        "apical membrane antigen 1",
        "XM_001347979.2",
        "apical membrane antigen 1",
      ],
      ["—", "—", "—", "a product"],
    ]);
    expect(within(section).queryByText(/NCBI's file/)).not.toBeInTheDocument();
  });

  it("leaves out the protein columns when no transcript has a protein", () => {
    // 3D7's tRNA gene PF3D7_0203500, whose transcript has no ID.
    const section = renderSection({
      transcripts: [
        {
          gff3RowId: "rna-PF3D7_0203500",
          location: GENE.location,
          proteinAccession: null,
          proteinPieces: [],
          proteinProduct: null,
          transcriptId: null,
          transcriptProduct: null,
        },
      ],
    });
    expect(getTable(section)).toStrictEqual([TRANSCRIPT_COLUMNS, ["—", "—"]]);
    expect(within(section).queryByText(/NCBI's file/)).not.toBeInTheDocument();
  });

  it("lists only the protein, and says so, when there is no transcript", () => {
    // P. vivax P01's Pvs230.
    const section = renderSection({
      codingSequences: [
        {
          gff3RowId: "cds-VUZ93809.1",
          proteinAccession: "VUZ93809.1",
          proteinPieces: [],
          proteinProduct: "6-cysteine protein P230, putative",
        },
      ],
      transcripts: [],
    });
    expect(getTable(section)).toStrictEqual([
      PROTEIN_COLUMNS,
      ["VUZ93809.1", "6-cysteine protein P230, putative"],
    ]);
    expect(within(section).getByText(NO_TRANSCRIPT)).toBeInTheDocument();
  });

  it("lists each of a gene's proteins, but not a coding sequence that names none", () => {
    const section = renderSection({
      codingSequences: [
        // Human metapneumovirus's M2.
        {
          gff3RowId: "cds-YP_009513269.1",
          proteinAccession: "YP_009513269.1",
          proteinPieces: [],
          proteinProduct: "matrix protein 2-1",
        },
        {
          gff3RowId: "cds-YP_009513270.1",
          proteinAccession: "YP_009513270.1",
          proteinPieces: [],
          proteinProduct: "matrix protein 2-2",
        },
        // Made up.
        {
          gff3RowId: "cds-none",
          proteinAccession: null,
          proteinPieces: [],
          proteinProduct: null,
        },
      ],
      transcripts: [],
    });
    expect(getTable(section)).toStrictEqual([
      PROTEIN_COLUMNS,
      ["YP_009513269.1", "matrix protein 2-1"],
      ["YP_009513270.1", "matrix protein 2-2"],
    ]);
  });

  it("shows a dash for a protein's missing accession or product", () => {
    const section = renderSection({
      codingSequences: [
        // P. vivax P01's pseudogene PVP01_1201100.
        {
          gff3RowId: "cds-PVP01_1201100",
          proteinAccession: null,
          proteinPieces: [],
          proteinProduct: "PIR protein, pseudogene",
        },
        // Made up.
        {
          gff3RowId: "cds-A.1",
          proteinAccession: "A.1",
          proteinPieces: [],
          proteinProduct: null,
        },
      ],
      transcripts: [],
    });
    expect(getTable(section)).toStrictEqual([
      PROTEIN_COLUMNS,
      ["—", "PIR protein, pseudogene"],
      ["A.1", "—"],
    ]);
  });

  it.each([
    [
      "its coding sequence names no protein",
      // P. vivax P01's pseudogene PVP01_0005470.
      [
        {
          gff3RowId: "cds-PVP01_0005470",
          proteinAccession: null,
          proteinPieces: [],
          proteinProduct: null,
        },
      ],
    ],
    // As for P01's centromere PVP01_CEN02.
    ["it has no coding sequence", []],
  ])(
    "says no transcript or protein is listed, with no table, when a gene has no transcript and %s",
    (_, codingSequences) => {
      const section = renderSection({ codingSequences, transcripts: [] });
      expect(within(section).getByText(NO_PROTEIN)).toBeInTheDocument();
      expect(within(section).queryByRole("table")).not.toBeInTheDocument();
    }
  );

  it("adds NCBI's note when a gene with nothing listed has a frameshift", () => {
    // Cryptosporidium andersoni's cand_004980.
    const section = renderSection({
      frameshiftNote: "nonfunctional due to frameshift",
      transcripts: [],
    });
    expect(
      within(section).getByText(
        `${NO_PROTEIN} NCBI's note on the gene: “nonfunctional due to frameshift”.`
      )
    ).toBeInTheDocument();
  });

  it.each([
    ["transcript", {}],
    [
      "protein",
      {
        codingSequences: [CODING_SEQUENCE],
        transcripts: [],
      },
    ],
  ])("leaves NCBI's note out when a %s is listed", (_, gene) => {
    // Made up: the API gives such a gene no note.
    const section = renderSection({ ...gene, frameshiftNote: "frameshift" });
    expect(within(section).queryByText(/frameshift/)).not.toBeInTheDocument();
  });
});

describe("GeneDetailView's protein pieces", () => {
  const SEVERAL =
    "This gene makes more than one long protein that is cut into pieces. NCBI lists the pieces of each one separately, so the same piece can appear more than once, with a different accession.";
  const COLUMNS = ["Piece", "Product", "NCBI's note"];

  /**
   * A piece of a protein, as the gene API returns it.
   * @param piece - Its accession, product and note.
   * @returns The piece.
   */
  function makePiece(
    piece: Pick<GeneProteinPiece, "note" | "product" | "proteinAccession">
  ): GeneProteinPiece {
    return {
      gff3RowId: `id-${piece.proteinAccession ?? piece.product}`,
      location: GENE.location,
      ...piece,
    };
  }

  // SARS-CoV-2's ORF1ab: its two proteins, with two and one of their pieces.
  const LONGER: GeneCodingSequence = {
    gff3RowId: "cds-YP_009724389.1",
    proteinAccession: "YP_009724389.1",
    proteinPieces: [
      makePiece({
        note: "nsp1; produced by both pp1a and pp1ab",
        product: "leader protein",
        proteinAccession: "YP_009725297.1",
      }),
      makePiece({
        note: null,
        product: "nsp2",
        proteinAccession: "YP_009725298.1",
      }),
    ],
    proteinProduct: "ORF1ab polyprotein",
  };
  const SHORTER: GeneCodingSequence = {
    gff3RowId: "cds-YP_009725295.1",
    proteinAccession: "YP_009725295.1",
    proteinPieces: [
      makePiece({
        note: "nsp1; produced by both pp1a and pp1ab",
        product: "leader protein",
        proteinAccession: "YP_009742608.1",
      }),
    ],
    proteinProduct: "ORF1a polyprotein",
  };

  /**
   * The section that lists the gene's proteins, and their pieces.
   * @returns The section.
   */
  function getProteinsSection(): HTMLElement {
    return screen.getByRole("region", { name: "Proteins and transcripts" });
  }

  /**
   * The text of each cell of a protein's table of pieces, header first.
   * @param name - The list's heading.
   * @returns The rows.
   */
  function getPieces(name: string): (string | null)[][] {
    return within(screen.getByRole("region", { name }))
      .getAllByRole("row")
      .map((row) => Array.from(row.children, (cell) => cell.textContent));
  }

  it("lists each protein's pieces under it, and says why a piece can repeat", () => {
    renderGene({
      ...GENE,
      codingSequences: [LONGER, SHORTER],
      transcripts: [],
    });
    expect(
      getPieces("Pieces of YP_009724389.1 (ORF1ab polyprotein)")
    ).toStrictEqual([
      COLUMNS,
      [
        "YP_009725297.1",
        "leader protein",
        "nsp1; produced by both pp1a and pp1ab",
      ],
      ["YP_009725298.1", "nsp2", "—"],
    ]);
    expect(
      getPieces("Pieces of YP_009725295.1 (ORF1a polyprotein)")
    ).toStrictEqual([
      COLUMNS,
      [
        "YP_009742608.1",
        "leader protein",
        "nsp1; produced by both pp1a and pp1ab",
      ],
    ]);
    expect(screen.getByText(SEVERAL)).toBeInTheDocument();
  });

  it("leaves out the sentence on repeated pieces when one protein has pieces", () => {
    renderGene({
      ...GENE,
      codingSequences: [LONGER, { ...SHORTER, proteinPieces: [] }],
      transcripts: [],
    });
    expect(
      screen.getByRole("region", {
        name: "Pieces of YP_009724389.1 (ORF1ab polyprotein)",
      })
    ).toBeInTheDocument();
    expect(screen.queryByText(SEVERAL)).not.toBeInTheDocument();
    expect(
      within(getProteinsSection()).getAllByRole("heading", { level: 3 })
    ).toHaveLength(1);
  });

  it("shows a dash for a piece's missing accession", () => {
    // As Dengue virus strain 814669's membrane proprotein prM.
    const piece = makePiece({
      note: null,
      product: "membrane proprotein prM",
      proteinAccession: null,
    });
    renderGene({
      ...GENE,
      codingSequences: [{ ...LONGER, proteinPieces: [piece] }],
      transcripts: [],
    });
    expect(
      getPieces("Pieces of YP_009724389.1 (ORF1ab polyprotein)")
    ).toStrictEqual([COLUMNS, ["—", "membrane proprotein prM", "—"]]);
  });

  it("lists the pieces of a transcript's protein", () => {
    // Made up, after feline calicivirus, whose polyprotein's CDS is under an mRNA.
    const piece = makePiece({
      note: null,
      product: "a piece",
      proteinAccession: "P.1",
    });
    const [transcript] = GENE.transcripts;
    renderGene({
      ...GENE,
      transcripts: [{ ...transcript, proteinPieces: [piece] }],
    });
    expect(
      getPieces("Pieces of XP_001348015.1 (apical membrane antigen 1)")
    ).toStrictEqual([COLUMNS, ["P.1", "a piece", "—"]]);
  });

  it("shows nothing about pieces for a gene with none", () => {
    renderGene(GENE);
    expect(
      within(getProteinsSection()).queryByRole("heading", { level: 3 })
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/Pieces of/)).not.toBeInTheDocument();
    expect(screen.queryByText(SEVERAL)).not.toBeInTheDocument();
  });
});

describe("GeneDetailView's BioNym summary", () => {
  beforeEach(() => {
    window.location.hash = "";
  });

  /**
   * The summary, found by its heading.
   * @returns The summary.
   */
  function getSummary(): HTMLElement {
    return screen.getByRole("region", { name: "Summary by BioNym" });
  }

  /**
   * The summary, if the page shows one.
   * @returns The summary, or null.
   */
  function querySummary(): HTMLElement | null {
    return screen.queryByRole("region", { name: "Summary by BioNym" });
  }

  /**
   * Renders the gene page with BIONYM's claims and the given summary.
   * @param summary - BioNym's summary of the gene.
   */
  function renderSummary(summary: BionymClaims["summary"]): void {
    renderGene(GENE, { ...BIONYM, summary });
  }

  it("isn't shown for a gene with no graph", () => {
    renderGene(GENE);
    expect(querySummary()).not.toBeInTheDocument();
  });

  it("isn't shown when the graph has no summary", () => {
    renderSummary([]);
    expect(querySummary()).not.toBeInTheDocument();
    // The rest of BioNym's evidence still shows.
    expect(
      screen.getByRole("region", { name: "Evidence gathered by BioNym" })
    ).toBeInTheDocument();
  });

  it("labels the statements as BioNym's judgments, with its date and link", () => {
    renderGene(GENE, BIONYM);
    const summary = getSummary();
    expect(summary).toHaveTextContent(
      /A language model wrote these statements/
    );
    expect(summary).toHaveTextContent(/not facts about the gene/);
    expect(summary).toHaveTextContent(/November 02, 2026/);
    expect(
      within(summary).getByRole("link", { name: "BioNym" })
    ).toHaveAttribute("href", "https://github.com/d-callan/bionym");
  });

  it("shows statements at or above 0.8, in BioNym's order, with their confidence", () => {
    renderGene(GENE, BIONYM);
    expect(
      within(getSummary())
        .getAllByRole("listitem")
        .map((item) => item.textContent)
    ).toStrictEqual([
      "Statement 1 (confidence 0.85)",
      "Statement 3 (confidence 0.90)",
      "Statement 5 (confidence 0.80)",
    ]);
  });

  it("counts the statements not shown, and links to the BioNym section", () => {
    renderGene(GENE, BIONYM);
    const summary = getSummary();
    expect(summary).toHaveTextContent(
      "2 statements scored below 0.8 aren't shown."
    );
    expect(
      within(summary).getByRole("link", {
        name: "See the evidence BioNym gathered",
      })
    ).toHaveAttribute("href", "#bionym");
    expect(
      screen.getByRole("region", { name: "Evidence gathered by BioNym" })
    ).toHaveAttribute("id", "bionym");
  });

  it("counts a single statement not shown", () => {
    renderSummary([
      { confidence: 0.9, text: "Statement 1" },
      { confidence: 0.5, text: "Statement 2" },
    ]);
    expect(getSummary()).toHaveTextContent(
      "1 statement scored below 0.8 isn't shown."
    );
  });

  it("leaves out the count, but still links to the evidence, when every statement is shown", () => {
    renderSummary([{ confidence: 0.9, text: "Statement 1" }]);
    expect(getSummary()).not.toHaveTextContent(/shown\./);
    expect(
      within(getSummary()).getByRole("link", {
        name: "See the evidence BioNym gathered",
      })
    ).toHaveAttribute("href", "#bionym");
  });

  it("shows no empty list when every statement is below 0.8", () => {
    renderSummary([{ confidence: 0.5, text: "Statement 1" }]);
    expect(within(getSummary()).queryByRole("list")).not.toBeInTheDocument();
    expect(getSummary()).toHaveTextContent(
      "1 statement scored below 0.8 isn't shown."
    );
  });

  it("shows the BioNym section's Claims tab at the summary link's hash", async () => {
    renderGene(GENE, BIONYM);
    const section = screen.getByRole("region", {
      name: "Evidence gathered by BioNym",
    });
    await setHash("graph");
    expect(within(section).getByRole("tab", { name: "Graph" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    await setHash("bionym");
    expect(
      within(section).getByRole("tab", { name: "Claims" })
    ).toHaveAttribute("aria-selected", "true");
  });
});

describe("GeneDetailView's BioNym section", () => {
  beforeEach(() => {
    window.location.hash = "";
    mockNavigations.length = 0;
  });

  /**
   * Select one of the section's tabs, as a reader would.
   * @param name - The tab's label.
   */
  function selectTab(name: string): void {
    act(() => {
      fireEvent.click(within(getSection()).getByRole("tab", { name }));
    });
  }

  /**
   * The section, found by its heading.
   * @returns The section.
   */
  function getSection(): HTMLElement {
    return screen.getByRole("region", { name: "Evidence gathered by BioNym" });
  }

  /**
   * The titles of the sources shown, in order.
   * @returns The titles.
   */
  function sourceTitles(): string[] {
    return within(getSection())
      .getAllByRole("heading", { level: 3 })
      .map((heading) => heading.textContent ?? "");
  }

  /**
   * Move the minimum-confidence slider.
   * @param value - The value to move it to.
   */
  function setMinConfidence(value: number): void {
    fireEvent.change(
      within(getSection()).getByRole("slider", { name: "Minimum confidence" }),
      { target: { value } }
    );
  }

  it("isn't shown for a gene with no graph", () => {
    renderGene(GENE);
    expect(
      screen.queryByRole("region", { name: "Evidence gathered by BioNym" })
    ).not.toBeInTheDocument();
  });

  it("labels the claims as BioNym's scored judgments and links to BioNym", () => {
    renderGene(GENE, BIONYM);
    const section = getSection();
    expect(section).toHaveTextContent(
      /drawn from papers and datasets by a language model/
    );
    expect(section).toHaveTextContent(/November 02, 2026/);
    expect(
      within(section).getByRole("link", { name: "BioNym" })
    ).toHaveAttribute("href", "https://github.com/d-callan/bionym");
  });

  it("shows claims at or above 0.8, by source, each with its confidence", () => {
    renderGene(GENE, BIONYM);
    const section = getSection();
    expect(section).toHaveTextContent("3 of 4 claims");
    // The source with more claims shown comes first.
    expect(sourceTitles()).toStrictEqual(["B dataset", "A paper"]);
    expect(section).toHaveTextContent("Claim B1 (confidence 0.99)");
    // The quote is in a tooltip, not on the page.
    expect(section).not.toHaveTextContent("Quote B1.");
    expect(within(section).queryByText("Claim A2")).not.toBeInTheDocument();
    expect(
      within(section).getByRole("link", { name: "A paper" })
    ).toHaveAttribute("href", "https://pubmed.ncbi.nlm.nih.gov/1/");
    // A source with no https: link is shown as text.
    expect(
      within(section).queryByRole("link", { name: "B dataset" })
    ).not.toBeInTheDocument();
  });

  it("hides claims below the slider's value and updates the count", () => {
    renderGene(GENE, BIONYM);
    setMinConfidence(0.95);
    expect(getSection()).toHaveTextContent("1 of 4 claims");
    expect(sourceTitles()).toStrictEqual(["B dataset"]);
    setMinConfidence(0);
    expect(getSection()).toHaveTextContent("4 of 4 claims");
    // Tied on claims shown, the sources are in title order.
    expect(sourceTitles()).toStrictEqual(["A paper", "B dataset"]);
    expect(within(getSection()).getByText("Claim A2")).toBeInTheDocument();
  });

  it("keeps a claim at the slider's value after arrow-key steps", () => {
    renderGene(GENE, BIONYM);
    const slider = within(getSection()).getByRole("slider", {
      name: "Minimum confidence",
    });
    // Five steps of 0.01 from 0.8 sum to 0.8500000000000001 in floating point,
    // which would hide claim A1 at 0.85.
    for (let i = 0; i < 5; i++)
      fireEvent.keyDown(slider, { key: "ArrowRight" });
    expect(slider).toHaveAttribute("aria-valuenow", "0.85");
    expect(getSection()).toHaveTextContent("3 of 4 claims");
  });

  it("shows a claim's quote in a tooltip on hover", async () => {
    renderGene(GENE, BIONYM);
    fireEvent.mouseOver(within(getSection()).getByText("Claim B1"));
    expect(await screen.findByRole("tooltip")).toHaveTextContent("Quote B1.");
  });

  it("opens on the Claims tab, with the graph not yet loaded", () => {
    renderGene(GENE, BIONYM);
    expect(
      within(getSection()).getByRole("tab", { name: "Claims" })
    ).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByTestId("graph-panel")).not.toBeInTheDocument();
  });

  it("shows the graph on the Graph tab, and navigates to its URL hash", async () => {
    renderGene(GENE, BIONYM);
    selectTab("Graph");
    expect(navigationUrls()).toStrictEqual(["#graph"]);
    await navigate();
    expect(await screen.findByTestId("graph-panel")).toHaveTextContent(
      `Graph of ${GENE.geneUid}`
    );
    expect(screen.queryByText("Claim B1")).not.toBeInTheDocument();
    selectTab("Claims");
    expect(navigationUrls()).toStrictEqual(["#claims"]);
    await navigate();
    expect(await screen.findByText("Claim B1")).toBeInTheDocument();
  });

  it("shows a chosen tab before the URL hash changes", async () => {
    renderGene(GENE, BIONYM);
    selectTab("Graph");
    expect(window.location.hash).toBe("");
    expect(
      within(getSection()).getByRole("tab", { name: "Graph" })
    ).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByTestId("graph-panel")).toBeVisible();
  });

  it("keeps the graph on the page, hidden, while the Claims tab shows", async () => {
    renderGene(GENE, BIONYM);
    selectTab("Graph");
    await navigate();
    const graph = await screen.findByTestId("graph-panel");
    selectTab("Claims");
    await navigate();
    expect(await screen.findByText("Claim B1")).toBeVisible();
    // The same element, not a new one: the explorer's state lives in it.
    expect(screen.getByTestId("graph-panel")).toBe(graph);
    expect(graph).not.toBeVisible();
    selectTab("Graph");
    await navigate();
    expect(screen.getByTestId("graph-panel")).toBe(graph);
    expect(graph).toBeVisible();
  });

  it("keeps a second tab click made before the first navigation", async () => {
    window.location.hash = "#graph";
    renderGene(GENE, BIONYM);
    selectTab("Claims");
    selectTab("Graph");
    const graphTab = within(getSection()).getByRole("tab", { name: "Graph" });
    expect(graphTab).toHaveAttribute("aria-selected", "true");
    // The first navigation lands, then the second: the Graph tab stays shown.
    const first = mockNavigations.shift() as { done: () => void; url: string };
    await setHash(first.url);
    await act(async () => first.done());
    expect(graphTab).toHaveAttribute("aria-selected", "true");
    await navigate();
    expect(graphTab).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByTestId("graph-panel")).toBeVisible();
  });

  it("follows the URL hash when it changes, as on the back button", async () => {
    renderGene(GENE, BIONYM);
    window.location.hash = "#graph";
    expect(await screen.findByTestId("graph-panel")).toBeInTheDocument();
  });

  it("opens on the Graph tab for a #graph link", async () => {
    window.location.hash = "#graph";
    renderGene(GENE, BIONYM);
    expect(
      within(getSection()).getByRole("tab", { name: "Graph" })
    ).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByTestId("graph-panel")).toBeInTheDocument();
  });

  it("shares one minimum confidence between the tabs", async () => {
    renderGene(GENE, BIONYM);
    setMinConfidence(0.95);
    selectTab("Graph");
    await navigate();
    expect(await screen.findByTestId("graph-panel")).toHaveTextContent(
      "at 0.95"
    );
  });
});
