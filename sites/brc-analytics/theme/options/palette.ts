import { type PaletteColorOptions, type ThemeOptions } from "@mui/material";

const PRIMARY = {
  DARK: "#1F1F47",
  MAIN: "#28285B",
};

const primary: PaletteColorOptions = {
  contrastText: "#FFFFFF",
  dark: PRIMARY.DARK,
  main: PRIMARY.MAIN,
};

export const palette: ThemeOptions["palette"] = {
  primary,
};
