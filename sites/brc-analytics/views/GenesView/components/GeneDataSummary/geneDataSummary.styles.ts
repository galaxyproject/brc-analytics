import { bpDownSm } from "@databiosphere/findable-ui/lib/styles/common/mixins/breakpoints";
import styled from "@emotion/styled";
import { Alert, Typography } from "@mui/material";

export const StyledAlert = styled(Alert)`
  grid-column: 1 / -1;
  padding: 16px 20px;

  ${bpDownSm} {
    padding: 16px;
  }
`;

export const StyledCoverage = styled(Typography)`
  ${bpDownSm} {
    padding: 0 16px;
  }
`;
