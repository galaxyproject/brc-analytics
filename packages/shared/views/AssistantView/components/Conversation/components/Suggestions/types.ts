import type { UseAssistantChatState } from "@repo/shared/views/AssistantView/hooks/UseAssistantChat/types";
import type { MouseEvent } from "react";
import type { SuggestionInputProps } from "./components/SuggestionInput/types";

/**
 * A suggested next step as the suggestions list renders it.
 */
export interface SuggestionItem {
  description?: string;
  key: string;
  label: string;
  onSelect: (event: MouseEvent<HTMLElement>) => void;
}

export interface SuggestionsProps
  extends Pick<UseAssistantChatState, "suggestions">, SuggestionInputProps {
  onSkip: () => void;
}
