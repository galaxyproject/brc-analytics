import { LIMIT_RANK_LABEL } from "@brc/views/GenesView/constants";
import { DropDownIcon } from "@databiosphere/findable-ui/lib/components/common/Form/components/Select/components/DropDownIcon/dropDownIcon";
import { HighlightedLabel } from "@databiosphere/findable-ui/lib/components/Filter/components/HighlightedLabel/highlightedLabel";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { ListItemText, TextField, Typography } from "@mui/material";
import { type JSX, useMemo, useState } from "react";
import { LABEL, PLACEHOLDER, SLOT_PROPS } from "./constants";
import { StyledAutocomplete } from "./geneSearchLimit.styles";
import { type GeneSearchLimitProps, type LimitOption } from "./types";
import { getLimitOptions, getMatchRanges } from "./utils";

/**
 * A box that limits gene search to a genus or species, adapted from
 * findable-ui's SearchAllFilters for one choice, its menu styled as the HCA
 * Atlas Tracker's select fields style theirs: typing narrows the genera and
 * species the gene data covers, grouped by rank, with the typed text
 * highlighted and what each covers beneath it. Choosing one calls back and
 * clears the box; the page shows the choice as a tag.
 * @param props - Component props.
 * @param props.coverage - The gene data's coverage; null while it loads, when
 * the box is disabled.
 * @param props.onLimit - Called with the chosen genus or species.
 * @returns The limit box.
 */
export const GeneSearchLimit = ({
  coverage,
  onLimit,
}: GeneSearchLimitProps): JSX.Element => {
  const [inputValue, setInputValue] = useState("");
  const options = useMemo(
    () => (coverage ? getLimitOptions(coverage) : []),
    [coverage]
  );
  return (
    <StyledAutocomplete<LimitOption>
      autoHighlight
      blurOnSelect
      disabled={!coverage}
      getOptionLabel={(option): string => option.name}
      groupBy={(option): string => LIMIT_RANK_LABEL[option.rank]}
      inputValue={inputValue}
      isOptionEqualToValue={(option, value): boolean =>
        option.rank === value.rank && option.name === value.name
      }
      onChange={(_, option): void => {
        if (option) onLimit({ name: option.name, rank: option.rank });
        setInputValue("");
      }}
      onInputChange={(_, value, reason): void =>
        setInputValue(reason === "reset" ? "" : value)
      }
      options={options}
      // The arrow findable-ui's theme gives a select.
      popupIcon={<DropDownIcon />}
      renderInput={(params): JSX.Element => (
        <TextField
          {...params}
          label={LABEL}
          placeholder={PLACEHOLDER}
          size="small"
        />
      )}
      renderOption={({ key, ...props }, option): JSX.Element => (
        <li key={key} {...props}>
          <ListItemText
            disableTypography
            primary={
              <HighlightedLabel
                label={option.name}
                ranges={getMatchRanges(option.name, inputValue)}
              />
            }
            secondary={
              <Typography
                color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
                component="div"
                variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
              >
                {option.counts}
              </Typography>
            }
          />
        </li>
      )}
      slotProps={SLOT_PROPS}
      value={null}
    />
  );
};
