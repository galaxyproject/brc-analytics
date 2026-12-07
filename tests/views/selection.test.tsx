import { Selection } from "@brc/views/EntityView/assembly/components/Selection/selection";
import { useFeatureFlag } from "@databiosphere/findable-ui/lib/hooks/useFeatureFlag/useFeatureFlag";
import { ThemeProvider as EmotionThemeProvider } from "@emotion/react";
import { createTheme, ThemeProvider } from "@mui/material";
import {
  useAssemblySelection,
  useGeneSelectionQuery,
} from "@repo/shared/hooks/useGeneSelection";
import {
  type AssemblySelectionResponse,
  type HyphaeonSelectionReport,
} from "@repo/shared/services/genes/selectionTypes";
import "@testing-library/jest-dom";
import { render, screen } from "@testing-library/react";

jest.mock(
  "@databiosphere/findable-ui/lib/hooks/useFeatureFlag/useFeatureFlag",
  () => ({
    useFeatureFlag: jest.fn(),
  })
);

jest.mock("@repo/shared/hooks/useGeneSelection", () => ({
  useAssemblySelection: jest.fn(),
  useGeneSelectionQuery: jest.fn(),
}));

const mockUseFeatureFlag = useFeatureFlag as jest.MockedFunction<
  typeof useFeatureFlag
>;
const mockUseAssemblySelection = useAssemblySelection as jest.MockedFunction<
  typeof useAssemblySelection
>;
const mockUseGeneSelectionQuery = useGeneSelectionQuery as jest.MockedFunction<
  typeof useGeneSelectionQuery
>;

const theme = createTheme();

const SUMMARY: AssemblySelectionResponse = {
  accession: "GCA_900093555.2",
  genes: [
    {
      assembly: "GCA_900093555.2",
      bundleId: "hyphaeon-selection-v1-GCA_900093555.2-abcdef123456-12345678",
      downloads: {
        reportCsv: "/api/v1/assets/files/bundles/b1/hyphaeon-meme.csv",
        reportJson: "/api/v1/assets/files/bundles/b1/hyphaeon-meme.json",
        roCrate: "/api/v1/assets/files/bundles/b1/ro-crate.zip",
      },
      geneUid: "11111111-2222-5333-8444-555555555555",
      locusTag: "PVP01_0104700",
      producerVersion: 1,
      properties: { max_lrt: 3.3191, outcome: "suggestive" },
      publishedAt: "2026-12-07T21:00:00Z",
    },
  ],
};

const REPORT: HyphaeonSelectionReport = {
  artifactsMasked: [],
  assembly: "GCA_900093555.2",
  attributionEnabled: true,
  attributions: {},
  bundleId: "hyphaeon-selection-v1-GCA_900093555.2-abcdef123456-12345678",
  codonCount: 100,
  downloads: SUMMARY.genes[0].downloads,
  filterEnabled: true,
  geneUid: SUMMARY.genes[0].geneUid,
  locusTag: "PVP01_0104700",
  producerVersion: 1,
  properties: { max_lrt: 3.3191, outcome: "suggestive" },
  publishedAt: "2026-12-07T21:00:00Z",
  runtimeSec: 0.25,
  sites: [
    {
      hyphaeonLrt: 3.3191,
      isInvariable: false,
      pValue: 0.09,
      qValue: 0.67,
      site: 42,
    },
  ],
  taxaCount: 8,
};

function renderSelection(): void {
  render(
    <ThemeProvider theme={theme}>
      <EmotionThemeProvider theme={theme}>
        <Selection accession="GCA_900093555.2" />
      </EmotionThemeProvider>
    </ThemeProvider>
  );
}

describe("Assembly Selection section", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("renders nothing when the demo flag is off", () => {
    mockUseFeatureFlag.mockReturnValue(false);
    mockUseAssemblySelection.mockReturnValue(null);
    mockUseGeneSelectionQuery.mockReturnValue({ report: null, status: "idle" });
    const { container } = render(
      <ThemeProvider theme={theme}>
        <EmotionThemeProvider theme={theme}>
          <Selection accession="GCA_900093555.2" />
        </EmotionThemeProvider>
      </ThemeProvider>
    );
    expect(container).toBeEmptyDOMElement();
    expect(mockUseAssemblySelection).toHaveBeenCalledWith(undefined);
  });

  it("renders nothing when the assembly has no published selection genes", () => {
    mockUseFeatureFlag.mockReturnValue(true);
    mockUseAssemblySelection.mockReturnValue({
      accession: "GCA_900093555.2",
      genes: [],
    });
    mockUseGeneSelectionQuery.mockReturnValue({ report: null, status: "idle" });
    const { container } = render(
      <ThemeProvider theme={theme}>
        <EmotionThemeProvider theme={theme}>
          <Selection accession="GCA_900093555.2" />
        </EmotionThemeProvider>
      </ThemeProvider>
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("renders the gene picker and HyphAeon report when enabled with bundles", () => {
    mockUseFeatureFlag.mockReturnValue(true);
    mockUseAssemblySelection.mockReturnValue(SUMMARY);
    mockUseGeneSelectionQuery.mockReturnValue({
      report: REPORT,
      status: "ready",
    });
    renderSelection();
    expect(
      screen.getByRole("heading", { name: "Selection analysis (HyphAeon)" })
    ).toBeInTheDocument();
    expect(screen.getByText("Suggestive site signal")).toBeInTheDocument();
    expect(
      screen.getByRole("group", {
        name: /HyphAeon MEME site selection plot for PVP01_0104700/,
      })
    ).toBeInTheDocument();
  });

  it("shows an unavailable message rather than hanging on loading on 503", () => {
    mockUseFeatureFlag.mockReturnValue(true);
    mockUseAssemblySelection.mockReturnValue(SUMMARY);
    mockUseGeneSelectionQuery.mockReturnValue({
      report: null,
      status: "unavailable",
    });
    renderSelection();
    expect(
      screen.getByText(/PVP01_0104700 is unavailable right now/)
    ).toBeInTheDocument();
  });
});
