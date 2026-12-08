import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { replaceParameters } from "@databiosphere/findable-ui/lib/utils/replaceParameters";
import {
  Chip,
  Link as MuiLink,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
} from "@mui/material";
import { sanitizeEntityId } from "@repo/shared/apis/utils";
import { ROUTES } from "@repo/shared/routes/constants";
import {
  type HyphaeonSelectionReport,
  type HyphaeonSite,
  type HyphaeonSiteAttribution,
  type OrthogroupMemberGene,
} from "@repo/shared/services/genes/selectionTypes";
import { formatDate } from "@repo/shared/utils/date-fns/utils";
import { parseISO } from "date-fns";
import Link from "next/link";
import { type JSX, useMemo, useState } from "react";
import { SelectionPlot } from "./components/SelectionPlot/selectionPlot";
import {
  CaveatNote,
  DetailCard,
  MetricCard,
  ReportStack,
  SummaryGrid,
} from "./hyphaeonSelectionReport.styles";
import {
  type PlotMetric,
  defaultSelectedSite,
  formatFlagLabel,
  formatLrt,
  formatOutcomeLabel,
  formatPValue,
  numericProperty,
  resolveDownloadUrl,
  siteAttribution,
  topCandidateSites,
} from "./utils";

export interface HyphaeonSelectionReportProps {
  report: HyphaeonSelectionReport;
}

function outcomeChipColor(outcome: unknown): "default" | "error" | "warning" {
  if (outcome === "selected") return "error";
  if (outcome === "suggestive") return "warning";
  return "default";
}

function attributionSummaryText(
  site: HyphaeonSite,
  attr: HyphaeonSiteAttribution | null
): string {
  if (!attr) return "--";
  const driver = attr.drivingSpecies[0];
  if (driver) {
    return `${driver.taxon} (${driver.consensusAa}${site.site}${driver.observedAa}, ${driver.pctSignalExplained.toFixed(0)}%)`;
  }
  return attr.whenSelectionOccurred?.evolutionaryEpoch ?? "Attributed";
}

function memberGeneHref(member: OrthogroupMemberGene): string {
  if (member.inGeneCatalog && member.geneUid) {
    return `${ROUTES.GENE_DETAIL}?uid=${encodeURIComponent(member.geneUid)}`;
  }
  return replaceParameters(ROUTES.GENOME, {
    entityId: sanitizeEntityId(member.assembly),
  });
}

/**
 * Interactive HyphAeon MEME site-level episodic selection report: summary
 * metrics, interactive codon Manhattan/LRT plot, mechanistic driver-taxon
 * attribution card, top candidate sites table, and RO-Crate / data downloads.
 * @param props - Component props.
 * @param props.report - Published HyphAeon selection report.
 * @returns The report view.
 */
export const HyphaeonSelectionReportView = ({
  report,
}: HyphaeonSelectionReportProps): JSX.Element => {
  const [metric, setMetric] = useState<PlotMetric>("lrt");
  const [selection, setSelection] = useState<{
    bundleId: string;
    site: number;
  } | null>(null);

  const selectedSite =
    selection?.bundleId === report.bundleId
      ? selection.site
      : defaultSelectedSite(report);
  const handleSelectSite = (site: number): void =>
    setSelection({ bundleId: report.bundleId, site });

  const candidates = useMemo(() => topCandidateSites(report, 10), [report]);
  const activeSite = useMemo(
    () =>
      selectedSite !== null
        ? (report.sites.find((s) => s.site === selectedSite) ?? null)
        : null,
    [report.sites, selectedSite]
  );
  const activeAttribution =
    activeSite !== null ? siteAttribution(report, activeSite.site) : null;

  const variableSites = numericProperty(
    report,
    "variable_sites",
    report.sites.filter((s) => !s.isInvariable).length
  );
  const sitesP005 = numericProperty(
    report,
    "sites_p_lt_005",
    report.sites.filter((s) => s.pValue <= 0.05).length
  );
  const maxLrt = numericProperty(
    report,
    "max_lrt",
    report.sites.reduce((acc, s) => Math.max(acc, s.hyphaeonLrt), 0)
  );
  const attributedCount = Object.keys(report.attributions).length;
  const outcome = report.properties.outcome;
  const flags = Array.isArray(report.properties.flags)
    ? report.properties.flags.filter((f): f is string => typeof f === "string")
    : [];

  const outcomeColor = outcomeChipColor(outcome);
  const panelLabel = report.panelTitle || report.panelId || null;
  const memberGenes = report.memberGenes ?? [];
  const hasOrthogroupContext = Boolean(
    panelLabel || report.orthogroupId || report.orthogroupClass
  );

  return (
    <ReportStack>
      <Stack
        alignItems="center"
        direction="row"
        flexWrap="wrap"
        justifyContent="space-between"
        spacing={1}
        useFlexGap
      >
        <Stack
          alignItems="center"
          direction="row"
          flexWrap="wrap"
          spacing={1}
          useFlexGap
        >
          <Chip
            color={outcomeColor}
            label={formatOutcomeLabel(outcome)}
            size="small"
          />
          {hasOrthogroupContext && (
            <>
              {panelLabel && (
                <Chip label={panelLabel} size="small" variant="outlined" />
              )}
              {report.orthogroupId && (
                <Chip
                  label={report.orthogroupId}
                  size="small"
                  variant="outlined"
                />
              )}
              {report.orthogroupClass && (
                <Chip
                  label={report.orthogroupClass}
                  size="small"
                  variant="outlined"
                />
              )}
            </>
          )}
          {flags.map((flag) => (
            <Chip
              key={flag}
              label={formatFlagLabel(flag)}
              size="small"
              variant="outlined"
            />
          ))}
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
          >
            HyphAeon MEME v{report.producerVersion} &middot;{" "}
            {formatDate(parseISO(report.publishedAt))}
            {report.runtimeSec !== null &&
              ` · ${report.runtimeSec.toFixed(2)}s inference`}
          </Typography>
        </Stack>

        <ToggleButtonGroup
          aria-label="Selection plot y-axis metric"
          exclusive
          onChange={(_event, next: PlotMetric | null): void => {
            if (next) setMetric(next);
          }}
          size="small"
          value={metric}
        >
          <ToggleButton value="lrt">LRT</ToggleButton>
          <ToggleButton value="negLog10P">-log10(p)</ToggleButton>
        </ToggleButtonGroup>
      </Stack>

      <CaveatNote role="note">
        <Typography
          color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
          variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
        >
          Tree-free HyphAeon MEME v0: site-level episodic selection only -- no
          gene-level test or recombination correction.
        </Typography>
      </CaveatNote>

      <SummaryGrid>
        <MetricCard>
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
          >
            Aligned taxa
          </Typography>
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_LARGE_500}>
            {report.taxaCount}
          </Typography>
        </MetricCard>
        <MetricCard>
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
          >
            Codons evaluated
          </Typography>
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_LARGE_500}>
            {report.codonCount.toLocaleString()}
          </Typography>
        </MetricCard>
        <MetricCard>
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
          >
            Variable codons
          </Typography>
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_LARGE_500}>
            {variableSites.toLocaleString()}
          </Typography>
        </MetricCard>
        <MetricCard>
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
          >
            Sites (p &le; 0.05)
          </Typography>
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_LARGE_500}>
            {sitesP005}
          </Typography>
        </MetricCard>
        <MetricCard>
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
          >
            Max LRT
          </Typography>
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_LARGE_500}>
            {formatLrt(maxLrt)}
          </Typography>
        </MetricCard>
        <MetricCard>
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
          >
            Attributed sites
          </Typography>
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_LARGE_500}>
            {attributedCount}
          </Typography>
        </MetricCard>
      </SummaryGrid>

      <SelectionPlot
        metric={metric}
        onSelectSite={handleSelectSite}
        report={report}
        selectedSite={selectedSite}
      />

      {activeSite && (
        <DetailCard aria-label="Selected codon site details">
          <Stack
            alignItems="baseline"
            direction="row"
            flexWrap="wrap"
            spacing={2}
            useFlexGap
          >
            <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_500}>
              Codon {activeSite.site}
            </Typography>
            <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}>
              LRT {formatLrt(activeSite.hyphaeonLrt)} &middot; p ={" "}
              {formatPValue(activeSite.pValue)} &middot; q ={" "}
              {formatPValue(activeSite.qValue)}
            </Typography>
          </Stack>

          {activeAttribution ? (
            <Stack spacing={1}>
              <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}>
                Consensus {activeAttribution.consensusAa} (
                {activeAttribution.consensusCodon}) &middot;{" "}
                {activeAttribution.numMutatedTaxa} mutated{" "}
                {activeAttribution.numMutatedTaxa === 1 ? "taxon" : "taxa"}
                {activeAttribution.whenSelectionOccurred &&
                  ` · ${activeAttribution.whenSelectionOccurred.evolutionaryEpoch} (${activeAttribution.whenSelectionOccurred.modeOfAdaptation})`}
              </Typography>
              {activeAttribution.drivingSpecies.length > 0 && (
                <TableContainer>
                  <Table size="small">
                    <TableHead>
                      <TableRow>
                        <TableCell>Driver taxon</TableCell>
                        <TableCell>Substitution</TableCell>
                        <TableCell align="right">Delta-LRT</TableCell>
                        <TableCell align="right">Signal explained</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {activeAttribution.drivingSpecies.map((sp) => (
                        <TableRow key={`${sp.taxon}-${sp.taxonIndex}`}>
                          <TableCell>{sp.taxon}</TableCell>
                          <TableCell>
                            {sp.consensusAa}
                            {activeAttribution.site1Indexed}
                            {sp.observedAa} ({sp.consensusCodon} &rarr;{" "}
                            {sp.observedCodon})
                          </TableCell>
                          <TableCell align="right">
                            {formatLrt(sp.deltaLrt)}
                          </TableCell>
                          <TableCell align="right">
                            {sp.pctSignalExplained.toFixed(1)}%
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </TableContainer>
              )}
            </Stack>
          ) : (
            <Typography
              color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
              variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
            >
              Click any ringed marker to inspect single-taxon counterfactual
              attribution (computed for candidate sites with LRT &ge; 2.0).
            </Typography>
          )}
        </DetailCard>
      )}

      {candidates.length > 0 && (
        <div>
          <Typography gutterBottom variant={TYPOGRAPHY_PROPS.VARIANT.BODY_500}>
            Top variable codons
          </Typography>
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>Codon</TableCell>
                  <TableCell align="right">LRT</TableCell>
                  <TableCell align="right">p-value</TableCell>
                  <TableCell align="right">q-value</TableCell>
                  <TableCell>Attribution</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {candidates.map((site) => {
                  const attr = siteAttribution(report, site.site);
                  return (
                    <TableRow
                      aria-selected={selectedSite === site.site}
                      hover
                      key={site.site}
                      onClick={(): void => handleSelectSite(site.site)}
                      onKeyDown={(event): void => {
                        if (event.key === "Enter" || event.key === " ") {
                          event.preventDefault();
                          handleSelectSite(site.site);
                        }
                      }}
                      selected={selectedSite === site.site}
                      style={{ cursor: "pointer" }}
                      tabIndex={0}
                    >
                      <TableCell>{site.site}</TableCell>
                      <TableCell align="right">
                        {formatLrt(site.hyphaeonLrt)}
                      </TableCell>
                      <TableCell align="right">
                        {formatPValue(site.pValue)}
                      </TableCell>
                      <TableCell align="right">
                        {formatPValue(site.qValue)}
                      </TableCell>
                      <TableCell>
                        {attributionSummaryText(site, attr)}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </TableContainer>
        </div>
      )}

      {memberGenes.length > 0 && (
        <DetailCard aria-label="Orthogroup member genes">
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_500}>
            Orthogroup members ({memberGenes.length})
          </Typography>
          <Stack direction="row" flexWrap="wrap" spacing={1.5} useFlexGap>
            {memberGenes.map((member) => {
              const label = member.taxon
                ? `${member.taxon} (${member.locusTag})`
                : `${member.locusTag} (${member.assembly})`;
              return (
                <MuiLink
                  component={Link}
                  href={memberGeneHref(member)}
                  key={`${member.assembly}:${member.locusTag}`}
                  variant="body2"
                >
                  {label}
                </MuiLink>
              );
            })}
          </Stack>
        </DetailCard>
      )}

      <Stack
        alignItems="center"
        direction="row"
        flexWrap="wrap"
        spacing={2}
        useFlexGap
      >
        <Typography
          color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
          variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
        >
          Downloads:
        </Typography>
        <MuiLink
          href={resolveDownloadUrl(report.downloads.reportJson)}
          rel="noopener noreferrer"
          target="_blank"
          variant="body2"
        >
          HyphAeon JSON
        </MuiLink>
        {report.downloads.reportCsv && (
          <MuiLink
            href={resolveDownloadUrl(report.downloads.reportCsv)}
            rel="noopener noreferrer"
            target="_blank"
            variant="body2"
          >
            Site table (CSV)
          </MuiLink>
        )}
        {report.downloads.msaFasta && (
          <MuiLink
            href={resolveDownloadUrl(report.downloads.msaFasta)}
            rel="noopener noreferrer"
            target="_blank"
            variant="body2"
          >
            Codon MSA (FASTA)
          </MuiLink>
        )}
        <MuiLink
          href={resolveDownloadUrl(report.downloads.roCrate)}
          rel="noopener noreferrer"
          target="_blank"
          variant="body2"
        >
          RO-Crate provenance
        </MuiLink>
        <MuiLink component={Link} href="/learn/primaeon" variant="body2">
          About HyphAeon &amp; PrimAeon
        </MuiLink>
      </Stack>
    </ReportStack>
  );
};
