import type { InputElement } from "@databiosphere/findable-ui/lib/views/ResearchView/assistant/components/Input/hooks/UseControlledInput/types";
import type { UseComposer } from "@repo/shared/views/AssistantView/components/Conversation/components/Composer/hooks/UseComposer/types";
import type { RefObject } from "react";

export interface UseSuggestionInput extends UseComposer {
  inputRef: RefObject<InputElement | null>;
}
