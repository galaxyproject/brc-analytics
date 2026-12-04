import { type JSX } from "react";
import { StyledStatusChip } from "./priorityChip.styles";
import type { PriorityChipProps } from "./types";
import { getStatusChipColorProps } from "./utils";

/**
 * A `StatusChip` that also draws the `alert` and `none` colours.
 * @param props - Priority chip props; `color` is one of `PRIORITY_CHIP_COLOR`.
 * @param props.color - Priority chip colour.
 * @returns The priority chip.
 */
export const PriorityChip = ({
  color,
  ...props
}: PriorityChipProps): JSX.Element => {
  return <StyledStatusChip {...props} {...getStatusChipColorProps(color)} />;
};
