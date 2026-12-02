import { useAuth } from "@repo/shared/providers/authentication/provider";
import { ChatHistorySelector } from "@repo/shared/views/AssistantView/components/Sidebar/components/ChatHistory/selector/chatHistorySelector";
import { render, screen } from "@testing-library/react";
import type { JSX } from "react";

jest.mock("@repo/shared/providers/authentication/provider", () => ({
  useAuth: jest.fn(),
}));

// The list fetches the user's saved conversations; only whether it renders
// matters here.
jest.mock(
  "@repo/shared/views/AssistantView/components/Sidebar/components/ChatHistory/components/HistoryList/historyList",
  () => ({ HistoryList: (): JSX.Element => <div>history list</div> })
);

const mockUseAuth = useAuth as jest.MockedFunction<typeof useAuth>;

const SIGN_IN_TEXT = "Sign in to keep this chat and see previous chat history";

/**
 * Renders the selector with the given auth state.
 * @param auth - Auth state the selector reads.
 * @param auth.isAuthenticated - Whether the user is signed in.
 * @param auth.isLoading - Whether auth is still resolving.
 * @returns The render result's container.
 */
function renderSelector(auth: {
  isAuthenticated: boolean;
  isLoading: boolean;
}): HTMLElement {
  mockUseAuth.mockReturnValue({
    ...auth,
    isConfigured: true,
    login: jest.fn(),
    logout: jest.fn(),
    user: null,
  });
  const { container } = render(
    <ChatHistorySelector
      disabled={false}
      lastSave={null}
      onOpenConversation={jest.fn()}
      savedAnalysisId={null}
      sessionId={null}
    />
  );
  return container;
}

describe("ChatHistorySelector", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("renders nothing while auth resolves, not the sign-in prompt", () => {
    const container = renderSelector({
      isAuthenticated: false,
      isLoading: true,
    });
    expect(container.innerHTML).toBe("");
  });

  it("offers sign-in to a signed-out user", () => {
    renderSelector({ isAuthenticated: false, isLoading: false });
    expect(screen.getByText(SIGN_IN_TEXT)).toBeTruthy();
    expect(screen.queryByText("history list")).toBeNull();
  });

  it("shows a signed-in user's history, not the sign-in prompt", () => {
    renderSelector({ isAuthenticated: true, isLoading: false });
    expect(screen.getByText("history list")).toBeTruthy();
    expect(screen.queryByText(SIGN_IN_TEXT)).toBeNull();
  });
});
