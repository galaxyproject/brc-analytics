import { GeneSearchLimit } from "@brc/views/GenesView/components/GeneSearchLimit/geneSearchLimit";
import { SEARCH_HELP } from "@brc/views/GenesView/constants";
import { describeLimit } from "@brc/views/GenesView/utils";
import { INPUT_LABEL_PROPS } from "@databiosphere/findable-ui/lib/components/Filter/components/FilterRange/constants";
import { FilterTag } from "@databiosphere/findable-ui/lib/components/Filter/components/FilterTag/filterTag";
import { BUTTON_PROPS } from "@databiosphere/findable-ui/lib/contracts/mui/Button/constants";
import { INPUT_BASE_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/inputBase";
import { STACK_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/stack";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Button, InputLabel, OutlinedInput, Typography } from "@mui/material";
import { GENE_SEARCH_MAX_LENGTH } from "@repo/shared/services/genes/constants";
import { type FormEvent, type JSX, useId, useState } from "react";
import {
  StyledForm,
  StyledFormControl,
  StyledSearch,
  StyledStack,
} from "./geneSearchForm.styles";
import { type GeneSearchFormProps } from "./types";

/**
 * A text box that searches genes when submitted, beside a box that limits the
 * search to a genus or species; beneath them, what search matches, and the
 * genus or species chosen as a tag that removes it. A new query (as on going
 * Back) resets what the text box shows; the form stays mounted, so the box or
 * button that submitted keeps focus.
 * @param props - Component props.
 * @param props.coverage - The gene data's coverage, for the limit box.
 * @param props.limit - The genus or species the search is limited to.
 * @param props.onLimit - Called with a new limit; null to remove it.
 * @param props.onSearch - Called with the text when the form is submitted.
 * @param props.query - The search being shown.
 * @returns The form, what search matches, and the limit's tag.
 */
export const GeneSearchForm = ({
  coverage,
  limit,
  onLimit,
  onSearch,
  query,
}: GeneSearchFormProps): JSX.Element => {
  const inputId = useId();
  const helpId = useId();
  const [value, setValue] = useState(query);
  // The query value was last reset to, so a new one resets it during render
  // rather than after it.
  const [shownQuery, setShownQuery] = useState(query);
  if (query !== shownQuery) {
    setShownQuery(query);
    setValue(query);
  }
  const onSubmit = (event: FormEvent): void => {
    event.preventDefault();
    onSearch(value.trim());
  };
  return (
    <StyledSearch>
      <StyledForm onSubmit={onSubmit} role="search">
        <StyledFormControl fullWidth>
          <InputLabel {...INPUT_LABEL_PROPS} htmlFor={inputId}>
            Search genes
          </InputLabel>
          <OutlinedInput
            id={inputId}
            inputProps={{
              "aria-describedby": helpId,
              maxLength: GENE_SEARCH_MAX_LENGTH,
            }}
            onChange={(event): void => setValue(event.target.value)}
            placeholder="e.g. AMA1"
            size={INPUT_BASE_PROPS.SIZE.SMALL}
            type={INPUT_BASE_PROPS.TYPE.TEXT}
            value={value}
          />
        </StyledFormControl>
        <GeneSearchLimit coverage={coverage} onLimit={onLimit} />
        <Button type="submit" variant={BUTTON_PROPS.VARIANT.CONTAINED}>
          Search
        </Button>
      </StyledForm>
      <Typography
        id={helpId}
        color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
        variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
      >
        {SEARCH_HELP}
      </Typography>
      {limit && (
        <StyledStack
          direction={STACK_PROPS.DIRECTION.ROW}
          spacing={2}
          useFlexGap
        >
          <FilterTag
            label={describeLimit(limit)}
            onRemove={(): void => onLimit(null)}
          />
        </StyledStack>
      )}
    </StyledSearch>
  );
};
