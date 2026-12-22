import { createAppTheme } from "@databiosphere/findable-ui/lib/theme/theme";
import { ThemeProvider } from "@mui/material";
import { Conversation } from "@repo/shared/views/AssistantView/components/Conversation/conversation";
import type { UseAssistantChatState } from "@repo/shared/views/AssistantView/hooks/UseAssistantChat/types";
import type { EmptyConversationProps } from "@repo/shared/views/AssistantView/types";
import { fireEvent, render, screen } from "@testing-library/react";
import type { JSX } from "react";
// jest-dom matchers aren't registered globally in this repo's jest config; opt
// in locally as the sibling suites do.
import "@testing-library/jest-dom";
import { chatActions, chatState } from "./chatFixtures";

jest.mock("next/router", () => ({
  __esModule: true,
  default: { push: jest.fn() },
}));

jest.mock(
  "@repo/shared/providers/workflowHandoff/hooks/UseHandoffDispatch/hook",
  () => ({
    useHandoffDispatch: (): { onSetHandoff: jest.Mock } => ({
      onSetHandoff: jest.fn(),
    }),
  })
);

// findable-ui's MarkdownRenderer runs a unified/rehype pipeline whose packages
// are ESM-only, which Jest can't parse.
jest.mock(
  "@databiosphere/findable-ui/lib/components/MarkdownRenderer/markdownRenderer",
  () => ({
    MarkdownRenderer: ({ value }: { value: string }): JSX.Element => (
      <p>{value}</p>
    ),
  })
);

const EXAMPLE = "What assemblies do you have for Plasmodium vivax?";

const SLOT_LABEL = "Example question";

/**
 * Stands in for a site's empty-conversation content: a button that sends an
 * example question.
 * @param props - Slot props.
 * @param props.onSend - Sends a message to the assistant.
 * @returns The slot element.
 */
function Slot({ onSend }: EmptyConversationProps): JSX.Element {
  return <button onClick={(): void => onSend(EXAMPLE)}>{SLOT_LABEL}</button>;
}

/**
 * Renders the conversation with the stub slot, under the app theme its
 * narrow-screen styles read breakpoints from.
 * @param state - State to override.
 * @param onSendMessage - Spy for sending a message.
 */
function renderConversation(
  state: Partial<UseAssistantChatState>,
  onSendMessage: jest.Mock = jest.fn().mockResolvedValue(undefined)
): void {
  render(
    <ThemeProvider theme={createAppTheme()}>
      <Conversation
        actions={chatActions({ onSendMessage })}
        introText="Welcome"
        slots={{ emptyConversation: Slot }}
        state={chatState(state)}
      />
    </ThemeProvider>
  );
}

describe("Conversation empty-conversation slot", () => {
  // The conversation's layout hooks measure and scroll with browser APIs jsdom
  // lacks; this suite only checks what renders, so they do nothing here.
  beforeAll(() => {
    global.ResizeObserver = class {
      disconnect(): void {}
      observe(): void {}
      unobserve(): void {}
    } as unknown as typeof ResizeObserver;
    Element.prototype.scrollIntoView = jest.fn();
    window.matchMedia = jest.fn((media: string) => ({
      addEventListener: jest.fn(),
      matches: false,
      media,
      removeEventListener: jest.fn(),
    })) as unknown as typeof window.matchMedia;
  });

  test("shows in an empty conversation and sends what it is given", () => {
    const onSendMessage = jest.fn().mockResolvedValue(undefined);
    renderConversation({}, onSendMessage);

    fireEvent.click(screen.getByRole("button", { name: SLOT_LABEL }));

    expect(onSendMessage).toHaveBeenCalledTimes(1);
    expect(onSendMessage).toHaveBeenCalledWith(EXAMPLE);
  });

  test("goes once the conversation has a message", () => {
    renderConversation({ messages: [{ content: EXAMPLE, role: "user" }] });

    expect(
      screen.queryByRole("button", { name: SLOT_LABEL })
    ).not.toBeInTheDocument();
  });

  test("is hidden while a conversation is restoring", () => {
    renderConversation({ isRestoring: true });

    expect(
      screen.queryByRole("button", { name: SLOT_LABEL })
    ).not.toBeInTheDocument();
  });

  test("is hidden, with the welcome text, until the page knows nothing is about to load", () => {
    renderConversation({ isPending: true });

    expect(
      screen.queryByRole("button", { name: SLOT_LABEL })
    ).not.toBeInTheDocument();
    expect(screen.queryByText("Welcome")).not.toBeInTheDocument();
  });

  test("is hidden after a failed restore, when a send would continue the session that failed", () => {
    renderConversation({
      error: "Couldn't load that conversation.",
      isRestoreFailed: true,
    });

    expect(
      screen.queryByRole("button", { name: SLOT_LABEL })
    ).not.toBeInTheDocument();
  });
});
