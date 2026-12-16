import { BUTTON_PRESETS } from "@databiosphere/findable-ui/lib/contracts/mui/Button/presets";
import { SVG_ICON_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/svgIcon";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { AddRounded } from "@mui/icons-material";
import { Button, Typography } from "@mui/material";
import { isAllPairsUsed } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/PrimaryContrastsStep/hooks/UseExplicitContrasts/utils";
import { CONTRAST_MODE } from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/PrimaryContrastsStep/hooks/UseRadioGroup/types";
import { type JSX } from "react";
import { PairRow } from "./components/PairRow/pairRow";
import { StyledStack } from "./explicitPairs.styles";
import { type Props } from "./types";

export const ExplicitPairs = ({
  factorValues,
  mode,
  onAddPair,
  onRemovePair,
  onUpdatePair,
  pairs,
}: Props): JSX.Element | null => {
  if (mode !== CONTRAST_MODE.EXPLICIT) return null;
  if (factorValues.length < 2) return null;
  return (
    <StyledStack spacing={4} useFlexGap>
      <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_500}>
        Explicit Pair(s)
      </Typography>
      {[...pairs.entries()].map(([id, pair]) => (
        <PairRow
          key={id}
          factorValues={factorValues}
          onRemove={() => onRemovePair(id)}
          onUpdate={(position, value) => onUpdatePair(id, position, value)}
          pair={pair}
          pairId={id}
          pairs={pairs}
        />
      ))}
      <Button
        {...BUTTON_PRESETS.SECONDARY_OUTLINED}
        disabled={isAllPairsUsed(factorValues, pairs)}
        onClick={onAddPair}
        startIcon={<AddRounded color={SVG_ICON_PROPS.COLOR.INK_LIGHT} />}
      >
        Add pair
      </Button>
    </StyledStack>
  );
};
