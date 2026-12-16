import styled from "@emotion/styled";
import { Box, Stack } from "@mui/material";

export const StyledActions = styled(Stack)`
  padding-top: 4px;
`;

export const StyledCard = styled(Box)`
  border: 1px solid ${({ theme }) => theme.palette.divider};
  border-radius: 8px;
  padding: 20px 24px;
`;
