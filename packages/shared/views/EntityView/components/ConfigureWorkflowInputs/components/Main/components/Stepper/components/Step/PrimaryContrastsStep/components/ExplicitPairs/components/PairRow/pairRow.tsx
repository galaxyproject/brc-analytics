import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { IconButton, MenuItem, Stack, Typography } from "@mui/material";
import { DeleteIcon } from "@repo/shared/components/CustomIcon/components/DeleteIcon/deleteIcon";
import { getDisabledValues } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/PrimaryContrastsStep/hooks/UseExplicitContrasts/utils";
import { type JSX } from "react";
import { ICON_BUTTON_PROPS, SELECT_PROPS, SVG_ICON_PROPS } from "./constants";
import { StyledSelect, StyledStack } from "./pairRow.styles";
import { type Props } from "./types";

export const PairRow = ({
  factorValues,
  onRemove,
  onUpdate,
  pair,
  pairId,
  pairs,
}: Props): JSX.Element => {
  const [valueA, valueB] = pair;
  const disabledA = getDisabledValues(factorValues, pairs, pairId, valueB);
  const disabledB = getDisabledValues(factorValues, pairs, pairId, valueA);
  return (
    <Stack direction="row" spacing={5} useFlexGap>
      <StyledStack direction="row" spacing={4} useFlexGap>
        <StyledSelect
          {...SELECT_PROPS}
          name="select-first-value"
          onChange={(e) => onUpdate(0, e.target.value as string)}
          renderValue={(value) => (value as string) || "Select value"}
          value={valueA}
        >
          {factorValues.map((value) => (
            <MenuItem disabled={disabledA.has(value)} key={value} value={value}>
              {value}
            </MenuItem>
          ))}
        </StyledSelect>
        <Typography
          color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
          variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}
        >
          vs
        </Typography>
        <StyledSelect
          {...SELECT_PROPS}
          name="select-second-value"
          onChange={(e) => onUpdate(1, e.target.value as string)}
          renderValue={(value) => (value as string) || "Select value"}
          value={valueB}
        >
          {factorValues.map((value) => (
            <MenuItem disabled={disabledB.has(value)} key={value} value={value}>
              {value}
            </MenuItem>
          ))}
        </StyledSelect>
      </StyledStack>
      <IconButton {...ICON_BUTTON_PROPS} onClick={onRemove}>
        <DeleteIcon {...SVG_ICON_PROPS} />
      </IconButton>
    </Stack>
  );
};
