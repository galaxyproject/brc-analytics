import { STACK_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/stack";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Typography } from "@mui/material";
import { PRIORITY_CHIP_COLOR } from "@repo/shared/components/PriorityChip/constants";
import { PriorityChip } from "@repo/shared/components/PriorityChip/priorityChip";
import type { Props } from "@repo/shared/components/Table/components/TableCell/components/SpeciesCell/types";
import { Tooltip } from "@repo/shared/components/Tooltip/tooltip";
import { Fragment, type JSX } from "react";
import { StyledStack } from "./tagList.styles";

/**
 * Renders the species cell's minor taxonomy fields as a wrapping row of chips —
 * the strain/isolate/serotype/taxonomic-group tags. Tags are provided
 * pre-filtered by the view builder, so a chip renders only when present; renders
 * nothing when there are no tags.
 * @param props - Component props.
 * @param props.tags - Minor taxonomy fields rendered as label/value chips.
 * @returns The tag list, or null when there is nothing to show.
 */
export const TagList = ({
  tags = [],
}: Pick<Props, "tags">): JSX.Element | null => {
  if (tags.length === 0) return null;
  return (
    <StyledStack direction={STACK_PROPS.DIRECTION.ROW} spacing={2} useFlexGap>
      {tags.map((tag) => (
        <Tooltip arrow key={tag.label} title={tag.tooltip}>
          <PriorityChip
            color={tag.color ?? PRIORITY_CHIP_COLOR.DEFAULT}
            label={
              <Fragment>
                <Typography
                  color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
                  component="span"
                  sx={{ mr: 1 }}
                  variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
                >
                  {tag.label}
                </Typography>
                <Typography
                  color={TYPOGRAPHY_PROPS.COLOR.INK_MAIN}
                  component="span"
                >
                  {tag.value}
                </Typography>
              </Fragment>
            }
          />
        </Tooltip>
      ))}
    </StyledStack>
  );
};
