import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Typography } from "@mui/material";
import { type JSX } from "react";
import { type GeneDataSummaryProps } from "./types";
import { describeCoverage } from "./utils";

/**
 * What the gene data covers, once loaded.
 * @param props - Component props.
 * @param props.coverage - The gene data's coverage; null while it loads or
 * when it can't be reached.
 * @returns The coverage line, or nothing until the coverage loads.
 */
export const GeneDataSummary = ({
  coverage,
}: GeneDataSummaryProps): JSX.Element | null => {
  if (!coverage) return null;
  return (
    <Typography
      color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
      variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}
    >
      {describeCoverage(coverage)}
    </Typography>
  );
};
