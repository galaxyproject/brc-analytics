import { createAppTheme } from "@databiosphere/findable-ui/lib/theme/theme";
import type { InputElement } from "@databiosphere/findable-ui/lib/views/ResearchView/assistant/components/Input/hooks/UseControlledInput/types";
import { ThemeProvider } from "@mui/material";
import type { SuggestionChip } from "@repo/shared/services/api-client/types";
import { ARIA_LABEL } from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/components/SuggestionInput/constants";
import {
  HEADING,
  SKIP_LABEL,
  TYPE_SOMETHING_ELSE,
} from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/constants";
import { Suggestions } from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/suggestions";
import { fireEvent, render, screen } from "@testing-library/react";
// jest-dom matchers aren't registered globally in this repo's jest config; opt
// in locally as the sibling suites do.
import "@testing-library/jest-dom";
import { createRef, type RefObject } from "react";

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
  composerInputRef?: RefObject<InputElement | null>;
  onFocusLog?: jest.Mock;
  onSend?: jest.Mock;
  onSkip?: jest.Mock;
  suggestions?: SuggestionChip[];
}

/**
 * Renders the suggested next steps, under the app theme its narrow-screen
 * styles read breakpoints from.
 * @param options - Props to override.
 * @param options.composerInputRef - Ref to the composer's field.
 * @param options.onFocusLog - Moves focus to the messages' log.
 * @param options.onSend - Sends a message to the assistant.
 * @param options.onSkip - Closes the card.
 * @param options.suggestions - Suggested next steps.
 */
function renderSuggestions({
  composerInputRef = createRef<InputElement>(),
  onFocusLog = jest.fn(),
  onSend = jest.fn(),
  onSkip = jest.fn(),
  suggestions = SUGGESTIONS,
}: RenderOptions = {}): void {
  render(
    <Suggestions
      composerInputRef={composerInputRef}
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
  test("lists the suggestions under the heading, then 'Type something else...', then Skip", () => {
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
    expect(getField()).toHaveAttribute("placeholder", TYPE_SOMETHING_ELSE);
  });

  test("sends a row's message when it is clicked", () => {
    const onSend = jest.fn();
    renderSuggestions({ onSend });

    fireEvent.click(getRow("Browse workflows"), { detail: 1 });

    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith("Which workflows can I run?");
  });

  test("sends what's typed in 'Type something else...', trimmed, on Enter, then focuses the log", () => {
    const onFocusLog = jest.fn();
    const onSend = jest.fn();
    renderSuggestions({ onFocusLog, onSend });
    const field = getField();

    fireEvent.change(field, { target: { value: "  Use my own reads  " } });
    fireEvent.keyDown(field, { key: "Enter" });

    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith("Use my own reads");
    expect(onFocusLog).toHaveBeenCalledTimes(1);
    expect(field).toHaveValue("");
  });

  test("doesn't send from 'Type something else...' on Shift+Enter", () => {
    const onSend = jest.fn();
    renderSuggestions({ onSend });
    const field = getField();

    fireEvent.change(field, { target: { value: "Use my own reads" } });
    fireEvent.keyDown(field, { key: "Enter", shiftKey: true });

    expect(onSend).not.toHaveBeenCalled();
  });

  test("doesn't send only whitespace from 'Type something else...'", () => {
    const onFocusLog = jest.fn();
    const onSend = jest.fn();
    renderSuggestions({ onFocusLog, onSend });
    const field = getField();

    fireEvent.change(field, { target: { value: "   " } });
    fireEvent.keyDown(field, { key: "Enter" });

    expect(onSend).not.toHaveBeenCalled();
    expect(onFocusLog).not.toHaveBeenCalled();
  });

  test("closes the card from Skip", () => {
    const onSend = jest.fn();
    const onSkip = jest.fn();
    renderSuggestions({ onSend, onSkip });

    fireEvent.click(screen.getByRole("button", { name: SKIP_LABEL }));

    expect(onSkip).toHaveBeenCalledTimes(1);
    expect(onSend).not.toHaveBeenCalled();
  });

  // The card opens in place of the composer, which it hides.
  test("takes focus from the composer when it opens", () => {
    const composer = document.createElement("textarea");
    document.body.append(composer);
    composer.focus();

    renderSuggestions({ composerInputRef: { current: composer } });

    expect(getField()).toHaveFocus();
    composer.remove();
  });

  test("leaves focus alone when it opens with focus elsewhere", () => {
    const composer = document.createElement("textarea");
    const other = document.createElement("button");
    document.body.append(composer, other);
    other.focus();

    renderSuggestions({ composerInputRef: { current: composer } });

    expect(other).toHaveFocus();
    composer.remove();
    other.remove();
  });
});
