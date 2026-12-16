import { Dot } from "@databiosphere/findable-ui/lib/components/common/Dot/dot";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Stack, Typography } from "@mui/material";
import { FileUploadIcon } from "@repo/shared/components/CustomIcon/components/FileUploadIcon/fileUploadIcon";
import { StyledButtonBase } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/components/Dropzone/components/FileUploadButton/fileUploadButton.styles";
import {
  TYPOGRAPHY_PROPS as COMPONENT_TYPOGRAPHY_PROPS,
  STACK_PROPS,
} from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/components/Dropzone/constants";
import { Dropzone as DropzoneBase } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/components/Dropzone/dropzone";
import { StyledStack } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/components/Dropzone/dropzone.styles";
import { type JSX } from "react";
import { type Props } from "./types";

export const Dropzone = ({ onClick, onDrop }: Props): JSX.Element => {
  return (
    <DropzoneBase onDrop={onDrop}>
      <StyledButtonBase aria-label="Upload a sample sheet" onClick={onClick}>
        <FileUploadIcon />
        <StyledStack {...STACK_PROPS}>
          <Typography
            component="div"
            variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_XSMALL}
          >
            Upload a Sample Sheet
          </Typography>
          <Stack direction="row" spacing={1} useFlexGap>
            <Typography {...COMPONENT_TYPOGRAPHY_PROPS}>
              Click or drop files here
            </Typography>
            <Dot />
            <Typography {...COMPONENT_TYPOGRAPHY_PROPS}>
              CSV, TSV supported
            </Typography>
          </Stack>
        </StyledStack>
      </StyledButtonBase>
    </DropzoneBase>
  );
};
