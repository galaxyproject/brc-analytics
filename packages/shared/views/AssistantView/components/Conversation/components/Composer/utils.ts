import { ASSISTANT_INPUT_PLACEHOLDER } from "@repo/shared/views/AssistantView/constants";
import { MAX_ROWS, REPLY_PLACEHOLDER } from "./constants";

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
 * the same way the rest of the site does; after that, the user is replying.
 * @param hasMessages - Whether the conversation has any messages.
 * @returns Placeholder text.
 */
export function getPlaceholder(hasMessages: boolean): string {
  return hasMessages ? REPLY_PLACEHOLDER : ASSISTANT_INPUT_PLACEHOLDER;
}
