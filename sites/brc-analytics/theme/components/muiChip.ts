import { CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/mui/Chip/constants";
import { CHIP_VARIANTS } from "@databiosphere/findable-ui/lib/contracts/mui/Chip/theme";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import { type Components, type Theme } from "@mui/material";
import {
  VARIANT_COLOR_ALERT,
  VARIANT_COLOR_DEFAULT,
  VARIANT_COLOR_NONE,
  VARIANT_COLOR_WARNING,
} from "@repo/shared/theme/components/muiChip";

const VARIANT_COLOR_CAUTION = {
  props: { color: CHIP_PROPS.COLOR.CAUTION },
  style: {
    "&:hover": { backgroundColor: PALETTE.CAUTION_LIGHT },
  },
};

export const MuiChip: Components<Theme>["MuiChip"] = {
  styleOverrides: {
    root: {
      variants: [
        ...CHIP_VARIANTS,
        VARIANT_COLOR_ALERT,
        VARIANT_COLOR_DEFAULT,
        VARIANT_COLOR_NONE,
        VARIANT_COLOR_WARNING,
        VARIANT_COLOR_CAUTION,
      ],
    },
  },
};
