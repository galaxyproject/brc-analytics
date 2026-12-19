import type { InputBaseProps } from "@mui/material";

export const ARIA_LABEL = {
  INPUT: "Message the assistant",
  SUBMIT: "Send message",
} as const;

export const INPUT_BASE_PROPS: InputBaseProps = {
  fullWidth: true,
  inputProps: { "aria-label": ARIA_LABEL.INPUT, autoComplete: "off" },
  multiline: true,
};

/**
 * Lines the field shows before it scrolls: one while it is empty, so a
 * placeholder too long for one line doesn't make it taller, and up to four
 * once the user writes.
 */
export const MAX_ROWS = {
  EMPTY: 1,
  WRITING: 4,
} as const;

/**
 * Placeholder once the conversation has started.
 */
export const REPLY_PLACEHOLDER = "Reply...";

/**
 * Placeholder while the suggestions card is open.
 */
export const SUGGESTIONS_OPEN_PLACEHOLDER = "Or reply directly...";
