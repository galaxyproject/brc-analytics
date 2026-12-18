import styled from "@emotion/styled";

// The search controls, with the limit's tag beneath them.
export const StyledSearch = styled("div")`
  display: grid;
  gap: 12px;
`;

export const StyledForm = styled("form")`
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;

  > .MuiTextField-root {
    flex: 2 1 320px;
  }
`;

export const StyledLimits = styled("div")`
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
`;
