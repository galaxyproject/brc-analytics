import { ICON_BUTTON_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/iconButton";
import type { IconButtonProps } from "@mui/material";
import { ASSISTANT_INPUT_PLACEHOLDER } from "@repo/shared/views/AssistantView/constants";
import {
  MAX_ROWS,
  REPLY_PLACEHOLDER,
  SUGGESTIONS_OPEN_PLACEHOLDER,
} from "./constants";

/**
 * Returns the most lines the field shows before it scrolls.
 * @param value - Composer text.
 * @returns One while the field is empty; four once it holds text.
 */
export function getMaxRows(value: string): number {
  return value ? MAX_ROWS.WRITING : MAX_ROWS.EMPTY;
}

/**
 * Returns the composer placeholder. An empty conversation asks the question
 * the same way the rest of the site does; after that, the user is replying,
 * and while the suggestions card is open, the composer is the other way to
 * answer it.
 * @param hasMessages - Whether the conversation has any messages.
 * @param isSuggestionsOpen - Whether the suggestions card is open.
 * @returns Placeholder text.
 */
export function getPlaceholder(
  hasMessages: boolean,
  isSuggestionsOpen: boolean
): string {
  if (isSuggestionsOpen) return SUGGESTIONS_OPEN_PLACEHOLDER;
  return hasMessages ? REPLY_PLACEHOLDER : ASSISTANT_INPUT_PLACEHOLDER;
}

/**
 * Returns the send button's color. While the suggestions card is open, the
 * card's own send button is the main one, so the composer's is plain.
 * @param isSuggestionsOpen - Whether the suggestions card is open.
 * @returns Icon button color.
 */
export function getSubmitColor(
  isSuggestionsOpen: boolean
): IconButtonProps["color"] {
  return isSuggestionsOpen
    ? ICON_BUTTON_PROPS.COLOR.INK_LIGHT
    : ICON_BUTTON_PROPS.COLOR.SECONDARY;
}
