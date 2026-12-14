import { type ComponentProps, type JSX } from "react";
import { ARIA_LABEL } from "./constants";
import { StyledContainer, StyledScroll, StyledTable } from "./table.styles";

/**
 * Renders a markdown table with lines between its rows. Text wraps so the
 * table fits the chat; a table too wide to fit scrolls sideways, with a
 * scrollbar under it and a fade on its right edge while there is more to see.
 * The scroll box takes focus so keyboard users can scroll it too.
 * @param props - Table element props from the markdown renderer.
 * @param props.children - Table content.
 * @param props.className - Class name from the markdown, if any.
 * @returns The table element.
 */
export const Table = ({
  children,
  className,
}: ComponentProps<"table">): JSX.Element => {
  return (
    <StyledContainer>
      <StyledScroll aria-label={ARIA_LABEL.TABLE} role="region" tabIndex={0}>
        <StyledTable className={className}>{children}</StyledTable>
      </StyledScroll>
    </StyledContainer>
  );
};
