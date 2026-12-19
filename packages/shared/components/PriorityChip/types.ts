import type { StatusChipProps } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/types";
import type { PRIORITY_CHIP_COLOR } from "./constants";

/**
 * A `PriorityChip` colour, one of `PRIORITY_CHIP_COLOR`.
 */
export type PriorityChipColor =
  (typeof PRIORITY_CHIP_COLOR)[keyof typeof PRIORITY_CHIP_COLOR];

/**
 * `StatusChip`'s props, with a `PriorityChip` colour in place of a `StatusChip` colour.
 */
export interface PriorityChipProps extends Omit<
  StatusChipProps,
  "className" | "color"
> {
  color: PriorityChipColor;
}

/**
 * The `StatusChip` colour and class that draw a `PriorityChip` colour.
 */
export type StatusChipColorProps = Pick<StatusChipProps, "className" | "color">;
