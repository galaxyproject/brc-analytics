import { FONT } from "@databiosphere/findable-ui/lib/styles/common/constants/font";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import styled from "@emotion/styled";
import { Chip } from "@mui/material";

// Copies findable-ui's `StatusChip` styles (`contracts/cc/StatusChip/statusChip.styles`), which force the chip to be
// non-clickable; keep in step until findable-ui ships a clickable chip
// (https://github.com/DataBiosphere/findable-ui/issues/1389).
export const StyledChip = styled(Chip)`
  box-shadow: 0 0 0 2px ${PALETTE.COMMON_WHITE};
  max-width: fit-content;
  min-width: 0;

  &.MuiChip-colorDefault {
    color: ${PALETTE.INK_LIGHT};
  }

  .MuiChip-label {
    font: ${FONT.BODY_SMALL_500};
    padding-left: 8px;
    padding-right: 8px;
  }
`;
