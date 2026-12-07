import { BACKEND_URL } from "@repo/shared/config/api";
import {
  type HyphaeonSelectionReport,
  type HyphaeonSite,
  type HyphaeonSiteAttribution,
} from "@repo/shared/services/genes/selectionTypes";

export type PlotMetric = "lrt" | "negLog10P";
export type SiteTier =
  | "fdr"
  | "invariable"
  | "nominal"
  | "suggestive"
  | "variable";

// Nominal p = 0.05 and p = 0.10 LRT reference thresholds for HyphAeon MEME.
export const LRT_NOMINAL_005 = 3.84;
export const LRT_SUGGESTIVE_010 = 2.71;
export const NEG_LOG10_P_005 = -Math.log10(0.05);
export const NEG_LOG10_P_010 = -Math.log10(0.1);

const MIN_P_CLAMP = 1e-12;

export const SITE_TIER_COLOR: Record<SiteTier, string> = {
  fdr: "#c62828",
  invariable: "#cfd8dc",
  nominal: "#e65100",
  suggestive: "#f9a825",
  variable: "#546e7a",
};

/**
 * Classify one codon site into a display significance tier.
 * @param site - Per-codon MEME result.
 * @returns The site's tier.
 */
export function siteTier(site: HyphaeonSite): SiteTier {
  if (site.isInvariable) return "invariable";
  if (site.qValue <= 0.1) return "fdr";
  if (site.pValue <= 0.05) return "nominal";
  if (site.pValue <= 0.1) return "suggestive";
  return "variable";
}

/**
 * Compute -log10(p) with a safe lower bound when p == 0.
 * @param pValue - Nominal p-value in [0, 1].
 * @returns Non-negative -log10(p).
 */
export function negLog10P(pValue: number): number {
  const clamped = Math.min(1, Math.max(pValue, MIN_P_CLAMP));
  return -Math.log10(clamped);
}

/**
 * Value plotted on the y-axis for one codon site.
 * @param site - Per-codon MEME result.
 * @param metric - Selected plot metric.
 * @returns Numeric y-axis value.
 */
export function metricValue(site: HyphaeonSite, metric: PlotMetric): number {
  return metric === "lrt" ? site.hyphaeonLrt : negLog10P(site.pValue);
}

/**
 * Top variable codon sites ordered by descending LRT, breaking ties by site.
 * @param report - Full selection report.
 * @param limit - Maximum sites to return.
 * @returns Top variable sites.
 */
export function topCandidateSites(
  report: HyphaeonSelectionReport,
  limit = 10
): HyphaeonSite[] {
  return report.sites
    .filter((site) => !site.isInvariable)
    .sort((a, b) => b.hyphaeonLrt - a.hyphaeonLrt || a.site - b.site)
    .slice(0, limit);
}

/**
 * Pick the initial site to highlight: highest-LRT attributed site if any,
 * otherwise the highest-LRT variable site.
 * @param report - Full selection report.
 * @returns 1-based codon site number, or null if no variable sites exist.
 */
export function defaultSelectedSite(
  report: HyphaeonSelectionReport
): number | null {
  const attributed = Object.values(report.attributions);
  if (attributed.length > 0) {
    const best = [...attributed].sort(
      (a, b) =>
        b.predictedLrt - a.predictedLrt || a.site1Indexed - b.site1Indexed
    )[0];
    return best.site1Indexed;
  }
  const top = topCandidateSites(report, 1);
  return top.length > 0 ? top[0].site : null;
}

/**
 * Look up mechanistic attribution for a 1-based codon site, if computed.
 * @param report - Full selection report.
 * @param siteNumber - 1-based codon index.
 * @returns Attribution record, or null.
 */
export function siteAttribution(
  report: HyphaeonSelectionReport,
  siteNumber: number
): HyphaeonSiteAttribution | null {
  return report.attributions[String(siteNumber)] ?? null;
}

/**
 * Human-readable label for a HyphAeon bundle outcome property.
 * @param outcome - Bundle outcome string.
 * @returns Display label.
 */
export function formatOutcomeLabel(outcome: unknown): string {
  switch (outcome) {
    case "selected":
      return "Positive selection detected";
    case "suggestive":
      return "Suggestive site signal";
    case "neutral":
      return "No significant sites";
    case "empty":
      return "No variable sites";
    default:
      return "Analyzed";
  }
}

/**
 * Human-readable label for one HyphAeon quality flag.
 * @param flag - Bundle flag slug.
 * @returns Display label.
 */
export function formatFlagLabel(flag: string): string {
  switch (flag) {
    case "artifacts_masked":
      return "Artifacts masked";
    case "low_taxa":
      return "Few taxa (< 6)";
    case "low_variability":
      return "Low variability";
    default:
      return flag;
  }
}

/**
 * Format a p-value or q-value concisely for tables and detail cards.
 * @param value - Probability in [0, 1].
 * @returns Formatted string.
 */
export function formatPValue(value: number): string {
  if (value === 0) return "< 1e-12";
  if (value < 0.001) return value.toExponential(2);
  return value.toFixed(4);
}

/**
 * Format an LRT statistic to two decimal places.
 * @param value - Likelihood ratio test value.
 * @returns Formatted string.
 */
export function formatLrt(value: number): string {
  return value.toFixed(2);
}

/**
 * Resolve a backend-relative stable download URL against BACKEND_URL.
 * Only permits http(s) URLs or single-leading-slash relative paths.
 * @param stableUrl - Relative or absolute URL from the API.
 * @returns Safe download URL, or "#" if malformed.
 */
export function resolveDownloadUrl(stableUrl: string): string {
  if (/^https?:\/\//.test(stableUrl)) return stableUrl;
  if (!stableUrl.startsWith("/") || stableUrl.startsWith("//")) return "#";
  let base = BACKEND_URL;
  while (base.endsWith("/")) base = base.slice(0, -1);
  return `${base}${stableUrl}`;
}

/**
 * Read a numeric bundle property with a fallback value.
 * @param report - Selection report.
 * @param key - Property key.
 * @param fallback - Value when the property isn't a number.
 * @returns Numeric value.
 */
export function numericProperty(
  report: HyphaeonSelectionReport,
  key: string,
  fallback: number
): number {
  const value = report.properties[key];
  return typeof value === "number" ? value : fallback;
}
