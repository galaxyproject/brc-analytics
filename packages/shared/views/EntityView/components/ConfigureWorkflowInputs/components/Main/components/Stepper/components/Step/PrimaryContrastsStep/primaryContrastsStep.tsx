import { StepLabel } from "@databiosphere/findable-ui/lib/components/Stepper/components/Step/components/StepLabel/stepLabel";
import { Step } from "@databiosphere/findable-ui/lib/components/Stepper/components/Step/step";
import { BUTTON_PRESETS } from "@databiosphere/findable-ui/lib/contracts/mui/Button/presets";
import { Button, Divider } from "@mui/material";
import { useRadioGroup } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/hooks/UseRadioGroup/hook";
import { StyledStack as CommonStyledStack } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/step.styles";
import { type StepProps } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/types";
import { type JSX, useMemo } from "react";
import { Alert } from "./components/Alert/alert";
import { CompareBaseline } from "./components/CompareBaseline/compareBaseline";
import { ExplicitPairs } from "./components/ExplicitPairs/explicitPairs";
import { RadioGroup } from "./components/RadioGroup/radioGroup";
import { useBaselineContrasts } from "./hooks/UseBaselineContrasts/hook";
import { useExplicitContrasts } from "./hooks/UseExplicitContrasts/hook";
import { usePrimaryContrasts } from "./hooks/UsePrimaryContrasts/hook";
import { CONTRAST_MODE } from "./hooks/UseRadioGroup/types";
import { StyledStack, StyledStepContent } from "./primaryContrastsStep.styles";
import { getUniqueFactorValues } from "./utils";

export const PrimaryContrastsStep = ({
  active,
  completed,
  configuredInput,
  entryLabel,
  index,
  onConfigure,
  onContinue,
  onEdit,
}: StepProps): JSX.Element => {
  const baselineContrasts = useBaselineContrasts(configuredInput.primaryFactor);
  const explicitContrasts = useExplicitContrasts(configuredInput.primaryFactor);
  const radioGroup = useRadioGroup(CONTRAST_MODE.ALL_AGAINST_ALL);

  const factorValues = useMemo(
    () => getUniqueFactorValues(configuredInput),
    [configuredInput]
  );

  const mode = radioGroup.value;

  const { disabled, primaryContrasts } = usePrimaryContrasts(
    mode,
    baselineContrasts,
    explicitContrasts,
    factorValues.length
  );

  return (
    <Step active={active} completed={completed} index={index}>
      <StepLabel
        optional={
          completed && <Button onClick={() => onEdit(index)}>Edit</Button>
        }
      >
        {entryLabel}
      </StepLabel>
      <StyledStepContent>
        <StyledStack spacing={1} useFlexGap>
          <RadioGroup {...radioGroup} disabled={factorValues.length < 2} />
          <CompareBaseline
            {...baselineContrasts}
            factorValues={factorValues}
            mode={mode}
          />
          <ExplicitPairs
            {...explicitContrasts}
            factorValues={factorValues}
            mode={mode}
          />
          <Alert
            factorValues={factorValues}
            primaryFactor={configuredInput.primaryFactor}
          />
        </StyledStack>
        <Divider flexItem />
        <CommonStyledStack>
          <Button
            {...BUTTON_PRESETS.PRIMARY_CONTAINED}
            disabled={disabled}
            onClick={() => {
              onConfigure({ primaryContrasts });
              onContinue();
            }}
          >
            Continue
          </Button>
        </CommonStyledStack>
      </StyledStepContent>
    </Step>
  );
};
