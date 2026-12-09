import type { SuggestionChip } from "@repo/shared/services/api-client/types";
import { isSuggestionsCardOpen } from "@repo/shared/views/AssistantView/components/Conversation/hooks/UseSuggestionsCard/utils";

const SUGGESTION: SuggestionChip = {
  label: "Browse workflows",
  message: "Which workflows can I run?",
};

describe("isSuggestionsCardOpen", () => {
  test("is closed when there are no suggestions", () => {
    expect(isSuggestionsCardOpen([], null, false)).toBe(false);
  });

  test("is open when there are suggestions and none were skipped", () => {
    expect(isSuggestionsCardOpen([SUGGESTION], null, false)).toBe(true);
  });

  test("is closed when the current suggestions were skipped", () => {
    const suggestions = [SUGGESTION];

    expect(isSuggestionsCardOpen(suggestions, suggestions, false)).toBe(false);
  });

  // Each reply brings a new array, so a skip lasts for that reply only.
  test("is open again when a new reply brings the same suggestions", () => {
    expect(isSuggestionsCardOpen([SUGGESTION], [SUGGESTION], false)).toBe(true);
  });

  test("is closed when the chat offers the handoff in its place", () => {
    expect(isSuggestionsCardOpen([SUGGESTION], null, true)).toBe(false);
  });
});
