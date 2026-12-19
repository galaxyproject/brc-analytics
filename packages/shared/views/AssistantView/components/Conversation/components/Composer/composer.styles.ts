import { RoundedPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/components/RoundedPaper/roundedPaper";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import styled from "@emotion/styled";
import { IconButton, InputBase } from "@mui/material";

export const StyledIconButton = styled(IconButton)`
  margin: 8px;

  // The plain send button, shown while the suggestions card is open, dims
  // while there is nothing to send.
  &.MuiIconButton-colorInkLight.Mui-disabled {
    color: ${PALETTE.INK_LIGHT};
    opacity: 0.4;
  }
`;

export const StyledInputBase = styled(InputBase)`
  padding: 12px 0 12px 16px;

  textarea::placeholder {
    color: ${PALETTE.INK_LIGHT};
    opacity: 1;
  }

  // While the field is empty, its placeholder stays on one line, cut with an
  // ellipsis where it doesn't fit. Chromium needs the rule on both the field
  // and its placeholder; Firefox clips without an ellipsis.
  textarea:placeholder-shown,
  textarea:placeholder-shown::placeholder {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
`;

// The send button sits at the field's bottom right, so it stays beside the
// last line as the field grows.
export const StyledRoundedPaper = styled(RoundedPaper)`
  align-items: flex-end;
  display: flex;

  &:focus-within {
    border-color: ${PALETTE.INK_MAIN};
  }
`;
