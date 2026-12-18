import { GridPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/paper.styles";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import styled from "@emotion/styled";

// The table's top border, as findable-ui's detail tables have a divider above
// theirs.
export const StyledGridPaper = styled(GridPaper)`
  border-top: 1px solid ${PALETTE.SMOKE_MAIN};
`;
