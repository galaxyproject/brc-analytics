import styled from "@emotion/styled";
import { Stack } from "@mui/material";

export const StatGrid = styled.div`
  display: grid;
  gap: 12px 24px;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
`;

export const ChartBox = styled.div`
  margin-top: 16px;
  width: 100%;

  /* vega-embed sizes "container" width off this element. */
  .vega-embed {
    width: 100%;
  }
`;

export const StyledStack = styled(Stack)`
  align-items: center;
  flex-wrap: wrap;
  justify-content: space-between;
  margin-bottom: 4px;
`;
