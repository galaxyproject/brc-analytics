import { FluidPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/components/FluidPaper/fluidPaper";
import { Title } from "@databiosphere/findable-ui/lib/components/common/Title/title";
import { FONT } from "@databiosphere/findable-ui/lib/styles/common/constants/font";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import {
  bpDownSm,
  bpUpSm,
} from "@databiosphere/findable-ui/lib/styles/common/mixins/breakpoints";
import styled from "@emotion/styled";
import { FormControl, Stack } from "@mui/material";

// The title-only header of the other top-level data pages, as the Priority
// Pathogens page lays it out.
export const StyledGrid = styled("div")`
  align-content: flex-start;
  display: grid;
  flex: 1;
  gap: 16px;
  grid-template-columns: 1fr;
  min-width: 0;
  padding-bottom: 24px;

  ${bpUpSm} {
    margin-left: auto;
    margin-right: auto;
    max-width: min(calc(100% - 32px), 1232px);
  }
`;

// The title and its Beta chip, as the assistant sidebar's header sets them.
export const StyledStack = styled(Stack)`
  align-items: center;
  gap: 8px;
  padding-top: 24px;

  ${bpDownSm} {
    padding: 12px 16px 0;
  }
`;

export const StyledTitle = styled(Title)`
  padding: 0;
`;

// Flat and edge to edge on phones. Its tables run from edge to edge, as the
// HCA Data Explorer's project matrices do; text and controls sit in
// StyledInset, and the tables' outer cells line up with it.
export const StyledPaper = styled(FluidPaper)`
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
`;

// Text and controls in StyledPaper, inset from the edges its tables reach.
export const StyledInset = styled("div")`
  padding: 0 20px;

  ${bpDownSm} {
    padding: 0 16px;
  }
`;

// A line about a table, close above it.
export const StyledTableGroup = styled("div")`
  display: grid;
  gap: 16px;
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
