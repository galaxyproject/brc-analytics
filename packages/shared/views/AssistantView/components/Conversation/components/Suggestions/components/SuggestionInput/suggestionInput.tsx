import { StyledInputBase } from "@repo/shared/views/AssistantView/components/Conversation/components/Composer/composer.styles";
import { TYPE_SOMETHING_ELSE } from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/constants";
import { type JSX } from "react";
import { INPUT_BASE_PROPS } from "./constants";
import { useSuggestionInput } from "./hooks/UseSuggestionInput/hook";
import { StyledForm } from "./suggestionInput.styles";
import type { SuggestionInputProps } from "./types";

/**
 * Renders the field for answering in the user's own words, as the last row of
 * the suggestions card. Enter sends; Shift+Enter starts a new line.
 * @param props - Component props.
 * @param props.composerInputRef - Ref to the composer's field, so the card
 * can take focus from it when it opens in its place.
 * @param props.onFocusLog - Moves focus to the messages' log.
 * @param props.onSend - Sends a message to the assistant.
 * @returns The suggestion input element.
 */
export const SuggestionInput = ({
  composerInputRef,
  onFocusLog,
  onSend,
}: SuggestionInputProps): JSX.Element => {
  const { inputRef, onChange, onKeyDown, onSubmit, value } = useSuggestionInput(
    onSend,
    onFocusLog,
    composerInputRef
  );
  return (
    <StyledForm onSubmit={onSubmit}>
      <StyledInputBase
        {...INPUT_BASE_PROPS}
        inputRef={inputRef}
        onChange={onChange}
        onKeyDown={onKeyDown}
        placeholder={TYPE_SOMETHING_ELSE}
        value={value}
      />
    </StyledForm>
  );
};
