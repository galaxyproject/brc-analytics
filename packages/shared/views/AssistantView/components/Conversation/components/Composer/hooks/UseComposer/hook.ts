import type { InputElement } from "@databiosphere/findable-ui/lib/views/ResearchView/assistant/components/Input/hooks/UseControlledInput/types";
import type { ComposerProps } from "@repo/shared/views/AssistantView/components/Conversation/components/Composer/types";
import { type ChangeEvent, type FormEvent, useCallback, useState } from "react";
import type { UseComposer } from "./types";
import { canSendMessage, onComposerKeyDown } from "./utils";

/**
 * Holds a field's text and sends it, trimmed, when its form is submitted,
 * then clears it and moves focus on: the composer returns it to its field,
 * since the send button it may have been sent from is disabled once the field
 * is empty. Enter submits the form; Shift+Enter starts a new line. Does
 * nothing while the assistant is busy or the field holds only whitespace.
 * @param onSend - Sends a message to the assistant.
 * @param disabled - Whether the assistant is busy, so nothing can be sent.
 * @param onSent - Moves focus on once the message is sent.
 * @returns Composer value, whether it can be sent, and its handlers.
 */
export const useComposer = (
  onSend: ComposerProps["onSend"],
  disabled: boolean,
  onSent: () => void
): UseComposer => {
  const [value, setValue] = useState("");
  const canSend = canSendMessage(value, disabled);

  const onChange = useCallback((event: ChangeEvent<InputElement>): void => {
    setValue(event.target.value);
  }, []);

  const onSubmit = useCallback(
    (event: FormEvent<HTMLFormElement>): void => {
      event.preventDefault();
      if (!canSend) return;
      onSend(value.trim());
      setValue("");
      onSent();
    },
    [canSend, onSend, onSent, value]
  );

  return {
    canSend,
    onChange,
    onKeyDown: onComposerKeyDown,
    onSubmit,
    value,
  };
};
