import { BackPageView } from "@databiosphere/findable-ui/lib/components/Layout/components/BackPage/backPageView.styles";
import { FluidPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/components/FluidPaper/fluidPaper";
import { Title } from "@databiosphere/findable-ui/lib/components/common/Title/title";
import { FONT } from "@databiosphere/findable-ui/lib/styles/common/constants/font";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import { bpDownSm } from "@databiosphere/findable-ui/lib/styles/common/mixins/breakpoints";
import styled from "@emotion/styled";
import { FormControl, Stack } from "@mui/material";

// findable-ui's back page grid, as the gene detail page uses it, with its rows
// kept to their content's height.
export const StyledBackPageView = styled(BackPageView)`
  align-content: start;
`;

// The title and its Beta chip, as the assistant sidebar's header sets them.
export const StyledStack = styled(Stack)`
  align-items: center;
`;

export const StyledTitle = styled(Title)`
  padding: 0;
`;

// Flat and edge to edge on phones. Its tables run from edge to edge, as the
// HCA Data Explorer's project matrices do; text and controls sit in
// StyledInset, and the tables' outer cells line up with it.
export const StyledFluidPaper = styled(FluidPaper)`
  display: grid;
  gap: 24px;
  padding: 20px 0;

  .MuiTableCell-root:first-of-type {
    padding-left: 20px;
  }

  .MuiTableCell-root:last-of-type {
    padding-right: 20px;
  }

  ${bpDownSm} {
    padding: 16px 0;

    .MuiTableCell-root:first-of-type {
      padding-left: 16px;
    }

    .MuiTableCell-root:last-of-type {
      padding-right: 16px;
    }
  }

  /* No padding below a table, which runs to the card's bottom edge. */
  &:has(> :last-child .MuiTableContainer-root) {
    padding-bottom: 0;
  }
`;

// Text and controls in StyledFluidPaper, inset from the edges its tables reach.
export const StyledInset = styled("div")`
  padding: 0 20px;

  ${bpDownSm} {
    padding: 0 16px;
  }
`;

// A field with its label above it rather than in a notched outline, as
// findable-ui's FilterRange sets its fields.
export const StyledFormControl = styled(FormControl)`
  display: grid;
  gap: 4px;

  .MuiInputLabel-root {
    color: ${PALETTE.INK_MAIN};
    font: ${FONT.BODY_400};
    max-width: unset;
    position: relative;
    transform: unset;
  }

  .MuiOutlinedInput-input {
    text-overflow: ellipsis;
  }

  /* Hidden while the field has focus, as findable-ui's secondary outlined
     input hides its placeholder. */
  .Mui-focused .MuiOutlinedInput-input::placeholder {
    opacity: 0;
  }
`;
