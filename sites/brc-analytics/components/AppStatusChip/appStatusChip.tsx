import { CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/mui/Chip/constants";
import type { PriorityChipProps } from "@repo/shared/components/PriorityChip/types";
import { type JSX } from "react";
import { StyledChip } from "./appStatusChip.styles";

/**
 * A status chip that can be clicked: drawn as `StatusChip` draws a status, but with an `onClick` it is a button that
 * keyboard users can focus and activate. Its colour comes from the theme's chip colours.
 * @param props - App status chip props; `color` is one of `PRIORITY_CHIP_COLOR`.
 * @returns The app status chip.
 */
export const AppStatusChip = (props: PriorityChipProps): JSX.Element => {
  return (
    <StyledChip
      {...props}
      size={CHIP_PROPS.SIZE.SMALL}
      variant={CHIP_PROPS.VARIANT.FILLED}
    />
  );
};
