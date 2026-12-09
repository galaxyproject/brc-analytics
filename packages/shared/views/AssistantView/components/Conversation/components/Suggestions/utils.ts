import type { MouseEvent } from "react";
import type { SuggestionItem, SuggestionsProps } from "./types";

/**
 * Builds the list items for the suggested next steps. Selecting one sends its
 * message as the user's, and the suggestions are hidden while the assistant
 * replies, so focus on the selected row would otherwise be lost: focus still
 * on the row moves to the messages' log; focus elsewhere, as after a tap in
 * Safari, is left alone. Keyed by position as well as label, as labels aren't
 * guaranteed to be unique.
 * @param suggestions - Suggested next steps.
 * @param onSend - Sends a message to the assistant.
 * @param onFocusLog - Moves focus to the messages' log.
 * @returns List items, in the order suggested.
 */
export function buildSuggestionItems(
  suggestions: SuggestionsProps["suggestions"],
  onSend: SuggestionsProps["onSend"],
  onFocusLog: SuggestionsProps["onFocusLog"]
): SuggestionItem[] {
  return suggestions.map(({ description, label, message }, index) => ({
    description,
    key: `${index}-${label}`,
    label,
    onSelect: (event: MouseEvent<HTMLElement>): void => {
      onSend(message);
      if (event.currentTarget === document.activeElement) onFocusLog();
    },
  }));
}
