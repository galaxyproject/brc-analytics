import { STATUS_CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/constants";
import { PRIORITY_CHIP_COLOR } from "@repo/shared/components/PriorityChip/constants";
import { getStatusChipColorProps } from "@repo/shared/components/PriorityChip/utils";

describe("getStatusChipColorProps", () => {
  it("draws alert on the default colour with an alert class", () => {
    expect(getStatusChipColorProps(PRIORITY_CHIP_COLOR.ALERT)).toEqual({
      className: PRIORITY_CHIP_COLOR.ALERT,
      color: STATUS_CHIP_PROPS.COLOR.DEFAULT,
    });
  });

  it("draws none on the default colour with a none class", () => {
    expect(getStatusChipColorProps(PRIORITY_CHIP_COLOR.NONE)).toEqual({
      className: PRIORITY_CHIP_COLOR.NONE,
      color: STATUS_CHIP_PROPS.COLOR.DEFAULT,
    });
  });

  it("passes a status chip colour through with no class", () => {
    expect(getStatusChipColorProps(PRIORITY_CHIP_COLOR.SUCCESS)).toEqual({
      color: STATUS_CHIP_PROPS.COLOR.SUCCESS,
    });
  });
});
