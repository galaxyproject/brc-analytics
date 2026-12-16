import { RadioCheckedIcon } from "@databiosphere/findable-ui/lib/components/common/CustomIcon/components/RadioCheckedIcon/radioCheckedIcon";
import { RadioUncheckedIcon } from "@databiosphere/findable-ui/lib/components/common/CustomIcon/components/RadioUncheckedIcon/radioUncheckedIcon";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { FormControlLabel, Radio, Stack, Typography } from "@mui/material";
import { type JSX } from "react";
import { OPTIONS } from "./constants";
import { StyledRadioGroup } from "./radioGroup.styles";
import { type Props } from "./types";

export const RadioGroup = ({
  disabled,
  onChange,
  value,
}: Props): JSX.Element => {
  return (
    <StyledRadioGroup value={value} onChange={onChange}>
      {OPTIONS.map((option) => (
        <FormControlLabel
          key={option.value}
          control={
            <Radio
              checkedIcon={<RadioCheckedIcon />}
              icon={<RadioUncheckedIcon />}
            />
          }
          disabled={disabled}
          label={
            <Stack spacing={1} useFlexGap>
              <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_500}>
                {option.label}
              </Typography>
              <Typography
                color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
                variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
              >
                {option.description}
              </Typography>
            </Stack>
          }
          value={option.value}
        />
      ))}
    </StyledRadioGroup>
  );
};
