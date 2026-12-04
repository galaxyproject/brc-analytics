import { OUTBREAK_PRIORITY } from "@brc/apis/schema-types";
import { PRIORITY_CHIP_COLOR } from "@repo/shared/components/PriorityChip/constants";
import type { PriorityChipColor } from "@repo/shared/components/PriorityChip/types";

/**
 * Returns the color for the priority of the outbreak.
 * @param priority - The priority of the outbreak.
 * @returns The color for the priority of the outbreak.
 */
export function getPriorityColor(
  priority?: OUTBREAK_PRIORITY | null
): PriorityChipColor {
  switch (priority) {
    case OUTBREAK_PRIORITY.CRITICAL:
      return PRIORITY_CHIP_COLOR.WARNING;
    case OUTBREAK_PRIORITY.HIGH:
      return PRIORITY_CHIP_COLOR.CAUTION;
    case OUTBREAK_PRIORITY.HIGHEST:
      return PRIORITY_CHIP_COLOR.ALERT;
    case OUTBREAK_PRIORITY.MODERATE:
      return PRIORITY_CHIP_COLOR.DEFAULT;
    case OUTBREAK_PRIORITY.MODERATE_HIGH:
      return PRIORITY_CHIP_COLOR.DEFAULT;
    default:
      return PRIORITY_CHIP_COLOR.NONE;
  }
}

/**
 * Returns the label for the priority of the outbreak.
 * @param priority - The priority of the outbreak.
 * @returns The label for the priority of the outbreak.
 */
export function getPriorityLabel(priority: OUTBREAK_PRIORITY | null): string {
  switch (priority) {
    case OUTBREAK_PRIORITY.CRITICAL:
      return "Critical Priority";
    case OUTBREAK_PRIORITY.HIGH:
      return "High Priority";
    case OUTBREAK_PRIORITY.HIGHEST:
      return "Highest Priority";
    case OUTBREAK_PRIORITY.MODERATE:
      return "Moderate Priority";
    case OUTBREAK_PRIORITY.MODERATE_HIGH:
      return "Moderate High Priority";
    default:
      return "Unprioritized";
  }
}
