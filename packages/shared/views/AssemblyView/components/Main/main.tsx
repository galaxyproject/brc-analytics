import { FluidPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/components/FluidPaper/fluidPaper";
import { BackPageContentMainColumn } from "@databiosphere/findable-ui/lib/components/Layout/components/BackPage/backPageView.styles";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { replaceParameters } from "@databiosphere/findable-ui/lib/utils/replaceParameters";
import { ChevronRightRounded } from "@mui/icons-material";
import {
  CardActionArea,
  CardActions,
  CardContent,
  IconButton,
  Typography,
} from "@mui/material";
import { ROUTES } from "@repo/shared/routes/constants";
import Link from "next/link";
import { type JSX } from "react";
import { StyledCard } from "./main.styles";
import { type Props } from "./types";

/**
 * Main column of the assembly view: the analysis options, then any
 * site-specific sections.
 * @param props - Component props.
 * @param props.children - Site-specific sections.
 * @param props.entityId - Assembly entity ID.
 * @returns The main column.
 */
export const Main = ({ children, entityId }: Props): JSX.Element => {
  return (
    <BackPageContentMainColumn>
      <StyledCard component={FluidPaper}>
        <CardActionArea
          component={Link}
          href={replaceParameters(ROUTES.ANALYZE_WORKFLOWS, { entityId })}
        >
          <CardContent>
            <Typography variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_XSMALL}>
              Select a Workflow
            </Typography>
            <Typography
              color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
              variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}
            >
              Choose an analysis workflow in Galaxy using this assembly as the
              reference. You may add ENA reads and UCSC genome tracks. Launching
              the analysis will create a new Galaxy history with the selected
              data.
            </Typography>
          </CardContent>
          <CardActions>
            <IconButton>
              <ChevronRightRounded />
            </IconButton>
          </CardActions>
        </CardActionArea>
      </StyledCard>
      <StyledCard component={FluidPaper}>
        <CardActionArea
          component={Link}
          href={replaceParameters(ROUTES.CONFIGURE_CUSTOM_WORKFLOW, {
            entityId,
          })}
        >
          <CardContent>
            <Typography variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_XSMALL}>
              Custom Analysis
            </Typography>
            <Typography
              color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
              variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}
            >
              Send this assembly, related UCSC Browser tracks, and selected ENA
              read runs to a Galaxy history for analysis with your workflow.
            </Typography>
          </CardContent>
          <CardActions>
            <IconButton>
              <ChevronRightRounded />
            </IconButton>
          </CardActions>
        </CardActionArea>
      </StyledCard>
      {children}
    </BackPageContentMainColumn>
  );
};
