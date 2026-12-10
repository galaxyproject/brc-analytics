import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import { bpDownSm } from "@databiosphere/findable-ui/lib/styles/common/mixins/breakpoints";
import styled from "@emotion/styled";

// Each thing to do with the gene is a row: what it answers on the left, its
// button on the right, or below on a phone.
export const ActionList = styled.ul`
  display: grid;
  list-style: none;
  margin: 0;
  padding: 0;

  li {
    align-items: center;
    border-top: 1px solid ${PALETTE.SMOKE_MAIN};
    display: grid;
    gap: 12px 32px;
    grid-template-columns: minmax(0, 1fr) 200px;
    padding: 16px 0;

    &:last-of-type {
      padding-bottom: 0;
    }

    ${bpDownSm} {
      grid-template-columns: minmax(0, 1fr);
    }
  }
`;
