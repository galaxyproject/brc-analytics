import { BUTTON_PRESETS } from "@databiosphere/findable-ui/lib/contracts/mui/Button/presets";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { List, ListItem, ListItemButton, Typography } from "@mui/material";
import { type JSX, useId } from "react";
import { SuggestionInput } from "./components/SuggestionInput/suggestionInput";
import { HEADING, SKIP_LABEL } from "./constants";
import {
  StyledButton,
  StyledRoundedPaper,
  StyledStack,
} from "./suggestions.styles";
import type { SuggestionsProps } from "./types";
import { buildSuggestionItems } from "./utils";

/**
 * Renders the suggested next steps as a card of rows, each with a title and,
 * when the assistant gives one, a description. Selecting a row sends it as the
 * user's message. A last row, "Type something else...", is a field for
 * answering in the user's own words. Skip, beneath the card, closes it.
 * @param props - Component props.
 * @param props.composerInputRef - Ref to the composer's field.
 * @param props.onFocusLog - Moves focus to the messages' log.
 * @param props.onSend - Sends a message to the assistant.
 * @param props.onSkip - Closes the card.
 * @param props.suggestions - Suggested next steps.
 * @returns The suggestions element.
 */
export const Suggestions = ({
  composerInputRef,
  onFocusLog,
  onSend,
  onSkip,
  suggestions,
}: SuggestionsProps): JSX.Element => {
  const headingId = useId();
  const items = buildSuggestionItems(suggestions, onSend, onFocusLog);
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
      <StyledRoundedPaper elevation={0}>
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
            <SuggestionInput
              composerInputRef={composerInputRef}
              onFocusLog={onFocusLog}
              onSend={onSend}
            />
          </ListItem>
        </List>
      </StyledRoundedPaper>
      <StyledButton {...BUTTON_PRESETS.SECONDARY_OUTLINED} onClick={onSkip}>
        {SKIP_LABEL}
      </StyledButton>
    </StyledStack>
  );
};
