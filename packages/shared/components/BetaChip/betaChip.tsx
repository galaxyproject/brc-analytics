import { CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/mui/Chip/constants";
import { type JSX } from "react";
import { StyledBeta } from "./betaChip.styles";

/**
 * findable-ui's `Beta` chip, in the info colour and sized to sit beside a
 * page or panel title.
 * @returns The Beta chip.
 */
export const BetaChip = (): JSX.Element => {
  return <StyledBeta color={CHIP_PROPS.COLOR.INFO} />;
};
