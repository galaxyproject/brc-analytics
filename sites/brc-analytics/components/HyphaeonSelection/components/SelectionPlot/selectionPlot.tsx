import {
  LegendItem,
  LegendRow,
  LegendSwatch,
  PlotFrame,
  PlotSvg,
} from "@brc/components/HyphaeonSelection/hyphaeonSelectionReport.styles";
import {
  LRT_NOMINAL_005,
  LRT_SUGGESTIVE_010,
  NEG_LOG10_P_005,
  NEG_LOG10_P_010,
  type PlotMetric,
  SITE_TIER_COLOR,
  formatLrt,
  formatPValue,
  metricValue,
  siteTier,
} from "@brc/components/HyphaeonSelection/utils";
import {
  type HyphaeonSelectionReport,
  type HyphaeonSite,
} from "@repo/shared/services/genes/selectionTypes";
import { type JSX, useMemo } from "react";

interface SelectionPlotProps {
  metric: PlotMetric;
  onSelectSite: (site: number) => void;
  report: HyphaeonSelectionReport;
  selectedSite: number | null;
}

const WIDTH = 760;
const HEIGHT = 230;
const PAD_LEFT = 54;
const PAD_RIGHT = 18;
const PAD_TOP = 16;
const PAD_BOTTOM = 38;
const INNER_W = WIDTH - PAD_LEFT - PAD_RIGHT;
const INNER_H = HEIGHT - PAD_TOP - PAD_BOTTOM;

function markerRadius(isSelected: boolean, isAttributed: boolean): number {
  if (isSelected) return 6;
  if (isAttributed) return 5;
  return 3.75;
}

/**
 * Interactive codon-level Manhattan / LRT track for a HyphAeon MEME report.
 * Renders variable codon sites as clickable, focusable circles with reference
 * significance lines and outer rings on attributed sites.
 * @param props - Component props.
 * @param props.metric - Whether to plot HyphAeon LRT or -log10(p).
 * @param props.onSelectSite - Called when a reader selects a codon site.
 * @param props.report - Full HyphAeon MEME selection report.
 * @param props.selectedSite - Currently highlighted 1-based codon site.
 * @returns Interactive SVG plot frame.
 */
export const SelectionPlot = ({
  metric,
  onSelectSite,
  report,
  selectedSite,
}: SelectionPlotProps): JSX.Element => {
  const variableSites = useMemo(
    () => report.sites.filter((site) => !site.isInvariable),
    [report.sites]
  );

  const threshold005 = metric === "lrt" ? LRT_NOMINAL_005 : NEG_LOG10_P_005;
  const threshold010 = metric === "lrt" ? LRT_SUGGESTIVE_010 : NEG_LOG10_P_010;

  const yMax = useMemo(() => {
    let peak = threshold005 * 1.15;
    for (const site of variableSites) {
      const value = metricValue(site, metric);
      if (value > peak) peak = value;
    }
    return Math.ceil(peak * 1.1 * 10) / 10;
  }, [metric, threshold005, variableSites]);

  const xScale = (siteNum: number): number => {
    const denom = Math.max(1, report.codonCount - 1);
    return PAD_LEFT + ((siteNum - 1) / denom) * INNER_W;
  };
  const yScale = (val: number): number =>
    PAD_TOP + INNER_H - (Math.min(val, yMax) / yMax) * INNER_H;

  const yTicks = [0, yMax * 0.25, yMax * 0.5, yMax * 0.75, yMax];
  let xTicks: number[];
  if (report.codonCount <= 0) {
    xTicks = [];
  } else if (report.codonCount === 1) {
    xTicks = [1];
  } else {
    const xTickCount = Math.min(6, report.codonCount);
    xTicks = Array.from({ length: xTickCount }, (_, idx) =>
      Math.round(1 + (idx / (xTickCount - 1)) * (report.codonCount - 1))
    );
  }
  const xLabel =
    report.codonCount > 0
      ? `Codon position (1-${report.codonCount})`
      : "Codon position";

  const yLabel = metric === "lrt" ? "HyphAeon LRT" : "-log10(p)";
  const hasAttributions = Object.keys(report.attributions).length > 0;

  return (
    <PlotFrame>
      <PlotSvg
        aria-label={`HyphAeon MEME site selection plot for ${report.locusTag}`}
        role="group"
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
      >
        {/* Horizontal gridlines and y-axis ticks */}
        {yTicks.map((tick, idx) => {
          const y = yScale(tick);
          return (
            <g key={idx}>
              <line
                stroke="#e8edf2"
                strokeWidth={1}
                x1={PAD_LEFT}
                x2={WIDTH - PAD_RIGHT}
                y1={y}
                y2={y}
              />
              <text
                dominantBaseline="middle"
                fill="#5c6b7a"
                fontSize={11}
                textAnchor="end"
                x={PAD_LEFT - 8}
                y={y}
              >
                {tick.toFixed(1)}
              </text>
            </g>
          );
        })}

        {/* Significance threshold lines */}
        <line
          stroke="#e65100"
          strokeDasharray="5 4"
          strokeWidth={1.25}
          x1={PAD_LEFT}
          x2={WIDTH - PAD_RIGHT}
          y1={yScale(threshold005)}
          y2={yScale(threshold005)}
        />
        <text
          fill="#c44500"
          fontSize={10}
          textAnchor="end"
          x={WIDTH - PAD_RIGHT - 4}
          y={yScale(threshold005) - 4}
        >
          p = 0.05
        </text>
        <line
          stroke="#b7791f"
          strokeDasharray="2 4"
          strokeOpacity={0.7}
          strokeWidth={1}
          x1={PAD_LEFT}
          x2={WIDTH - PAD_RIGHT}
          y1={yScale(threshold010)}
          y2={yScale(threshold010)}
        />
        <text
          fill="#975a16"
          fontSize={10}
          textAnchor="end"
          x={WIDTH - PAD_RIGHT - 4}
          y={yScale(threshold010) - 4}
        >
          p = 0.10
        </text>

        {/* Axes */}
        <line
          stroke="#9aa7b4"
          strokeWidth={1}
          x1={PAD_LEFT}
          x2={PAD_LEFT}
          y1={PAD_TOP}
          y2={HEIGHT - PAD_BOTTOM}
        />
        <line
          stroke="#9aa7b4"
          strokeWidth={1}
          x1={PAD_LEFT}
          x2={WIDTH - PAD_RIGHT}
          y1={HEIGHT - PAD_BOTTOM}
          y2={HEIGHT - PAD_BOTTOM}
        />

        {/* X-axis ticks */}
        {xTicks.map((codon, idx) => {
          const x = xScale(codon);
          return (
            <g key={idx}>
              <line
                stroke="#9aa7b4"
                strokeWidth={1}
                x1={x}
                x2={x}
                y1={HEIGHT - PAD_BOTTOM}
                y2={HEIGHT - PAD_BOTTOM + 4}
              />
              <text
                fill="#5c6b7a"
                fontSize={11}
                textAnchor="middle"
                x={x}
                y={HEIGHT - PAD_BOTTOM + 16}
              >
                {codon}
              </text>
            </g>
          );
        })}

        {/* Axis labels */}
        <text
          fill="#37474f"
          fontSize={11}
          fontWeight={500}
          textAnchor="middle"
          x={PAD_LEFT + INNER_W / 2}
          y={HEIGHT - 4}
        >
          {xLabel}
        </text>
        <text
          fill="#37474f"
          fontSize={11}
          fontWeight={500}
          textAnchor="middle"
          transform={`rotate(-90 14 ${PAD_TOP + INNER_H / 2})`}
          x={14}
          y={PAD_TOP + INNER_H / 2}
        >
          {yLabel}
        </text>

        {/* Variable codon site markers */}
        {variableSites.map((site: HyphaeonSite) => {
          const cx = xScale(site.site);
          const cy = yScale(metricValue(site, metric));
          const tier = siteTier(site);
          const isAttributed = Boolean(report.attributions[String(site.site)]);
          const isSelected = selectedSite === site.site;
          const radius = markerRadius(isSelected, isAttributed);
          return (
            <g
              aria-label={`Codon ${site.site}: LRT ${formatLrt(site.hyphaeonLrt)}, p ${formatPValue(site.pValue)}`}
              key={site.site}
              onClick={(): void => onSelectSite(site.site)}
              onKeyDown={(event): void => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  onSelectSite(site.site);
                }
              }}
              role="button"
              style={{ cursor: "pointer" }}
              tabIndex={0}
            >
              {(isAttributed || isSelected) && (
                <circle
                  cx={cx}
                  cy={cy}
                  fill="none"
                  r={radius + 3}
                  stroke={isSelected ? "#1c7cc7" : "#1e3a5f"}
                  strokeWidth={isSelected ? 2 : 1.5}
                />
              )}
              <circle
                cx={cx}
                cy={cy}
                fill={SITE_TIER_COLOR[tier]}
                fillOpacity={isSelected ? 1 : 0.88}
                r={radius}
                stroke="#ffffff"
                strokeWidth={0.8}
              >
                <title>
                  {`Codon ${site.site} | LRT ${formatLrt(site.hyphaeonLrt)} | p=${formatPValue(site.pValue)} | q=${formatPValue(site.qValue)}`}
                </title>
              </circle>
            </g>
          );
        })}
      </PlotSvg>

      <LegendRow>
        <LegendItem>
          <LegendSwatch color={SITE_TIER_COLOR.fdr} />
          FDR q &le; 0.10
        </LegendItem>
        <LegendItem>
          <LegendSwatch color={SITE_TIER_COLOR.nominal} />
          Nominal p &le; 0.05
        </LegendItem>
        <LegendItem>
          <LegendSwatch color={SITE_TIER_COLOR.suggestive} />
          Suggestive p &le; 0.10
        </LegendItem>
        <LegendItem>
          <LegendSwatch color={SITE_TIER_COLOR.variable} />
          Other variable codon
        </LegendItem>
        {hasAttributions && (
          <LegendItem>
            <LegendSwatch color={SITE_TIER_COLOR.suggestive} ringed />
            Mechanistic attribution available
          </LegendItem>
        )}
      </LegendRow>
    </PlotFrame>
  );
};
