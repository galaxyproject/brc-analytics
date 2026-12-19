import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { List, ListItem, ListItemButton, Typography } from "@mui/material";
import { useComposer } from "@repo/shared/views/AssistantView/components/Conversation/components/Composer/hooks/UseComposer/hook";
import { type JSX, useId } from "react";
import { SuggestionInput } from "./components/SuggestionInput/suggestionInput";
import { HEADING } from "./constants";
import { StyledRoundedPaper, StyledStack } from "./suggestions.styles";
import type { SuggestionsProps } from "./types";
import { buildSuggestionItems } from "./utils";

/**
 * Renders the suggested next steps as a card of rows, each with a title and,
 * when the assistant gives one, a description. Selecting a row sends it as the
 * user's message. A last row, "Type something else...", is a field for
 * answering in the user's own words, with Skip beside it to close the card;
 * while it holds text, the suggested rows dim. The card is only shown while
 * the assistant is free, and is hidden while it replies, so after a send from
 * the field, focus moves to the composer.
 * @param props - Component props.
 * @param props.onFocusComposer - Moves focus to the composer.
 * @param props.onFocusLog - Moves focus to the messages' log.
 * @param props.onSend - Sends a message to the assistant.
 * @param props.onSkip - Closes the card.
 * @param props.suggestions - Suggested next steps.
 * @returns The suggestions element.
 */
export const Suggestions = ({
  onFocusComposer,
  onFocusLog,
  onSend,
  onSkip,
  suggestions,
}: SuggestionsProps): JSX.Element => {
  const headingId = useId();
  const input = useComposer(onSend, false, onFocusComposer);
  const items = buildSuggestionItems(
    suggestions,
    onSend,
    onFocusComposer,
    onFocusLog
  );
  return (
    <StyledStack>
      <Typography
        color={TYPOGRAPHY_PROPS.COLOR.INK_MAIN}
        component="h2"
        id={headingId}
        variant={TYPOGRAPHY_PROPS.VARIANT.BODY_LARGE_500}
      >
        {HEADING}
      </Typography>
      <StyledRoundedPaper elevation={0} isDimmed={input.canSend}>
        <List aria-labelledby={headingId} disablePadding>
          {items.map(({ description, key, label, onSelect }) => (
            <ListItem disablePadding key={key}>
              <ListItemButton onClick={onSelect}>
                <Typography
                  color={TYPOGRAPHY_PROPS.COLOR.INK_MAIN}
                  variant={TYPOGRAPHY_PROPS.VARIANT.BODY_500}
                >
                  {label}
                </Typography>
                {description && (
                  <Typography
                    color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
                    variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
                  >
                    {description}
                  </Typography>
                )}
              </ListItemButton>
            </ListItem>
          ))}
          <ListItem disablePadding>
            <SuggestionInput {...input} onSkip={onSkip} />
          </ListItem>
        </List>
      </StyledRoundedPaper>
    </StyledStack>
  );
};
