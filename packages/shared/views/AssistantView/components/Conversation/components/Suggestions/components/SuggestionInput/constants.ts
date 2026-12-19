import type { InputBaseProps } from "@mui/material";
import { INPUT_BASE_PROPS as COMPOSER_INPUT_BASE_PROPS } from "@repo/shared/views/AssistantView/components/Conversation/components/Composer/constants";

export const ARIA_LABEL = {
  INPUT: "Type something else",
  SUBMIT: "Send answer",
} as const;

export const INPUT_BASE_PROPS: InputBaseProps = {
  ...COMPOSER_INPUT_BASE_PROPS,
  inputProps: {
    ...COMPOSER_INPUT_BASE_PROPS.inputProps,
    "aria-label": ARIA_LABEL.INPUT,
  },
};

export const SKIP_LABEL = "Skip";
