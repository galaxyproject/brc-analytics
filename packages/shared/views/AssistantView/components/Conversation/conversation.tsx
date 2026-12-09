import { ALERT_PROPS } from "@databiosphere/findable-ui/lib/components/common/Alert/constants";
import { BUTTON_PROPS } from "@databiosphere/findable-ui/lib/contracts/mui/Button/constants";
import { Button } from "@mui/material";
import { type JSX } from "react";
import { Completion } from "./components/Completion/completion";
import { Composer } from "./components/Composer/composer";
import { Messages } from "./components/Messages/messages";
import { Suggestions } from "./components/Suggestions/suggestions";
import {
  StyledAlert,
  StyledEnd,
  StyledFooter,
  StyledStack,
} from "./conversation.styles";
import { useComposerFocus } from "./hooks/UseComposerFocus/hook";
import { useFooterClearance } from "./hooks/UseFooterClearance/hook";
import { useLogFocus } from "./hooks/UseLogFocus/hook";
import { useRevealLatest } from "./hooks/UseRevealLatest/hook";
import { useSuggestionsCard } from "./hooks/UseSuggestionsCard/hook";
import type { ConversationProps } from "./types";

/**
 * Renders the conversation with the assistant: its messages, the handoff once
 * the setup is complete (on narrow screens only), suggested next steps, any
 * error from the last request and the composer. The suggestions and the error
 * sit outside the messages' log, so neither is read out as part of a reply.
 * Signing in to keep the conversation is offered by the sidebar, so it isn't
 * repeated here. While the suggestions card is open, it is the only input:
 * the composer is hidden until the user skips the card or a reply brings
 * none, and the card itself is hidden while the assistant replies. The conversation keeps its newest message in view. On wider
 * screens the chat column scrolls it, with the suggestions following the
 * messages, and the error and composer stay pinned to the column's foot,
 * with what the column brings into view kept clear of them; on narrow
 * screens the whole chat tab scrolls, composer included.
 * @param props - Component props.
 * @param props.actions - Chat actions: sending a message and retrying a failed request.
 * @param props.introText - Welcome text shown before any messages.
 * @param props.state - The conversation on screen: its messages, setup, suggestions and any error, and whether it is busy.
 * @returns The conversation element.
 */
export const Conversation = ({
  actions,
  introText,
  state,
}: ConversationProps): JSX.Element => {
  const { onRetry, onSendMessage: onSend } = actions;
  const {
    error,
    handoffUrl,
    isRestoring,
    loading,
    messages,
    schema,
    suggestions,
  } = state;
  const disabled = loading || isRestoring;
  const { inputRef, onFocusComposer } = useComposerFocus();
  const { logRef, onFocusLog } = useLogFocus();
  const { isOpen: isSuggestionsOpen, onSkip } = useSuggestionsCard(
    suggestions,
    Boolean(handoffUrl),
    onFocusComposer
  );
  const ref = useRevealLatest([error, isRestoring, loading, messages]);
  const { ref: footerRef } = useFooterClearance();
  return (
    <StyledStack ref={ref}>
      <Messages
        introText={introText}
        isRestoring={isRestoring}
        loading={loading}
        logRef={logRef}
        messages={messages}
      />
      <Completion disabled={disabled} handoffUrl={handoffUrl} schema={schema} />
      <StyledEnd>
        {/* Until the assistant's reply arrives, the suggestions belong to the
        one before it. */}
        {isSuggestionsOpen && !disabled && (
          <Suggestions
            composerInputRef={inputRef}
            onFocusLog={onFocusLog}
            onSend={onSend}
            onSkip={onSkip}
            suggestions={suggestions}
          />
        )}
        <StyledFooter ref={footerRef}>
          {error && (
            <StyledAlert
              {...ALERT_PROPS.STANDARD_ERROR}
              action={
                onRetry && (
                  <Button onClick={onRetry} size={BUTTON_PROPS.SIZE.SMALL}>
                    Retry
                  </Button>
                )
              }
            >
              {error}
            </StyledAlert>
          )}
          <Composer
            disabled={disabled}
            hasMessages={messages.length > 0}
            hidden={isSuggestionsOpen}
            inputRef={inputRef}
            onFocusComposer={onFocusComposer}
            onSend={onSend}
          />
        </StyledFooter>
      </StyledEnd>
    </StyledStack>
  );
};
