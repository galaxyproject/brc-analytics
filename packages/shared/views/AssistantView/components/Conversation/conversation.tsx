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
import { isConversationEmpty } from "./utils";

/**
 * Renders the conversation with the assistant: its messages, any content the
 * site gives for an empty conversation, the handoff once the setup is complete
 * (on narrow screens only), suggested next steps, any error from the last
 * request and the composer. The suggestions and the error
 * sit outside the messages' log, so neither is read out as part of a reply.
 * Signing in to keep the conversation is offered by the sidebar, so it isn't
 * repeated here. The suggestions card shows until the user skips it, and is
 * hidden while the assistant replies; the composer stays alongside it, as
 * the other way to answer. The conversation keeps its newest message in
 * view. On wider screens the chat column scrolls it, with the suggestions
 * following the messages, and the error and composer stay pinned to the
 * column's foot, with what the column brings into view kept clear of them;
 * on narrow screens the whole chat tab scrolls, composer included.
 * @param props - Component props.
 * @param props.actions - Chat actions: sending a message and retrying a failed request.
 * @param props.introText - Welcome text shown before any messages, once the
 * page knows no conversation is about to load.
 * @param props.slots - Site content: `emptyConversation` shows under the
 * welcome text, and is given `onSend` to start the conversation. It is hidden
 * after a failed restore, when a send would continue the session that failed
 * to load rather than start a new one.
 * @param props.state - The conversation on screen: its messages, setup, suggestions and any error, and whether it is busy.
 * @returns The conversation element.
 */
export const Conversation = ({
  actions,
  introText,
  slots,
  state,
}: ConversationProps): JSX.Element => {
  const { onRetry, onSendMessage: onSend } = actions;
  const EmptyConversation = slots?.emptyConversation;
  const {
    error,
    handoffUrl,
    isRestoreFailed,
    isRestoring,
    loading,
    messages,
    schema,
    suggestions,
  } = state;
  const disabled = loading || isRestoring;
  const isEmpty = isConversationEmpty(state);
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
        isEmpty={isEmpty}
        isRestoring={isRestoring}
        loading={loading}
        logRef={logRef}
        messages={messages}
      />
      {EmptyConversation && isEmpty && !isRestoreFailed && (
        <EmptyConversation onSend={onSend} />
      )}
      <Completion disabled={disabled} handoffUrl={handoffUrl} schema={schema} />
      <StyledEnd>
        {/* Until the assistant's reply arrives, the suggestions belong to the
        one before it. */}
        {isSuggestionsOpen && !disabled && (
          <Suggestions
            onFocusComposer={onFocusComposer}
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
            inputRef={inputRef}
            isSuggestionsOpen={isSuggestionsOpen && !disabled}
            onFocusComposer={onFocusComposer}
            onSend={onSend}
          />
        </StyledFooter>
      </StyledEnd>
    </StyledStack>
  );
};
