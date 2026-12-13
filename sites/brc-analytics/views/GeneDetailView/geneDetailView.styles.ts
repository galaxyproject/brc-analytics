import { BackPageView } from "@databiosphere/findable-ui/lib/components/Layout/components/BackPage/backPageView.styles";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import { bpDownSm } from "@databiosphere/findable-ui/lib/styles/common/mixins/breakpoints";
import styled from "@emotion/styled";

// Two columns of fields, or one on a phone.
export const FieldList = styled.dl`
  display: grid;
  gap: 12px 32px;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  margin: 0;

  ${bpDownSm} {
    grid-template-columns: minmax(0, 1fr);
  }
`;

export const Field = styled.div`
  display: grid;
  gap: 16px;
  grid-template-columns: 100px minmax(0, 1fr);
`;

// A field whose value can be long, across both columns.
export const WideField = styled(Field)`
  grid-column: 1 / -1;
`;

export const FieldLabel = styled.dt`
  color: ${PALETTE.INK_LIGHT};
  font-size: 13px;
  font-weight: 500;
  text-transform: uppercase;
`;

export const FieldValue = styled.dd`
  margin: 0;
  overflow-wrap: anywhere;
`;

// findable-ui's back page grid, as the assembly and organism pages use, with
// its rows kept to their content's height.
export const GeneBackPageView = styled(BackPageView)`
  align-content: start;
`;

// The page's tab bar, across the page's width as its panels are.
export const GeneTabBar = styled.div`
  grid-column: 1 / -1;
  min-width: 0;
`;
