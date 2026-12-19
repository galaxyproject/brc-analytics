import { CHIP_PROPS as DX_CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/mui/Chip/constants";
import { CHIP_VARIANTS } from "@databiosphere/findable-ui/lib/contracts/mui/Chip/theme";
import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import { type Components, type Theme } from "@mui/material";
import { PRIORITY_CHIP_COLOR } from "@repo/shared/components/PriorityChip/constants";

export const VARIANT_COLOR_ALERT = {
  props: { color: PRIORITY_CHIP_COLOR.ALERT },
  style: {
    backgroundColor: PALETTE.ALERT_LIGHT,
    color: PALETTE.WARNING_MAIN,
    // eslint-disable-next-line sort-keys -- disabling key order for readability
    "&:hover": { backgroundColor: PALETTE.ALERT_LIGHT },
  },
};

export const VARIANT_COLOR_DEFAULT = {
  props: { color: DX_CHIP_PROPS.COLOR.DEFAULT },
  style: {
    "&:hover": { backgroundColor: PALETTE.SMOKE_MAIN },
  },
};

export const VARIANT_COLOR_NONE = {
  props: { color: PRIORITY_CHIP_COLOR.NONE },
  style: {
    backgroundColor: "transparent",
    color: PALETTE.INK_MAIN,
    // eslint-disable-next-line sort-keys -- disabling key order for readability
    "&:hover": { backgroundColor: "transparent" },
  },
};

export const VARIANT_COLOR_WARNING = {
  props: { color: DX_CHIP_PROPS.COLOR.WARNING },
  style: {
    "&:hover": { backgroundColor: PALETTE.WARNING_LIGHT },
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
      ],
    },
  },
};
