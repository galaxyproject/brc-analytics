import { FluidPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/components/FluidPaper/fluidPaper";
import { Title } from "@databiosphere/findable-ui/lib/components/common/Title/title";
import {
  bpDownSm,
  bpUpSm,
} from "@databiosphere/findable-ui/lib/styles/common/mixins/breakpoints";
import styled from "@emotion/styled";
import { Stack } from "@mui/material";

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
export const StyledHeader = styled(Stack)`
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

// Flat and edge to edge on phones, so the tables get the full width.
export const StyledPaper = styled(FluidPaper)`
  display: grid;
  gap: 24px;
  padding: 20px;

  ${bpDownSm} {
    padding: 20px 16px;
  }
`;

// A line about a table, close above it.
export const StyledStack = styled("div")`
  display: grid;
  gap: 16px;
`;
