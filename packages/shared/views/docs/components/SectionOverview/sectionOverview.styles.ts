import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import { bpDownSm } from "@databiosphere/findable-ui/lib/styles/common/mixins/breakpoints";
import styled from "@emotion/styled";
import { Card, Stack } from "@mui/material";

// Generic title-slide backdrop shown when an entry has no image: the title,
// speaker and date are composited onto the panel itself instead of rendering
// as text below the card. The wrapper is ratio-locked and the content is
// absolutely positioned inside it, because aspect-ratio alone only sets a
// *preferred* height — long titles would otherwise stretch the card and break
// the grid's uniform card size. The explicit width is required because
// CardActionArea centers (rather than stretches) its children, and with the
// panel content positioned out of flow the wrapper would otherwise
// shrink-to-fit to zero width.
export const StyledTitlePanel = styled("div")`
  aspect-ratio: 280/157;
  width: 100%;
  background: linear-gradient(
    135deg,
    ${PALETTE.PRIMARY_MAIN} 0%,
    ${PALETTE.PRIMARY_DARK} 100%
  );
  border-radius: 8px;
  color: ${PALETTE.COMMON_WHITE};
  position: relative;

  .panel-inner {
    display: flex;
    flex-direction: column;
    gap: 12px;
    inset: 0;
    justify-content: center;
    overflow: hidden;
    padding: 24px 32px;
    position: absolute;
  }

  .panel-title {
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 3;
    display: -webkit-box;
    font-size: 20px;
    font-weight: 500;
    line-height: 28px;
    margin: 0;
    overflow: hidden;
  }

  .panel-speaker,
  .panel-date {
    font-size: 14px;
    line-height: 20px;
    margin: 0;
    opacity: 0.85;
  }
`;

export const StyledStack = styled(Stack)`
  display: grid;
  gap: 40px 16px;
  grid-template-columns: 1fr 1fr;

  ${bpDownSm} {
    grid-template-columns: 1fr;
  }
`;

export const StyledCard = styled(Card)`
  .sr-only {
    clip: rect(0 0 0 0);
    border: 0;
    height: 1px;
    margin: -1px;
    overflow: hidden;
    padding: 0;
    position: absolute;
    white-space: nowrap;
    width: 1px;
  }

  .MuiCardActionArea-root {
    display: flex;
    flex-direction: column;
    gap: 16px;

    .MuiCardActionArea-focusHighlight {
      background-color: transparent;
    }
  }

  .MuiCardMedia-root {
    aspect-ratio: 280/157;
    border: none;
    border-radius: 8px;
    margin: 0;
  }

  .MuiTypography-body-large-500 {
    font-size: 20px;
    line-height: 28px;
    margin: 0;
    padding-right: 56px;
  }
`;
