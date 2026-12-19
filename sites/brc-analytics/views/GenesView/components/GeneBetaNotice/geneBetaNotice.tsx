import { ALERT_PROPS } from "@databiosphere/findable-ui/lib/components/common/Alert/constants";
import { FluidPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/components/FluidPaper/fluidPaper";
import { Link } from "@databiosphere/findable-ui/lib/components/Links/components/Link/link";
import { getConfig } from "@databiosphere/findable-ui/lib/config/config";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Typography } from "@mui/material";
import { type AppSiteConfig } from "@repo/shared/config/types";
import { type JSX } from "react";
import { BETA_NOTICE, REQUEST_LABEL } from "./constants";
import { StyledAlert } from "./geneBetaNotice.styles";

/**
 * A notice that the genes page is a beta, linking to the site's support form
 * for requests.
 * @returns The beta notice.
 */
export const GeneBetaNotice = (): JSX.Element => {
  const { supportUrl } = getConfig() as AppSiteConfig;
  return (
    <StyledAlert {...ALERT_PROPS.STANDARD_INFO} component={FluidPaper}>
      <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}>
        {BETA_NOTICE}{" "}
        {supportUrl && <Link label={REQUEST_LABEL} url={supportUrl} />}
      </Typography>
    </StyledAlert>
  );
};
