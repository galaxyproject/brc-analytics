import { ROUTES as SITE_ROUTES } from "@brc/routes/constants";
import { type LoganSearchRoutes } from "@repo/shared/components/LoganSearch/types";
import { ROUTES } from "@repo/shared/routes/constants";

// BRC hands a finished search to its assistant; a site without one leaves
// assistantHref out and the button doesn't render.
export const LOGAN_ROUTES: LoganSearchRoutes = {
  assistantHref: (jobId: string): string =>
    `${ROUTES.ASSISTANT}?loganJob=${encodeURIComponent(jobId)}`,
  searchPath: SITE_ROUTES.LOGAN_SEARCH,
};

// The indexes a gene's search starts with: DNA and RNA runs of GenBank's
// invertebrate division, which has Plasmodium, the only genus with gene pages.
export const GENE_INDEXES = ["GENOMIC_INV", "TRANSCRIPTOMIC_INV"];
