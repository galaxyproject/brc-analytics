import type { SuggestionChip } from "@repo/shared/services/api-client/types";
import { buildSuggestionItems } from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/utils";
import type { MouseEvent } from "react";

const SUGGESTIONS: SuggestionChip[] = [
  {
    description: "Find a reference genome for your organism.",
    label: "Explore assemblies",
    message: "Show me the available assemblies",
  },
  { label: "Browse workflows", message: "Which workflows can I run?" },
];

/**
 * Builds a click event as React reports it.
 * @param currentTarget - Row the click was on.
 * @returns The click event.
 */
function click(currentTarget?: HTMLElement): MouseEvent<HTMLElement> {
  return { currentTarget } as MouseEvent<HTMLElement>;
}

/**
 * Adds a focusable row to the document and focuses it, as a click or a screen
 * reader leaves it.
 * @returns The focused row.
 */
function focusRow(): HTMLElement {
  const row = document.createElement("div");
  row.tabIndex = 0;
  document.body.append(row);
  row.focus();
  return row;
}

afterEach(() => {
  document.body.innerHTML = "";
});

describe("buildSuggestionItems", () => {
  test("returns no items when there are no suggestions", () => {
    expect(buildSuggestionItems([], jest.fn(), jest.fn())).toEqual([]);
  });

  test("keeps each suggestion's label and description, in order", () => {
    const items = buildSuggestionItems(SUGGESTIONS, jest.fn(), jest.fn());

    expect(items.map(({ label }) => label)).toEqual([
      "Explore assemblies",
      "Browse workflows",
    ]);
    expect(items[0].description).toBe(
      "Find a reference genome for your organism."
    );
    expect(items[1].description).toBeUndefined();
  });

  test("keys rows that share a label apart", () => {
    const items = buildSuggestionItems(
      [SUGGESTIONS[1], SUGGESTIONS[1]],
      jest.fn(),
      jest.fn()
    );

    expect(items[0].key).not.toBe(items[1].key);
  });

  test("sends the suggestion's message, not its label", () => {
    const onSend = jest.fn();
    const [item] = buildSuggestionItems(SUGGESTIONS, onSend, jest.fn());

    item.onSelect(click());

    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith("Show me the available assemblies");
  });

  // The suggestions are hidden while the assistant replies, and the composer
  // is hidden while they are open, so focus on the row would otherwise be
  // lost, whether it was selected from the keyboard or, as by a screen reader,
  // reported as a pointer's click.
  test("moves focus to the log after a selection that left focus on the row", () => {
    const onFocusLog = jest.fn();
    const [item] = buildSuggestionItems(SUGGESTIONS, jest.fn(), onFocusLog);

    item.onSelect(click(focusRow()));

    expect(onFocusLog).toHaveBeenCalledTimes(1);
  });

  // Nothing is lost when focus is elsewhere, as after a tap in Safari, which
  // doesn't focus what it taps.
  test("leaves focus alone after a selection that didn't focus the row", () => {
    const onFocusLog = jest.fn();
    const [item] = buildSuggestionItems(SUGGESTIONS, jest.fn(), onFocusLog);
    const row = document.createElement("div");
    document.body.append(row);

    item.onSelect(click(row));

    expect(onFocusLog).not.toHaveBeenCalled();
  });
});
