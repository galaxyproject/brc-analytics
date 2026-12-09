import { UpArrowIcon } from "@databiosphere/findable-ui/lib/components/common/CustomIcon/components/UpArrowIcon/upArrowIcon";
import { ICON_BUTTON_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/iconButton";
import { SVG_ICON_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/svgIcon";
import { type JSX } from "react";
import {
  StyledIconButton,
  StyledInputBase,
  StyledRoundedPaper,
} from "./composer.styles";
import { ARIA_LABEL, INPUT_BASE_PROPS } from "./constants";
import { useComposer } from "./hooks/UseComposer/hook";
import type { ComposerProps } from "./types";
import { getMaxRows, getPlaceholder } from "./utils";

/**
 * Renders the field for writing to the assistant, one line high until the
 * user writes more, with its send button inside on the right. Enter sends;
 * Shift+Enter starts a new line. The field stays enabled while the assistant
 * is busy, so it keeps focus between turns; only sending is blocked.
 * Hidden while the suggestions card is open, but kept mounted, so a draft
 * stays for when it shows again.
 * @param props - Component props.
 * @param props.disabled - Whether the assistant is busy, so nothing can be sent.
 * @param props.hasMessages - Whether the conversation has any messages.
 * @param props.hidden - Whether the suggestions card is the input instead.
 * @param props.inputRef - Ref to the field, so controls outside the composer
 * can focus it.
 * @param props.onFocusComposer - Moves focus to the field.
 * @param props.onSend - Sends a message to the assistant.
 * @returns The composer element.
 */
export const Composer = ({
  disabled,
  hasMessages,
  hidden,
  inputRef,
  onFocusComposer,
  onSend,
}: ComposerProps): JSX.Element => {
  const { canSend, onChange, onKeyDown, onSubmit, value } = useComposer(
    onSend,
    disabled,
    onFocusComposer
  );
  return (
    <form hidden={hidden} onSubmit={onSubmit}>
      <StyledRoundedPaper elevation={0}>
        <StyledInputBase
          {...INPUT_BASE_PROPS}
          inputRef={inputRef}
          maxRows={getMaxRows(value)}
          onChange={onChange}
          onKeyDown={onKeyDown}
          placeholder={getPlaceholder(hasMessages)}
          value={value}
        />
        <StyledIconButton
          aria-label={ARIA_LABEL.SUBMIT}
          color={ICON_BUTTON_PROPS.COLOR.SECONDARY}
          disabled={!canSend}
          size={ICON_BUTTON_PROPS.SIZE.XSMALL}
          type="submit"
        >
          <UpArrowIcon fontSize={SVG_ICON_PROPS.FONT_SIZE.SMALL} />
        </StyledIconButton>
      </StyledRoundedPaper>
    </form>
  );
};
