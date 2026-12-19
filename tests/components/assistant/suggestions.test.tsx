import { createAppTheme } from "@databiosphere/findable-ui/lib/theme/theme";
import { ThemeProvider } from "@mui/material";
import type { SuggestionChip } from "@repo/shared/services/api-client/types";
import {
  ARIA_LABEL,
  SKIP_LABEL,
} from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/components/SuggestionInput/constants";
import {
  HEADING,
  TYPE_SOMETHING_ELSE,
} from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/constants";
import { Suggestions } from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/suggestions";
import { fireEvent, render, screen } from "@testing-library/react";
// jest-dom matchers aren't registered globally in this repo's jest config; opt
// in locally as the sibling suites do.
import "@testing-library/jest-dom";

const DESCRIPTION = "Find a reference genome for your organism.";

const SUGGESTIONS: SuggestionChip[] = [
  {
    description: DESCRIPTION,
    label: "Explore assemblies",
    message: "Show me the available assemblies",
  },
  { label: "Browse workflows", message: "Which workflows can I run?" },
];

interface RenderOptions {
  onFocusComposer?: jest.Mock;
  onFocusLog?: jest.Mock;
  onSend?: jest.Mock;
  onSkip?: jest.Mock;
  suggestions?: SuggestionChip[];
}

/**
 * Renders the suggested next steps, under the app theme its buttons are
 * styled by.
 * @param options - Props to override.
 * @param options.onFocusComposer - Moves focus to the composer.
 * @param options.onFocusLog - Moves focus to the messages' log.
 * @param options.onSend - Sends a message to the assistant.
 * @param options.onSkip - Closes the card.
 * @param options.suggestions - Suggested next steps.
 */
function renderSuggestions({
  onFocusComposer = jest.fn(),
  onFocusLog = jest.fn(),
  onSend = jest.fn(),
  onSkip = jest.fn(),
  suggestions = SUGGESTIONS,
}: RenderOptions = {}): void {
  render(
    <Suggestions
      onFocusComposer={onFocusComposer}
      onFocusLog={onFocusLog}
      onSend={onSend}
      onSkip={onSkip}
      suggestions={suggestions}
    />,
    {
      wrapper: ({ children }) => (
        <ThemeProvider theme={createAppTheme()}>{children}</ThemeProvider>
      ),
    }
  );
}

/**
 * Finds the "Type something else..." field.
 * @returns The field.
 */
function getField(): HTMLElement {
  return screen.getByRole("textbox", { name: ARIA_LABEL.INPUT });
}

/**
 * Finds a row's button by the text it shows.
 * @param text - Text in the row.
 * @returns The row's button.
 */
function getRow(text: string): HTMLElement {
  return screen.getByRole("button", { name: new RegExp(`^${text}`) });
}

describe("Suggestions", () => {
  test("lists the suggestions under the heading, then 'Type something else...' with Skip beside it", () => {
    renderSuggestions();

    const list = screen.getByRole("list", { name: HEADING });
    expect(list).toBeInTheDocument();
    expect(
      screen.getAllByRole("button").map(({ textContent }) => textContent)
    ).toEqual([
      `Explore assemblies${DESCRIPTION}`,
      "Browse workflows",
      SKIP_LABEL,
    ]);
    expect(list).toContainElement(getField());
    expect(list).toContainElement(
      screen.getByRole("button", { name: SKIP_LABEL })
    );
    expect(getField()).toHaveAttribute("placeholder", TYPE_SOMETHING_ELSE);
  });

  test("sends a row's message when it is clicked", () => {
    const onSend = jest.fn();
    renderSuggestions({ onSend });

    fireEvent.click(getRow("Browse workflows"), { detail: 1 });

    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith("Which workflows can I run?");
  });

  // The card is hidden while the assistant replies, and the composer stays.
  test("sends what's typed in 'Type something else...', trimmed, on Enter, then focuses the composer", () => {
    const onFocusComposer = jest.fn();
    const onSend = jest.fn();
    renderSuggestions({ onFocusComposer, onSend });
    const field = getField();

    fireEvent.change(field, { target: { value: "  Use my own reads  " } });
    fireEvent.keyDown(field, { key: "Enter" });

    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith("Use my own reads");
    expect(onFocusComposer).toHaveBeenCalledTimes(1);
    expect(field).toHaveValue("");
  });

  test("swaps Skip for a send button, and dims the suggestions, while 'Type something else...' holds text", () => {
    renderSuggestions();
    const row = getRow("Browse workflows");
    expect(getComputedStyle(row.firstElementChild as Element).opacity).toBe(
      "1"
    );

    fireEvent.change(getField(), { target: { value: "Use my own reads" } });

    expect(
      screen.queryByRole("button", { name: SKIP_LABEL })
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: ARIA_LABEL.SUBMIT })
    ).toBeInTheDocument();
    expect(getComputedStyle(row.firstElementChild as Element).opacity).toBe(
      "0.4"
    );
  });

  test("sends what's typed in 'Type something else...' from its send button", () => {
    const onSend = jest.fn();
    renderSuggestions({ onSend });

    fireEvent.change(getField(), { target: { value: "Use my own reads" } });
    fireEvent.click(screen.getByRole("button", { name: ARIA_LABEL.SUBMIT }));

    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith("Use my own reads");
    expect(screen.getByRole("button", { name: SKIP_LABEL })).toBeVisible();
  });

  test("doesn't send from 'Type something else...' on Shift+Enter", () => {
    const onSend = jest.fn();
    renderSuggestions({ onSend });
    const field = getField();

    fireEvent.change(field, { target: { value: "Use my own reads" } });
    fireEvent.keyDown(field, { key: "Enter", shiftKey: true });

    expect(onSend).not.toHaveBeenCalled();
  });

  test("doesn't send only whitespace from 'Type something else...', and keeps Skip", () => {
    const onFocusComposer = jest.fn();
    const onSend = jest.fn();
    renderSuggestions({ onFocusComposer, onSend });
    const field = getField();

    fireEvent.change(field, { target: { value: "   " } });
    fireEvent.keyDown(field, { key: "Enter" });

    expect(onSend).not.toHaveBeenCalled();
    expect(onFocusComposer).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: SKIP_LABEL })).toBeVisible();
  });

  test("closes the card from Skip", () => {
    const onSend = jest.fn();
    const onSkip = jest.fn();
    renderSuggestions({ onSend, onSkip });

    fireEvent.click(screen.getByRole("button", { name: SKIP_LABEL }));

    expect(onSkip).toHaveBeenCalledTimes(1);
    expect(onSend).not.toHaveBeenCalled();
  });
});
