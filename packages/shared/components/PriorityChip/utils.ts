import { STATUS_CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/constants";
import { PRIORITY_CHIP_COLOR } from "./constants";
import type { PriorityChipColor, StatusChipColorProps } from "./types";

/**
 * Maps a `PriorityChip` colour to the `StatusChip` props that draw it. A `StatusChip` colour passes through; `alert`
 * and `none` draw on the default colour with a class of the same name, which the chip's styles colour.
 * @param color - Priority chip colour.
 * @returns The `StatusChip` colour, and the class for `alert` and `none`.
 */
export function getStatusChipColorProps(
  color: PriorityChipColor
): StatusChipColorProps {
  if (color === PRIORITY_CHIP_COLOR.ALERT || color === PRIORITY_CHIP_COLOR.NONE)
    return { className: color, color: STATUS_CHIP_PROPS.COLOR.DEFAULT };
  return { color };
}
