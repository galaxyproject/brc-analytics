import { FluidPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/paper.styles";
import { StatusChip } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/statusChip";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { ChevronRightRounded } from "@mui/icons-material";
import {
  AccordionDetails,
  AccordionSummary,
  Divider,
  Typography,
} from "@mui/material";
import { Fragment, type JSX } from "react";
import { Workflow } from "./components/Workflow/workflow";
import {
  CHIP_PROPS as COMPONENT_CHIP_PROPS,
  TYPOGRAPHY_PROPS as COMPONENT_TYPOGRAPHY_PROPS,
  SVG_ICON_PROPS,
} from "./constants";
import { type Props } from "./types";
import { StyledAccordion } from "./workflowCategory.styles";

/**
 * Displays a category of workflows and its compatible workflows as an accordion.
 * @param props - Component props.
 * @param props.configureRoute - Route template for the configure workflow page.
 * @param props.disabled - Whether the accordion is disabled.
 * @param props.entityId - Entity ID.
 * @param props.workflowCategory - Workflow category.
 * @param props.workflows - Compatible workflows.
 * @returns A JSX element representing an accordion for a workflow category.
 */
export const WorkflowCategory = ({
  configureRoute,
  disabled,
  entityId,
  workflowCategory,
  workflows,
}: Props): JSX.Element => {
  return (
    <StyledAccordion component={FluidPaper} disabled={disabled}>
      <AccordionSummary
        expandIcon={
          disabled ? (
            <StatusChip {...COMPONENT_CHIP_PROPS} />
          ) : (
            <ChevronRightRounded {...SVG_ICON_PROPS} />
          )
        }
      >
        <Typography
          component="h3"
          variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_SMALL}
        >
          {workflowCategory.name}
        </Typography>
        <Typography {...COMPONENT_TYPOGRAPHY_PROPS}>
          {workflowCategory.description}
        </Typography>
      </AccordionSummary>
      <AccordionDetails>
        {workflows.map((workflow) => (
          <Fragment key={workflow.workflowName}>
            <Divider />
            <Workflow
              configureRoute={configureRoute}
              entityId={entityId}
              workflow={workflow}
            />
          </Fragment>
        ))}
      </AccordionDetails>
    </StyledAccordion>
  );
};
