import { StyledFormControl as StyledBaseFormControl } from "@brc/views/GenesView/genesView.styles";
import styled from "@emotion/styled";
import { Stack } from "@mui/material";

// The search controls, with what search matches and the limit's tag beneath
// them.
export const StyledSearch = styled("div")`
  display: grid;
  gap: 12px;
`;

// The search box, the limit box and the Search button, which lines up with
// the boxes below their labels.
export const StyledForm = styled("form")`
  align-items: flex-end;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;

  /* As tall as the 40px boxes beside it. */
  > .MuiButton-root {
    padding-bottom: 10px;
    padding-top: 10px;
  }
`;

export const StyledFormControl = styled(StyledBaseFormControl)`
  flex: 2 1 320px;
`;

// The limit's tag.
export const StyledStack = styled(Stack)`
  align-items: center;
  flex-wrap: wrap;
`;
