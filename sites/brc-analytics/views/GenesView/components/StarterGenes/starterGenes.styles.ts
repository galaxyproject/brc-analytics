import { GridPaper } from "@databiosphere/findable-ui/lib/components/common/Paper/paper.styles";
import { GridTable } from "@databiosphere/findable-ui/lib/components/Table/table.styles";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import { bpDownSm } from "@databiosphere/findable-ui/lib/styles/common/mixins/breakpoints";
import styled from "@emotion/styled";
import { ABOUT_CELL_ID } from "./constants";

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

// findable-ui's grid table, whose About cells set a gene's note and BioNym tag
// side by side, or the tag beneath the note on a phone.
export const StyledGridTable = styled(GridTable)`
  td[data-id="${ABOUT_CELL_ID}"] {
    gap: 8px;

    ${bpDownSm} {
      align-items: flex-start;
      flex-direction: column;
      justify-content: center;
    }
  }
`;
