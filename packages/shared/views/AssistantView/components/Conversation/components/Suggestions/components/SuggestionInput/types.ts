import type { UseComposer } from "@repo/shared/views/AssistantView/components/Conversation/components/Composer/hooks/UseComposer/types";

export interface SuggestionInputProps extends UseComposer {
  onSkip: () => void;
}
