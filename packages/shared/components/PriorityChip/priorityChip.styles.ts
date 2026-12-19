import { StatusChip } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/statusChip";
import styled from "@emotion/styled";
import {
  VARIANT_COLOR_ALERT,
  VARIANT_COLOR_NONE,
} from "@repo/shared/theme/components/muiChip";
import { PRIORITY_CHIP_COLOR } from "./constants";

export const StyledStatusChip = styled(StatusChip)({
  [`&.${PRIORITY_CHIP_COLOR.ALERT}`]: VARIANT_COLOR_ALERT.style,
  [`&.${PRIORITY_CHIP_COLOR.NONE}`]: VARIANT_COLOR_NONE.style,
});
