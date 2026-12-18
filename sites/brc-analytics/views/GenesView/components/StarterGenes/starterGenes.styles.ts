import { GridPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/paper.styles";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import { bpDownSm } from "@databiosphere/findable-ui/lib/styles/common/mixins/breakpoints";
import styled from "@emotion/styled";

// Text inset from the card's edges, which the table reaches, as the card's
// own text is inset.
export const StyledInset = styled("div")`
  padding: 0 20px;

  ${bpDownSm} {
    padding: 0 16px;
  }
`;

// The table's top border, as findable-ui's detail tables have a divider above
// theirs.
export const StyledGridPaper = styled(GridPaper)`
  border-top: 1px solid ${PALETTE.SMOKE_MAIN};
`;
