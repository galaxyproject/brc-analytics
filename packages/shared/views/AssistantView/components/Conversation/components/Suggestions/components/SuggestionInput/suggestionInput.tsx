import { UpArrowIcon } from "@databiosphere/findable-ui/lib/components/common/CustomIcon/components/UpArrowIcon/upArrowIcon";
import { BUTTON_PRESETS } from "@databiosphere/findable-ui/lib/contracts/mui/Button/presets";
import { ICON_BUTTON_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/iconButton";
import { SVG_ICON_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/svgIcon";
import { IconButton } from "@mui/material";
import { getMaxRows } from "@repo/shared/views/AssistantView/components/Conversation/components/Composer/utils";
import { TYPE_SOMETHING_ELSE } from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/constants";
import { type JSX } from "react";
import { ARIA_LABEL, INPUT_BASE_PROPS, SKIP_LABEL } from "./constants";
import {
  StyledButton,
  StyledForm,
  StyledInputBase,
} from "./suggestionInput.styles";
import type { SuggestionInputProps } from "./types";

/**
 * Renders the field for answering in the user's own words, as the last row of
 * the suggestions card. Enter sends; Shift+Enter starts a new line. Skip, on
 * the right, closes the card; while the field holds text, a send button takes
 * its place.
 * @param props - Component props.
 * @param props.canSend - Whether the field holds text to send.
 * @param props.onChange - Updates the field's text.
 * @param props.onKeyDown - Sends on Enter.
 * @param props.onSkip - Closes the card.
 * @param props.onSubmit - Sends the field's text.
 * @param props.value - The field's text.
 * @returns The suggestion input element.
 */
export const SuggestionInput = ({
  canSend,
  onChange,
  onKeyDown,
  onSkip,
  onSubmit,
  value,
}: SuggestionInputProps): JSX.Element => {
  return (
    <StyledForm onSubmit={onSubmit}>
      <StyledInputBase
        {...INPUT_BASE_PROPS}
        maxRows={getMaxRows(value)}
        onChange={onChange}
        onKeyDown={onKeyDown}
        placeholder={TYPE_SOMETHING_ELSE}
        value={value}
      />
      {canSend ? (
        <IconButton
          aria-label={ARIA_LABEL.SUBMIT}
          color={ICON_BUTTON_PROPS.COLOR.PRIMARY}
          size={ICON_BUTTON_PROPS.SIZE.XSMALL}
          type="submit"
        >
          <UpArrowIcon fontSize={SVG_ICON_PROPS.FONT_SIZE.SMALL} />
        </IconButton>
      ) : (
        <StyledButton {...BUTTON_PRESETS.SECONDARY_OUTLINED} onClick={onSkip}>
          {SKIP_LABEL}
        </StyledButton>
      )}
    </StyledForm>
  );
};
