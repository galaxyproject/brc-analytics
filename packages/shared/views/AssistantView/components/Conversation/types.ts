import type {
  UseAssistantChatActions,
  UseAssistantChatState,
} from "@repo/shared/views/AssistantView/hooks/UseAssistantChat/types";
import type { AssistantViewSlots } from "@repo/shared/views/AssistantView/types";

export interface ConversationProps {
  actions: UseAssistantChatActions;
  introText: string;
  slots?: AssistantViewSlots;
  state: UseAssistantChatState;
}
