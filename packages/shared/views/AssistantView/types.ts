import type { ComponentType } from "react";

/**
 * Site content the view shows in place of an empty part of the conversation.
 */
export interface AssistantViewSlots {
  /** Shown under the welcome text while the conversation has no messages. */
  emptyConversation?: ComponentType<EmptyConversationProps>;
}

export interface EmptyConversationProps {
  /**
   * Sends a message to the assistant, as the user's own. Returns nothing, so
   * the slot's component can also be given a send that doesn't return a
   * promise, such as one that navigates.
   */
  onSend: (message: string) => void;
}

export interface Props {
  initialLoganJobId?: string;
  initialMessage?: string;
  initialSessionId?: string;
  introText: string;
  sessionKey: string;
  slots?: AssistantViewSlots;
}
