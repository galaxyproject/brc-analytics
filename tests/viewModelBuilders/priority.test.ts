import { OUTBREAK_PRIORITY } from "@brc/apis/schema-types";
import { getPriorityColor } from "@brc/viewModelBuilders/priority";
import { PRIORITY_CHIP_COLOR } from "@repo/shared/components/PriorityChip/constants";

describe("getPriorityColor", () => {
  it.each([
    [OUTBREAK_PRIORITY.HIGHEST, PRIORITY_CHIP_COLOR.ALERT],
    [OUTBREAK_PRIORITY.CRITICAL, PRIORITY_CHIP_COLOR.WARNING],
    [OUTBREAK_PRIORITY.HIGH, PRIORITY_CHIP_COLOR.CAUTION],
    [OUTBREAK_PRIORITY.MODERATE_HIGH, PRIORITY_CHIP_COLOR.DEFAULT],
    [OUTBREAK_PRIORITY.MODERATE, PRIORITY_CHIP_COLOR.DEFAULT],
    [null, PRIORITY_CHIP_COLOR.NONE],
    [undefined, PRIORITY_CHIP_COLOR.NONE],
  ])("maps %s to %s", (priority, color) => {
    expect(getPriorityColor(priority)).toBe(color);
  });
});
