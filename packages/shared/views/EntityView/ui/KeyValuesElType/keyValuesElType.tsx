import type { StackProps } from "@mui/material";
import { Stack } from "@mui/material";
import { type JSX } from "react";

/**
 * Renders a list of key-value pairs, 16px apart.
 * @param props - Props.
 * @returns Key-value pairs list.
 */
export const KeyValuesElType = (
  props: StackProps /* MuiStackProps */
): JSX.Element => {
  return <Stack {...props} spacing={4} useFlexGap />;
};
