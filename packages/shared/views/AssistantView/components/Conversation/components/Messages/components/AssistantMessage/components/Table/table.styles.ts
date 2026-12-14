import { FONT } from "@databiosphere/findable-ui/lib/styles/common/constants/font";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import { SUPPORTS_SCROLL_DRIVEN_ANIMATIONS } from "@databiosphere/findable-ui/lib/styles/common/constants/supports";
import styled from "@emotion/styled";
import { focusVisibleOutline } from "@repo/shared/styles/mixins/focus";
import { FADE_WIDTH, SCROLLBAR_HEIGHT, SCROLL_X_TIMELINE } from "./constants";

/**
 * Holds the table's scroll box and the white fade on its right edge. The fade
 * shows only while there is more of the table to scroll to: it follows the
 * box's sideways scroll through a scroll-driven animation, and fades out over
 * the last stretch of scroll. A table that fits has nothing to scroll, so the
 * animation has no timeline and the fade stays hidden. Where scroll-driven
 * animations are not supported, there is no fade. The fade runs the full
 * height of the box, so it works whether or not the scrollbar takes up space;
 * over the scrollbar it covers only the empty track until the scroll nears its
 * end, where the fade has faded out.
 */
export const StyledContainer = styled.div`
  margin: 24px 0;
  position: relative;
  timeline-scope: ${SCROLL_X_TIMELINE};

  @supports ${SUPPORTS_SCROLL_DRIVEN_ANIMATIONS} {
    &::after {
      animation: chat-table-fade linear both;
      animation-range: calc(100% - ${FADE_WIDTH}) 100%;
      animation-timeline: ${SCROLL_X_TIMELINE};
      background: linear-gradient(
        to right,
        transparent,
        ${PALETTE.COMMON_WHITE}
      );
      bottom: 0;
      content: "";
      opacity: 0;
      pointer-events: none;
      position: absolute;
      right: 0;
      top: 0;
      width: ${FADE_WIDTH};
    }
  }

  @keyframes chat-table-fade {
    from {
      opacity: 1;
    }
    to {
      opacity: 0;
    }
  }
`;

/**
 * The table's sideways scroll box. Its scrollbar is styled so it stays in view
 * where scrollbars otherwise hide until used: an 8px bar, 8px under the table.
 * The gap is a transparent top border on the thumb, so a table that fits gets
 * no extra space under it.
 */
export const StyledScroll = styled.div`
  overflow-x: auto;
  scroll-timeline: ${SCROLL_X_TIMELINE} x;

  &::-webkit-scrollbar {
    height: ${SCROLLBAR_HEIGHT};
  }

  &::-webkit-scrollbar-track {
    background-color: transparent;
  }

  &::-webkit-scrollbar-thumb {
    background-clip: padding-box;
    background-color: ${PALETTE.SMOKE_DARK};
    border-top: 8px solid transparent;
    // The top radii are 8px taller than the 4px corners, to reach past the border.
    border-radius: 4px / 12px 12px 4px 4px;
  }

  @supports not selector(::-webkit-scrollbar) {
    scrollbar-color: ${PALETTE.SMOKE_DARK} transparent;
    scrollbar-width: thin;
  }

  ${focusVisibleOutline}
`;

export const StyledTable = styled.table`
  border-collapse: collapse;
  min-width: 100%;

  td,
  th {
    border-bottom: 1px solid ${PALETTE.SMOKE_MAIN};
    color: ${PALETTE.INK_MAIN};
    min-width: 120px; // Narrow columns stay readable; past that, the table scrolls.
    padding: 12px 8px 12px 16px;
    text-align: left;
    vertical-align: top;

    &:first-of-type {
      padding-left: 0;
    }
  }

  td {
    font: ${FONT.BODY_SMALL_400};
  }

  // The head and the first column are medium weight.
  td:first-of-type,
  th {
    font: ${FONT.BODY_SMALL_500};
  }

  // No line under the last row, whether it is in the body or, for a table with
  // no body rows, the head.
  > :last-child > tr:last-child > * {
    border-bottom: none;
  }
`;
