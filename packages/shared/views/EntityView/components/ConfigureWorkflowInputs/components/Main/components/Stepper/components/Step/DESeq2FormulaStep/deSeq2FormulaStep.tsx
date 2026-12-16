import { Optional } from "@databiosphere/findable-ui/lib/components/Stepper/components/Step/components/StepLabel/components/Optional/optional";
import { StepLabel } from "@databiosphere/findable-ui/lib/components/Stepper/components/Step/components/StepLabel/stepLabel";
import { Step } from "@databiosphere/findable-ui/lib/components/Stepper/components/Step/step";
import { BUTTON_PRESETS } from "@databiosphere/findable-ui/lib/contracts/mui/Button/presets";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Button, Typography } from "@mui/material";
import { StyledStack } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/step.styles";
import { type StepProps } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/types";
import { Fragment, type JSX } from "react";
import { Alert } from "./components/Alert/alert";
import { Table } from "./components/Table/table";
import { StyledStepContent } from "./deSeq2FormulaStep.styles";
import { useFormulaSelection } from "./hooks/UseFormulaSelection/hook";
import { STEP } from "./step";

export const DESeq2FormulaStep = ({
  active,
  completed,
  configuredInput,
  entryLabel,
  index,
  onConfigure,
  onContinue,
  onEdit,
}: StepProps): JSX.Element => {
  const {
    columns,
    formula,
    onSelectPrimary,
    onToggleCovariate,
    selection,
    valid,
  } = useFormulaSelection(configuredInput.sampleSheetClassification);
  return (
    <Step active={active} completed={completed} index={index}>
      <StepLabel
        optional={
          completed && (
            <Fragment>
              <Optional>{configuredInput.designFormula}</Optional>
              <Button onClick={() => onEdit(index)}>Edit</Button>
            </Fragment>
          )
        }
      >
        {entryLabel}
      </StepLabel>
      <StyledStepContent>
        <StyledStack>
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}>
            Select one primary factor and zero or more covariates.
          </Typography>
        </StyledStack>
        <Table
          columns={columns}
          onConfigure={onConfigure}
          onSelectPrimary={onSelectPrimary}
          onToggleCovariate={onToggleCovariate}
          selection={selection}
        />
        <StyledStack spacing={6} useFlexGap>
          <Alert formula={formula} />
          <Button
            {...BUTTON_PRESETS.PRIMARY_CONTAINED}
            disabled={!valid}
            onClick={() => {
              onConfigure({ [STEP.key]: formula });
              onContinue();
            }}
          >
            Continue
          </Button>
        </StyledStack>
      </StyledStepContent>
    </Step>
  );
};
