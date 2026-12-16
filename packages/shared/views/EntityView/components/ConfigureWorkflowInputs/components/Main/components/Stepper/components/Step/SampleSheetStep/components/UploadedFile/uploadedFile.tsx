import { ICON_BUTTON_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/iconButton";
import { SVG_ICON_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/svgIcon";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { formatFileSize } from "@databiosphere/findable-ui/lib/utils/formatFileSize";
import { FolderZipRounded } from "@mui/icons-material";
import { IconButton, Typography } from "@mui/material";
import { DeleteIcon } from "@repo/shared/components/CustomIcon/components/DeleteIcon/deleteIcon";
import { ScanDeleteIcon } from "@repo/shared/components/CustomIcon/components/ScanDeleteIcon/scanDeleteIcon";
import { type JSX, type ReactNode } from "react";
import { type Props } from "./types";
import {
  StyledRoundedPaper,
  StyledRow,
  StyledStack,
} from "./uploadedFile.styles";

export const UploadedFile = ({
  errors = [],
  file,
  onClear,
}: Props): JSX.Element | null => {
  if (!file) return null;
  return (
    <StyledRoundedPaper elevation={0} error={errors.length > 0}>
      {renderIcon(errors)}
      <StyledStack spacing={1} useFlexGap>
        <StyledRow direction="row" spacing={2} useFlexGap>
          <Typography noWrap variant={TYPOGRAPHY_PROPS.VARIANT.BODY_500}>
            {file.name}
          </Typography>
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            noWrap
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
          >
            {formatFileSize(file.size)}
          </Typography>
        </StyledRow>
        <Typography
          color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
          variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
        >
          {renderText(errors)}
        </Typography>
      </StyledStack>
      <IconButton
        aria-label="Remove uploaded file"
        onClick={onClear}
        size={ICON_BUTTON_PROPS.SIZE.SMALL}
      >
        <DeleteIcon fontSize={SVG_ICON_PROPS.FONT_SIZE.SMALL} />
      </IconButton>
    </StyledRoundedPaper>
  );
};

/**
 * Renders the icon based on the validation errors.
 * @param errors - The validation errors.
 * @returns The icon element.
 */
function renderIcon(errors: string[]): ReactNode {
  if (errors.length === 0) return <FolderZipRounded />;

  return (
    <ScanDeleteIcon
      color={SVG_ICON_PROPS.COLOR.ERROR}
      fontSize={SVG_ICON_PROPS.FONT_SIZE.MEDIUM}
    />
  );
}

/**
 * Renders the text based on the validation errors.
 * @param errors - The validation errors.
 * @returns The text element.
 */
function renderText(errors: string[]): ReactNode {
  if (errors.length === 0) return "Completed";

  return (
    <ul>
      {errors.map((error) => (
        <li key={error}>{error}</li>
      ))}
    </ul>
  );
}
