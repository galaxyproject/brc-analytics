import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import styled from "@emotion/styled";

// A label column and a strip column; the strips share one width, so a
// position lines up down the strains.
export const Strips = styled.div`
  align-items: center;
  display: grid;
  gap: 6px 12px;
  grid-template-columns: max-content minmax(0, 1fr);
`;

export const StripLabel = styled.span`
  font-size: 13px;
`;

// The protein's length, drawn from its first to its last amino acid.
export const Strip = styled.svg`
  background-color: ${PALETTE.SMOKE_LIGHT};
  border-radius: 2px;
  display: block;
  height: 16px;
  width: 100%;
`;

export const Mark = styled.line<{ separate: boolean }>`
  stroke: ${({ separate }): string =>
    separate ? PALETTE.INK_LIGHT : PALETTE.PRIMARY_MAIN};
  stroke-width: 2px;
`;

// Above the strains listed apart, a line across both columns.
export const Divider = styled.div`
  border-top: 1px solid ${PALETTE.SMOKE_MAIN};
  grid-column: 1 / -1;
`;

export const Axis = styled.div`
  color: ${PALETTE.INK_LIGHT};
  display: flex;
  font-size: 12px;
  grid-column: 2;
  justify-content: space-between;
`;

// A cell whose amino acid isn't the reference's.
export const Differs = styled.span`
  color: ${PALETTE.PRIMARY_MAIN};
  font-weight: 600;
`;

export const Downloads = styled.ul`
  display: flex;
  flex-wrap: wrap;
  gap: 8px 24px;
  list-style: none;
  margin: 0;
  padding: 0;
`;

// The positions only the strains listed apart differ at: closed until the
// reader opens them, as they can be many and alike.
export const SeparateDifferences = styled.details`
  display: grid;
  gap: 12px;

  summary {
    color: ${PALETTE.PRIMARY_MAIN};
    cursor: pointer;
    font-size: 14px;
  }
`;
