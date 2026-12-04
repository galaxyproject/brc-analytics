import { FONT } from "@databiosphere/findable-ui/lib/styles/common/constants/font";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import styled from "@emotion/styled";
import { Chip } from "@mui/material";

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
