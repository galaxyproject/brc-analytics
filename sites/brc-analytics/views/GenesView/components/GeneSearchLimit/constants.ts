import { FONT } from "@databiosphere/findable-ui/lib/styles/common/constants/font";
import { PAPER_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/paper";
import { autocompleteClasses, type AutocompleteProps } from "@mui/material";
import { type LimitOption } from "./types";

export const LABEL = "Limit to a genus or species";

export const PLACEHOLDER = "All genera and species";

// The menu as the HCA Atlas Tracker's select fields open theirs.
export const SLOT_PROPS: AutocompleteProps<
  LimitOption,
  false,
  false,
  false
>["slotProps"] = {
  listbox: {
    sx: {
      maxHeight: "356px",
      // As findable-ui's SearchAllFilters spaces its list: headers and
      // options both 16px in, not MUI's 24px indent for grouped options.
      [`& .${autocompleteClasses.groupLabel}`]: {
        padding: "8px 16px",
      },
      [`& .${autocompleteClasses.option}, & .${autocompleteClasses.groupUl} .${autocompleteClasses.option}`]:
        {
          font: FONT.BODY_400,
          minHeight: "unset",
          padding: "10px 16px",
        },
    },
  },
  paper: {
    elevation: 1,
    sx: { my: 1 },
    variant: PAPER_PROPS.VARIANT.MENU,
  },
};
