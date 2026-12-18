import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Typography } from "@mui/material";
import { type JSX } from "react";
import { StyledInset } from "./message.styles";
import { type MessageProps } from "./types";

/**
 * A line of text about the search.
 * @param props - Component props.
 * @param props.children - The text.
 * @returns The text, announced to screen readers when it changes.
 */
export const Message = ({ children }: MessageProps): JSX.Element => (
  <StyledInset>
    <Typography role="status" variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
      {children}
    </Typography>
  </StyledInset>
);
