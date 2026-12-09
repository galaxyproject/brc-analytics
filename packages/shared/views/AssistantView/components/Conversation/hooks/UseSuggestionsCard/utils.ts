import type { SuggestionChip } from "@repo/shared/services/api-client/types";

/**
 * Whether the suggestions card is open, as the input in place of the
 * composer: there are suggestions, they aren't the ones the user skipped, and
 * the chat isn't offering the handoff instead. Each reply brings a new array,
 * so a skip lasts for that reply only.
 * @param suggestions - Suggested next steps.
 * @param skipped - Suggestions the user skipped, if any.
 * @param isHandoffInChat - Whether the chat offers the handoff in their place,
 * as on narrow screens once the setup is complete.
 * @returns True when the card is open.
 */
export function isSuggestionsCardOpen(
  suggestions: SuggestionChip[],
  skipped: SuggestionChip[] | null,
  isHandoffInChat: boolean
): boolean {
  return !isHandoffInChat && suggestions.length > 0 && suggestions !== skipped;
}
