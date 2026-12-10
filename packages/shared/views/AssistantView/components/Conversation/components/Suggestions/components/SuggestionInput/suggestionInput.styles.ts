import { FONT } from "@databiosphere/findable-ui/lib/styles/common/constants/font";
import styled from "@emotion/styled";
import { Button } from "@mui/material";
import { StyledInputBase as ComposerInputBase } from "@repo/shared/views/AssistantView/components/Conversation/components/Composer/composer.styles";

export const StyledButton = styled(Button)`
  font: ${FONT.BODY_SMALL_500};
  min-width: 0;
  padding: 8px 12px;
`;

// Skip and the send button that takes its place differ in height, so the
// row's height is set, and either sits centred in it.
export const StyledForm = styled.form`
  align-items: center;
  display: flex;
  flex: 1;
  gap: 8px;
  min-height: 52px;
  padding: 10px 16px;
`;

export const StyledInputBase = styled(ComposerInputBase)`
  padding: 0;
`;
