import { ALERT_PROPS } from "@databiosphere/findable-ui/lib/components/common/Alert/constants";
import { FluidPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/components/FluidPaper/fluidPaper";
import { Link } from "@databiosphere/findable-ui/lib/components/Links/components/Link/link";
import { getConfig } from "@databiosphere/findable-ui/lib/config/config";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Typography } from "@mui/material";
import { type AppSiteConfig } from "@repo/shared/config/types";
import { type JSX } from "react";
import { BETA_NOTICE, REQUEST_LABEL } from "./constants";
import { StyledAlert, StyledCoverage } from "./geneDataSummary.styles";
import { type GeneDataSummaryProps } from "./types";
import { describeCoverage } from "./utils";

/**
 * What the gene data covers, once loaded, and a beta notice linking to the
 * site's support form for requests.
 * @param props - Component props.
 * @param props.coverage - The gene data's coverage; null while it loads or
 * when it can't be reached.
 * @returns The coverage line and the beta notice.
 */
export const GeneDataSummary = ({
  coverage,
}: GeneDataSummaryProps): JSX.Element => {
  const { supportUrl } = getConfig() as AppSiteConfig;
  return (
    <>
      {coverage && (
        <StyledCoverage
          color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
          variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}
        >
          {describeCoverage(coverage)}
        </StyledCoverage>
      )}
      <StyledAlert {...ALERT_PROPS.STANDARD_INFO} component={FluidPaper}>
        <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}>
          {BETA_NOTICE}{" "}
          {supportUrl && <Link label={REQUEST_LABEL} url={supportUrl} />}
        </Typography>
      </StyledAlert>
    </>
  );
};
