import type { InputElement } from "@databiosphere/findable-ui/lib/views/ResearchView/assistant/components/Input/hooks/UseControlledInput/types";
import { useComposer } from "@repo/shared/views/AssistantView/components/Conversation/components/Composer/hooks/UseComposer/hook";
import type { SuggestionInputProps } from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/components/SuggestionInput/types";
import { useLayoutEffect, useRef } from "react";
import type { UseSuggestionInput } from "./types";

/**
 * Holds the text typed in the suggestions card and sends it as the composer
 * does. The card is hidden while the assistant replies, so after sending,
 * focus moves to the messages' log. The card opens in place of the composer,
 * so when it opens with focus in the composer's field, focus moves to its
 * field instead.
 * @param onSend - Sends a message to the assistant.
 * @param onFocusLog - Moves focus to the messages' log.
 * @param composerInputRef - Ref to the composer's field.
 * @returns Ref for the field, its value and its handlers.
 */
export const useSuggestionInput = (
  onSend: SuggestionInputProps["onSend"],
  onFocusLog: SuggestionInputProps["onFocusLog"],
  composerInputRef: SuggestionInputProps["composerInputRef"]
): UseSuggestionInput => {
  const inputRef = useRef<InputElement>(null);
  // The card only shows while the assistant is free.
  const composer = useComposer(onSend, false, onFocusLog);

  // Runs before the browser moves focus off the composer it hides.
  useLayoutEffect(() => {
    if (composerInputRef.current !== document.activeElement) return;
    inputRef.current?.focus();
  }, [composerInputRef]);

  return { ...composer, inputRef };
};
