import type { UseAssistantChatState } from "@repo/shared/views/AssistantView/hooks/UseAssistantChat/types";

/**
 * Whether the conversation shows as empty, with the welcome text and the
 * empty-conversation content: it has no messages, none are being restored,
 * and the page knows nothing is about to load.
 * @param state - The conversation on screen.
 * @param state.isPending - Whether the page can't yet tell if a conversation will load.
 * @param state.isRestoring - Whether a stored conversation is being restored.
 * @param state.messages - The conversation's messages.
 * @returns True if the conversation shows as empty.
 */
export function isConversationEmpty({
  isPending,
  isRestoring,
  messages,
}: Pick<
  UseAssistantChatState,
  "isPending" | "isRestoring" | "messages"
>): boolean {
  return !isPending && !isRestoring && messages.length === 0;
}
