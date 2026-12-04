import { STATUS_CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/constants";

/**
 * `PriorityChip`'s colours: `StatusChip`'s colours plus `alert` and `none`.
 */
export const PRIORITY_CHIP_COLOR = {
  ...STATUS_CHIP_PROPS.COLOR,
  ALERT: "alert",
  NONE: "none",
} as const;
